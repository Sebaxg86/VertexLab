"""Pure-Python iRacing .ibt binary telemetry parser and OBS-aligned post-session reconciliation."""
from bisect import bisect_left
import math
import os
from pathlib import Path
import statistics
import time

from sims.iracing_vars import (
    IRSDK_DISK_SUBHEADER_OFFSET,
    IRSDK_DISK_SUBHEADER_SIZE,
    IRSDK_HEADER_SIZE,
    IracingSampleMapper,
    compact_iracing_row,
    parse_disk_subheader,
    parse_header,
    parse_var_headers,
)
from sims.iracing_yaml import extract_official_race_result, extract_session_info, parse_iracing_yaml
from sims.schema import GeoProjector, SIM_IRACING, is_finite_number

IBT_FLUSH_GRACE_SECONDS = 4.0


class IbtFile:
    """Reader for iRacing .ibt binary telemetry files (60 Hz + 360 Hz countAsTime channels)."""

    def __init__(self, source):
        if isinstance(source, (str, Path)):
            self.path = Path(source)
            self._data = self.path.read_bytes()
        elif isinstance(source, (bytes, bytearray, memoryview)):
            self.path = None
            self._data = bytes(source)
        else:
            raise TypeError('Fuente .ibt inválida; se esperaba ruta o bytes')

        if len(self._data) < IRSDK_DISK_SUBHEADER_OFFSET + IRSDK_DISK_SUBHEADER_SIZE:
            raise ValueError('Archivo .ibt demasiado pequeño o corrupto')

        self.header = parse_header(self._data)
        if self.header.ver < 1 or self.header.buf_len <= 0 or not self.header.var_bufs:
            raise ValueError('Cabecera .ibt inválida')
        self.disk_subheader = parse_disk_subheader(self._data, IRSDK_DISK_SUBHEADER_OFFSET)
        self.var_headers = parse_var_headers(self._data, self.header.var_header_offset, self.header.num_vars)

        si_start = self.header.session_info_offset
        si_end = si_start + self.header.session_info_len
        if si_start < 0 or si_end > len(self._data):
            raise ValueError('Sección SessionInfo YAML fuera de rango en .ibt')
        self.raw_yaml = self._data[si_start:si_end]
        self.yaml_data = parse_iracing_yaml(self.raw_yaml)
        self.session_info = extract_session_info(self.yaml_data)

        self.data_offset = self.header.var_bufs[0].buf_offset
        if self.data_offset < IRSDK_HEADER_SIZE or self.data_offset > len(self._data):
            raise ValueError('Offset de datos fuera de rango en .ibt')
        available = max(0, (len(self._data) - self.data_offset) // self.header.buf_len)
        declared = self.disk_subheader.session_record_count
        self.record_count = min(declared, available) if declared > 0 else available
        self.tick_rate = self.header.tick_rate if self.header.tick_rate > 0 else 60

    @property
    def high_rate_channels(self):
        return sorted(
            name for name, header in self.var_headers.items()
            if header.count_as_time and header.count > 1
        )

    def record_bytes(self, index):
        if not (0 <= index < self.record_count):
            raise IndexError(f'Índice de muestra .ibt fuera de rango: {index}')
        start = self.data_offset + index * self.header.buf_len
        return memoryview(self._data)[start:start + self.header.buf_len]

    def read_channel(self, name):
        """Read a single telemetry channel across all records (returns scalars or tuples for arrays)."""
        var = self.var_headers.get(name)
        if var is None:
            raise KeyError(f'Canal .ibt no encontrado: {name}')
        buf_len = self.header.buf_len
        base = self.data_offset
        view = memoryview(self._data)
        return [var.unpack(view[base + i * buf_len:base + (i + 1) * buf_len]) for i in range(self.record_count)]

    def read_high_rate_channel(self, name):
        """Expand a countAsTime (e.g. 360 Hz) channel into [(sessionTime, value), ...] pairs."""
        var = self.var_headers.get(name)
        if var is None:
            raise KeyError(f'Canal .ibt no encontrado: {name}')
        time_var = self.var_headers.get('SessionTime')
        step_dt = 1.0 / (self.tick_rate * max(1, var.count))
        buf_len = self.header.buf_len
        base = self.data_offset
        view = memoryview(self._data)
        samples = []
        for i in range(self.record_count):
            chunk = view[base + i * buf_len:base + (i + 1) * buf_len]
            base_t = time_var.unpack(chunk) if time_var is not None else (i / self.tick_rate)
            if not is_finite_number(base_t):
                base_t = i / self.tick_rate
            raw = var.unpack(chunk)
            if isinstance(raw, tuple):
                for sub_idx, val in enumerate(raw):
                    samples.append((float(base_t) + sub_idx * step_dt, val))
            else:
                samples.append((float(base_t), raw))
        return samples

    def iter_canonical_rows(self, origin=None, include_inactive=False):
        """Yield canonical VertexLab rows with pause-free elapsed time `t`."""
        projector = GeoProjector(origin=origin)
        mapper = IracingSampleMapper(self.var_headers)
        buf_len = self.header.buf_len
        base = self.data_offset
        view = memoryview(self._data)

        elapsed = 0.0
        prev_st = None
        was_inactive = False
        default_dt = 1.0 / self.tick_rate

        for i in range(self.record_count):
            row = mapper.map_sample(view[base + i * buf_len:base + (i + 1) * buf_len], self.session_info, projector)
            if not include_inactive and not row['active']:
                was_inactive = True
                continue
            st = row['raceTime']
            break_before = False
            if prev_st is not None:
                if was_inactive:
                    break_before = True
                else:
                    dt = st - prev_st
                    if dt < 0 or dt > 1.0:
                        break_before = True
                        dt = 0.0
                    elapsed += dt if dt > 0 else default_dt
            row['t'] = round(elapsed, 6)
            row['breakBefore'] = break_before
            row['videoTime'] = None
            row['originLatLon'] = projector.origin
            prev_st = st
            was_inactive = False
            yield row


def _read_ibt_metadata_only(path):
    """Fast scan of an .ibt header + SessionInfo YAML without reading the full sample payload."""
    path = Path(path)
    with path.open('rb') as stream:
        head = stream.read(IRSDK_DISK_SUBHEADER_OFFSET + IRSDK_DISK_SUBHEADER_SIZE)
        if len(head) < IRSDK_DISK_SUBHEADER_OFFSET + IRSDK_DISK_SUBHEADER_SIZE:
            return None
        header = parse_header(head)
        disk = parse_disk_subheader(head, IRSDK_DISK_SUBHEADER_OFFSET)
        if header.session_info_offset < 0 or header.session_info_len <= 0:
            return None
        stream.seek(header.session_info_offset)
        yaml_raw = stream.read(header.session_info_len)
    info = extract_session_info(parse_iracing_yaml(yaml_raw))
    return header, disk, info


def _build_ibt_session_meta(ibt, rows, projector_origin=None):
    info = ibt.session_info
    track_name = info.get('trackName')
    car_name = info.get('carName')
    session_type = rows[0].get('sessionType') if rows else None
    parts = [p for p in (session_type, track_name, car_name) if p]
    name = ' · '.join(parts) if parts else (car_name or track_name or 'iRacing')
    incidents = max((r['incidents'] for r in rows if isinstance(r.get('incidents'), int)), default=None)
    created = float(ibt.disk_subheader.session_start_date) if ibt.disk_subheader.session_start_date > 0 else time.time()
    duration = rows[-1]['t'] if rows else 0.0
    origin = projector_origin or (rows[-1].get('originLatLon') if rows else None)
    meta = {
        'sim': SIM_IRACING,
        'name': name,
        'created': created,
        'ended': created + duration,
        'duration': duration,
        'offset': 0,
        'version': 2,
        'carOrdinal': 0,
        'carId': info.get('carId'),
        'carName': car_name,
        'carClass': None,
        'carPI': None,
        'trackId': info.get('trackId'),
        'trackName': track_name,
        'trackConfig': info.get('trackConfig'),
        'trackLengthM': info.get('trackLengthM'),
        'sessionType': session_type,
        'telemetrySource': 'ibt',
        'sectors': info.get('sectors') or [],
        'shiftLights': info.get('shiftLights'),
        'incidents': incidents,
        'originLatLon': origin,
        'iracingSessionId': info.get('iracingSessionId'),
        'iracingSubSessionId': info.get('iracingSubSessionId'),
        'iracingSessionNum': rows[0].get('sessionNum') if rows else None,
        'automatic': True,
        'events': [],
        'syncSegments': [],
        'syncState': 'none',
        'videoPath': None,
    }
    if ibt.path is not None:
        meta['ibtPath'] = str(ibt.path.resolve())
    return meta


def _same_iracing_context(a, b):
    for key in ('sessionNum', 'iracingSessionId', 'iracingSubSessionId'):
        va = a.get(key)
        vb = b.get(key)
        if va is not None and vb is not None and va != vb:
            return False
    return True


def _is_valid_completed(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_continuous_step(prev, cur):
    if not prev or not cur:
        return False
    if not _same_iracing_context(prev, cur):
        return False
    if cur.get('breakBefore'):
        return False
    pt, ct = prev.get('t'), cur.get('t')
    if not (is_finite_number(pt) and is_finite_number(ct)):
        return False
    dt = ct - pt
    if dt < 0.0 or dt > 1.0:
        return False
    pts, cts = prev.get('timestamp'), cur.get('timestamp')
    if is_finite_number(pts) and is_finite_number(cts) and cts < pts:
        return False
    prt, crt = prev.get('raceTime'), cur.get('raceTime')
    if is_finite_number(prt) and is_finite_number(crt) and (crt + 1e-3 < prt):
        return False
    if math.hypot(cur['x'] - prev['x'], cur['z'] - prev['z']) > 100.0:
        return False
    return True


def _has_midlap_completed_drop(rows, start_idx, end_idx):
    max_completed = None
    last_completed = None
    for i in range(start_idx, end_idx + 1):
        cc = rows[i].get('lapCompleted')
        if _is_valid_completed(cc):
            last_completed = cc
            if max_completed is None or cc > max_completed:
                max_completed = cc
    return max_completed is not None and last_completed < max_completed


def _pre_reset_window_end(r_end, rows, start_idx, end_idx, limit_t):
    cont_end = start_idx
    for j in range(start_idx, end_idx + 1):
        cand = rows[j]
        if cand['t'] > limit_t:
            break
        if j > start_idx and not _is_continuous_step(rows[j - 1], cand):
            break
        cont_end = j + 1
    base_completed = r_end.get('lapCompleted')
    if not _is_valid_completed(base_completed) or cont_end == start_idx:
        return cont_end, cont_end
    length = cont_end - start_idx
    suffix_max = [-1] * (length + 1)
    for k in range(length - 1, -1, -1):
        cc = rows[start_idx + k].get('lapCompleted')
        suffix_max[k] = cc if (_is_valid_completed(cc) and cc > suffix_max[k + 1]) else suffix_max[k + 1]
    hi = base_completed
    for k in range(length):
        cc = rows[start_idx + k].get('lapCompleted')
        if _is_valid_completed(cc):
            if cc < hi and suffix_max[k + 1] < hi:
                return start_idx + k, cont_end
            if cc > hi:
                hi = cc
    return cont_end, cont_end


def _median_step(rows, start_idx, end_idx):
    dts = []
    limit = min(end_idx, start_idx + 20)
    for i in range(start_idx + 1, limit + 1):
        dt = rows[i]['t'] - rows[i - 1]['t']
        if is_finite_number(dt) and dt > 0:
            dts.append(float(dt))
    if not dts:
        return 1.0 / 60.0
    dts.sort()
    mid = dts[len(dts) // 2]
    return max(1.0 / 60.0, min(1.0, mid))


def _attach_official_lap_times(rows):
    """Stamp iRacing's sub-tick official LapLastLapTime onto the closing row of each completed lap."""
    if not rows:
        return rows
    # Partition into contiguous lap runs (splitting on lap change, pause/teleport break, clock reset, or context change).
    runs = []
    start = 0
    for i in range(1, len(rows)):
        prev, cur = rows[i - 1], rows[i]
        split = cur['lap'] != prev['lap'] or not _is_continuous_step(prev, cur)
        if split:
            runs.append((start, i - 1))
            start = i
    runs.append((start, len(rows) - 1))

    # Flag rollback pairs before official timing so neither fragment receives an official lap time.
    rollback_runs = set()
    for idx in range(1, len(runs)):
        ps0, pe0 = runs[idx - 1]
        cs0, ce0 = runs[idx]
        p_end, c_start = rows[pe0], rows[cs0]
        if c_start['lap'] >= p_end['lap']:
            continue
        if not _is_continuous_step(p_end, c_start):
            continue
        p_pct, c_pct = p_end.get('lapDistPct'), c_start.get('lapDistPct')
        wrapped = (
            is_finite_number(p_pct) and is_finite_number(c_pct)
            and p_pct >= 0.85 and c_pct <= 0.15
        )
        if not wrapped:
            rollback_runs.add(idx - 1)
            rollback_runs.add(idx)

    for idx in range(len(runs) - 1):
        if idx in rollback_runs or (idx + 1) in rollback_runs:
            continue
        s0, e0 = runs[idx]
        s1, e1 = runs[idx + 1]
        r_end, r_next = rows[e0], rows[s1]
        if not _is_continuous_step(r_end, r_next):
            continue
        if r_next['lap'] != r_end['lap'] + 1:
            continue
        if _has_midlap_completed_drop(rows, s0, e0):
            continue
        p_pct, n_pct = r_end.get('lapDistPct'), r_next.get('lapDistPct')
        if is_finite_number(p_pct) and is_finite_number(n_pct) and not (p_pct >= 0.85 and n_pct <= 0.15):
            continue

        raw_baseline = r_end.get('lapLastTime')
        baseline_last = float(raw_baseline) if (is_finite_number(raw_baseline) and raw_baseline > 0.0) else None
        base_raw = r_end.get('lapLastTimeRaw')
        base_raw_neg = is_finite_number(base_raw) and base_raw < 0.0
        base_completed = r_end.get('lapCompleted')
        base_completed_valid = _is_valid_completed(base_completed)
        measured_dur = r_next['t'] - rows[s0]['t']
        if measured_dur <= 0:
            measured_dur = r_end['t'] - rows[s0]['t']
        dt_step = _median_step(rows, s0, e0)
        tol = max(0.35, min(1.5, 4.0 * max(dt_step, 1.0 / 60.0) + 0.005 * max(measured_dur, 0.0)))
        identical_tol = max(0.10, 2.5 * dt_step)
        pub_window_s = 3.0
        identical_min_window_s = 2.0
        t_limit = r_next['t'] + pub_window_s

        changed_val = None
        invalidated_after_change = False
        neg_confirmed = False
        baseline_cleared = False
        last_baseline_t = None
        last_cand_t = r_next['t']
        any_completed_inc = False
        last_valid_completed = None

        eff_end, _ = _pre_reset_window_end(r_end, rows, s1, e1, t_limit)
        if eff_end == s1:
            continue

        for j in range(s1, eff_end):
            cand = rows[j]
            last_cand_t = cand['t']
            cand_completed = cand.get('lapCompleted')
            cand_completed_valid = _is_valid_completed(cand_completed)
            if cand_completed_valid:
                last_valid_completed = cand_completed
            completed_inc = base_completed_valid and cand_completed_valid and cand_completed > base_completed
            if completed_inc:
                any_completed_inc = True
            raw_last = cand.get('lapLastTimeRaw')
            val = cand.get('lapLastTime')
            if is_finite_number(raw_last) and raw_last < 0.0:
                if changed_val is not None:
                    invalidated_after_change = True
                    changed_val = None
                if (not base_raw_neg) or completed_inc or (cand['t'] >= r_next['t'] + 1.5):
                    neg_confirmed = True
            elif is_finite_number(val) and val > 0.0:
                val_f = float(val)
                if baseline_last is None or abs(val_f - baseline_last) > 1e-5:
                    changed_val = val_f
                    invalidated_after_change = False
                    neg_confirmed = False
                    baseline_cleared = False
                else:
                    if not baseline_cleared and not invalidated_after_change:
                        last_baseline_t = cand['t']
            else:
                if baseline_last is not None and changed_val is None:
                    baseline_cleared = True

        if invalidated_after_change or (changed_val is None and neg_confirmed):
            continue
        if base_completed_valid and last_valid_completed is not None and last_valid_completed < base_completed and not any_completed_inc:
            continue
        if changed_val is not None:
            if abs(changed_val - measured_dur) <= tol:
                r_end['officialLapTime'] = round(changed_val, 6)
            continue
        if baseline_cleared:
            continue
        full_window_seen = (last_cand_t - r_next['t']) >= identical_min_window_s
        if (
            baseline_last is not None
            and any_completed_inc
            and last_baseline_t is not None
            and full_window_seen
            and (last_baseline_t - r_next['t']) >= identical_min_window_s
            and abs(baseline_last - measured_dur) <= identical_tol
        ):
            r_end['officialLapTime'] = round(baseline_last, 6)
    return rows


def parse_ibt(source, origin=None, include_inactive=False):
    """Parse an .ibt file (path or bytes) into canonical metadata, rows, and channel info."""
    ibt = IbtFile(source)
    rows = _attach_official_lap_times(list(ibt.iter_canonical_rows(origin=origin, include_inactive=include_inactive)))
    meta = _build_ibt_session_meta(ibt, rows, projector_origin=origin)
    return {
        'meta': meta,
        'rows': rows,
        'header': ibt.header,
        'diskSubHeader': ibt.disk_subheader,
        'sessionInfo': ibt.session_info,
        'highRateChannels': ibt.high_rate_channels,
    }


def _video_time_for(meta, t, prefer_latest=False):
    segments = meta.get('syncSegments') or []
    ordered = reversed(segments) if prefer_latest else segments
    for seg in ordered:
        t_start = seg.get('tStart')
        t_end = seg.get('tEnd')
        v_start = seg.get('videoStart')
        if not (is_finite_number(t_start) and is_finite_number(t_end) and is_finite_number(v_start)):
            continue
        if float(t_start) - 1e-6 <= t <= float(t_end) + 1e-6:
            return float(v_start) + (t - float(t_start))
    return None


def _extract_live_segments(live_rows):
    """Group live SHM rows into contiguous pause-free SessionTime segments with monotonic (st, t) anchors."""
    segments = []
    current = []
    for row in live_rows:
        st = row.get('raceTime')
        t = row.get('t')
        if not (is_finite_number(st) and is_finite_number(t)):
            continue
        st_f, t_f = float(st), float(t)
        if current and (row.get('breakBefore') or st_f < current[-1][0] - 0.05 or (st_f - current[-1][0]) > 1.5):
            segments.append(current)
            current = []
        if not current or st_f > current[-1][0] + 1e-6:
            current.append((st_f, t_f))
    if current:
        segments.append(current)

    compiled = []
    for seg in segments:
        offsets = [t - st for st, t in seg]
        compiled.append({
            'stStart': seg[0][0],
            'stEnd': seg[-1][0],
            'tStart': seg[0][1],
            'tEnd': seg[-1][1],
            'offset': statistics.median(offsets),
            'anchors': seg,
            'sts': [pair[0] for pair in seg],
            'sampleCount': len(seg),
        })
    return compiled


def _interpolate_t(seg, st):
    """Linearly interpolate session timeline `t` between nearest monotonic SHM (raceTime, t) anchors."""
    sts = seg.get('sts')
    anchors = seg.get('anchors')
    if not sts or not anchors:
        return max(0.0, st + seg['offset'])
    idx = bisect_left(sts, st)
    if idx <= 0:
        a_st, a_t = anchors[0]
        return max(0.0, a_t + (st - a_st))
    if idx >= len(anchors):
        b_st, b_t = anchors[-1]
        return max(0.0, b_t + (st - b_st))
    a_st, a_t = anchors[idx - 1]
    b_st, b_t = anchors[idx]
    span = b_st - a_st
    if span <= 1e-9:
        return max(0.0, a_t)
    frac = (st - a_st) / span
    return max(0.0, a_t + (b_t - a_t) * frac)


def reconcile_session_with_ibts(session_meta, live_rows, ibt_sources, compact=True):
    """Upgrade a live SHM iRacing session using 1..N chronological .ibt files while preserving OBS video sync.

    iRacing writes a new .ibt file each time the driver leaves the car (ESC/garage) and re-enters,
    so a single stint spanning garage pauses can match multiple .ibt files. All matched files share
    one WGS-84 tangent-plane origin and map each sample's exact SessionTime onto the live timeline `t`.
    """
    sources = list(ibt_sources or [])
    if not sources:
        return dict(session_meta), list(live_rows or [])
    ibts = [src if isinstance(src, IbtFile) else IbtFile(src) for src in sources]
    ibts.sort(key=lambda item: (item.disk_subheader.session_start_time, item.disk_subheader.session_start_date))

    origin = session_meta.get('originLatLon')
    projector = GeoProjector(origin=origin)
    target_session_num = session_meta.get('iracingSessionNum')
    live_segments = _extract_live_segments(live_rows or [])

    if not live_segments:
        if session_meta.get('reservationId'):
            return dict(session_meta), list(live_rows or [])
        # Standalone fallback: no live rows to anchor against.
        rows = []
        t_offset = 0.0
        for idx, ibt in enumerate(ibts):
            part = list(ibt.iter_canonical_rows(origin=projector.origin, include_inactive=False))
            if not part:
                continue
            if projector.origin is None and part[-1].get('originLatLon') is not None:
                projector = GeoProjector(origin=part[-1]['originLatLon'])
            for k, row in enumerate(part):
                row['t'] = round(t_offset + row['t'], 6)
                if idx > 0 and k == 0:
                    row['breakBefore'] = True
                rows.append(compact_iracing_row(row) if compact else row)
            t_offset = rows[-1]['t']
        updated = dict(session_meta)
        built = _build_ibt_session_meta(ibts[-1], rows, projector_origin=projector.origin)
        for key in (
            'carId', 'carName', 'trackId', 'trackName', 'trackConfig', 'trackLengthM',
            'sessionType', 'sectors', 'shiftLights', 'incidents', 'originLatLon', 'iracingSessionId',
            'iracingSubSessionId', 'iracingSessionNum',
        ):
            if built.get(key) is not None:
                updated[key] = built[key]
        updated['telemetrySource'] = 'ibt'
        paths = [str(ibt.path.resolve()) for ibt in ibts if ibt.path is not None]
        if paths:
            updated['ibtPath'] = paths[0]
            updated['ibtPaths'] = paths
        if rows:
            updated['duration'] = rows[-1]['t']
        return updated, rows

    # Live SessionTime is rounded to 4 decimals. Never pad capture windows by a whole tick.
    edge_tol = 0.000051
    reconciled = []
    seg_idx = 0
    prev_seg_used = -1
    prev_t = -1.0
    prev_st = -1.0
    last_info = ibts[0].session_info
    used_ibts = []
    segment_times = [[] for _ in live_segments]

    for ibt in ibts:
        mapper = IracingSampleMapper(ibt.var_headers)
        buf_len = ibt.header.buf_len
        base = ibt.data_offset
        view = memoryview(ibt._data)
        ibt_used = False

        for i in range(ibt.record_count):
            row = mapper.map_sample(view[base + i * buf_len:base + (i + 1) * buf_len], ibt.session_info, projector)
            if not row['active']:
                continue
            if target_session_num is not None and row.get('sessionNum') != target_session_num:
                continue
            st = row['raceTime']
            if prev_st >= 0 and st <= prev_st + 1e-6:
                continue
            while seg_idx < len(live_segments) and st > live_segments[seg_idx]['stEnd'] + edge_tol:
                seg_idx += 1
            if seg_idx >= len(live_segments):
                break
            seg = live_segments[seg_idx]
            if st < seg['stStart'] - edge_tol:
                continue

            mapped_t = round(_interpolate_t(seg, st), 6)
            if mapped_t < prev_t:
                mapped_t = prev_t
            break_before = bool(reconciled) and seg_idx != prev_seg_used
            row['t'] = mapped_t
            row['breakBefore'] = break_before
            row['videoTime'] = _video_time_for(session_meta, mapped_t, prefer_latest=break_before)
            reconciled.append(compact_iracing_row(row) if compact else row)
            segment_times[seg_idx].append(st)
            prev_t = mapped_t
            prev_st = st
            prev_seg_used = seg_idx
            ibt_used = True
        if ibt_used:
            used_ibts.append(ibt)
            last_info = ibt.session_info

    if not reconciled:
        # Never discard valid live telemetry if the .ibt files did not overlap this stint.
        return dict(session_meta), list(live_rows)

    # Verify full coverage of every live segment before replacing SHM telemetry.
    for seg, times in zip(live_segments, segment_times):
        if not times:
            return dict(session_meta), list(live_rows)
        # A high global row count cannot compensate for a missing section between pits.
        # Allow two 60 Hz ticks of jitter. Older sparse imports may lack one endpoint.
        tolerance = 2 / 60 + edge_tol
        edge_limit = (0.5 + edge_tol) if session_meta.get('reservationId') else 0.11
        if times[0] - seg['stStart'] > edge_limit or seg['stEnd'] - times[-1] > edge_limit:
            return dict(session_meta), list(live_rows)
        idx = 0
        for st in seg['sts']:
            if st < times[0] or st > times[-1]:
                continue
            while idx < len(times) and times[idx] < st - tolerance:
                idx += 1
            if idx == len(times) or times[idx] > st + tolerance:
                return dict(session_meta), list(live_rows)
    if live_rows and len(reconciled) < int(math.floor(len(live_rows) * 0.85)):
        return dict(session_meta), list(live_rows)

    _attach_official_lap_times(reconciled)
    updated = dict(session_meta)
    for meta_key, info_key in (
        ('carId', 'carId'),
        ('carName', 'carName'),
        ('trackId', 'trackId'),
        ('trackName', 'trackName'),
        ('trackConfig', 'trackConfig'),
        ('trackLengthM', 'trackLengthM'),
        ('iracingSessionId', 'iracingSessionId'),
        ('iracingSubSessionId', 'iracingSubSessionId'),
    ):
        if last_info.get(info_key) is not None:
            updated[meta_key] = last_info[info_key]
    if last_info.get('sectors'):
        updated['sectors'] = last_info['sectors']
    if last_info.get('shiftLights'):
        updated['shiftLights'] = last_info['shiftLights']
    incidents = max((r['incidents'] for r in reconciled if isinstance(r.get('incidents'), int)), default=None)
    if incidents is not None:
        updated['incidents'] = incidents
    if projector.origin is not None:
        updated['originLatLon'] = projector.origin
    explicit_session_num = updated.get('iracingSessionNum')
    if explicit_session_num is not None and used_ibts:
        try:
            race_result = extract_official_race_result(used_ibts[-1].yaml_data, session_num=explicit_session_num)
            if race_result:
                updated['officialRace'] = race_result
        except Exception:
            pass
    updated['telemetrySource'] = 'ibt'
    updated['duration'] = reconciled[-1]['t']
    paths = [str(ibt.path.resolve()) for ibt in used_ibts if ibt.path is not None]
    if paths:
        updated['ibtPath'] = paths[0]
        updated['ibtPaths'] = paths
    return updated, reconciled


def reconcile_session_with_ibt(session_meta, live_rows, ibt_source, compact=True):
    """Single-.ibt convenience wrapper over reconcile_session_with_ibts."""
    return reconcile_session_with_ibts(session_meta, live_rows, [ibt_source], compact=compact)


def _wait_for_stable_file(path, stability_seconds=0.3, timeout=3.0, poll=0.05):
    deadline = time.monotonic() + max(0.0, timeout)
    last_sig = None
    stable_since = None
    while True:
        try:
            st = path.stat()
            sig = (st.st_size, st.st_mtime_ns)
        except OSError:
            return False
        now = time.monotonic()
        if sig == last_sig and sig[0] > 0:
            if stable_since is None:
                stable_since = now
            if now - stable_since >= stability_seconds:
                return True
        else:
            last_sig = sig
            stable_since = now
        if now >= deadline:
            return False
        time.sleep(min(poll, max(0.0, deadline - now)))


def find_center_ibts(directories, meta, live_st_range, authorization):
    """Resolve a single Center capture in the uploader, never a general search on retry."""
    observed = meta.get('ibtCandidates')
    created, ended = meta.get('created'), meta.get('ended')
    if (not isinstance(observed, list) or not meta.get('reservationId')
            or not is_finite_number(created) or not is_finite_number(ended) or created > ended
            or meta.get('iracingSessionNum') is None or live_st_range is None):
        return []

    paths = {Path(p).resolve() for p in observed if p}
    file_ids = meta.get('ibtCandidateIds', {})
    deadline = ended + IBT_FLUSH_GRACE_SECONDS
    # Only a fresh snapshot and two positive online IDs permit a late discovery.
    # Allow a final flush even if an earlier pit exit already produced a candidate.
    online = all(is_finite_number(meta.get(k)) and meta[k] > 0
                 for k in ('iracingSessionId', 'iracingSubSessionId'))
    expected = (meta['reservationId'], meta.get('authorizationGeneration'))
    late = set()
    if (online and expected[1] is not None and meta.get('ibtDiscoverUntil') == deadline
            and authorization() == expected):
        delay = min(IBT_FLUSH_GRACE_SECONDS, deadline - time.time())
        if delay > 0:
            time.sleep(delay)
        for directory in directories:
            if authorization() != expected:
                break
            for path in Path(directory).glob('*.ibt'):
                try:
                    path = path.resolve()
                    if path not in paths and created <= path.stat().st_mtime <= deadline:
                        late.add(path)
                except OSError:
                    continue

    def belongs_to_capture(path, stat, disk, info):
        mtime_limit = deadline if path in late else (ended + max(IBT_FLUSH_GRACE_SECONDS, 15.0))
        if not created - 1 <= stat.st_mtime <= mtime_limit:
            return False
        if any(meta.get(k) is not None and info.get(k) != meta[k] for k in ('trackId', 'carId')):
            return False
        if path in late:
            return authorization() == expected and int(created) <= disk.session_start_date <= ended
        # A reused filename is not proof of ownership. Permit clock skew only for
        # observed online files with exact IDs, also verified by find_matching_ibts.
        identity = file_ids.get(str(path))
        if identity is not None and identity != [stat.st_dev, stat.st_ino]:
            return False
        if not online or identity is None:
            return int(created) - 1 <= disk.session_start_date <= ended
        return disk.session_start_date <= ended or stat.st_mtime <= ended

    matched = find_matching_ibts(
        directories, meta, started_after=created, live_st_range=live_st_range,
        candidate_paths=paths | late, stability_seconds=0.25, timeout=1.5,
        candidate_filter=belongs_to_capture,
    )
    if late and authorization() != expected:
        return [path for path in matched if path not in late]
    return matched


def find_matching_ibts(
    telemetry_dir,
    session_meta,
    started_after=None,
    live_st_range=None,
    stability_seconds=0.0,
    timeout=0.0,
    candidate_paths=None,
    candidate_filter=None,
):
    """Locate all .ibt files in telemetry_dir (single path or iterable) matching session_meta, chronologically."""
    candidate_keys = None
    if candidate_paths is not None:
        candidate_keys = set()
        for raw_cand in candidate_paths:
            if not raw_cand:
                continue
            cand = Path(raw_cand)
            try:
                candidate_keys.add(os.path.normcase(str(cand.resolve())))
            except OSError:
                candidate_keys.add(os.path.normcase(str(cand)))
        if not candidate_keys:
            return []

    if isinstance(telemetry_dir, (list, tuple, set)):
        raw_dirs = list(telemetry_dir)
    else:
        raw_dirs = [telemetry_dir] if telemetry_dir is not None else []

    directories = []
    seen_dirs = set()
    for raw in raw_dirs:
        if raw is None:
            continue
        d = Path(raw)
        if not d.is_dir():
            continue
        try:
            key = os.path.normcase(str(d.resolve()))
        except OSError:
            key = os.path.normcase(str(d))
        if key not in seen_dirs:
            seen_dirs.add(key)
            directories.append(d)
    if not directories and not candidate_keys:
        return []

    target_sub = session_meta.get('iracingSubSessionId')
    target_sid = session_meta.get('iracingSessionId')
    target_track = session_meta.get('trackId')
    target_car = session_meta.get('carId')
    created = session_meta.get('created')
    ended = session_meta.get('ended')

    deadline = time.monotonic() + max(0.0, float(timeout or 0.0))

    def _scan():
        raw_candidates = []
        seen_files = set()
        if candidate_keys is not None:
            for raw_cand in candidate_paths:
                if not raw_cand:
                    continue
                p = Path(raw_cand)
                if not p.is_file():
                    continue
                try:
                    rp = p.resolve()
                    key = os.path.normcase(str(rp))
                except OSError:
                    key = os.path.normcase(str(p))
                if key in seen_files:
                    continue
                seen_files.add(key)
                try:
                    raw_candidates.append((p.stat().st_mtime, p))
                except OSError:
                    continue
        else:
            for directory in directories:
                try:
                    for p in directory.glob('*.ibt'):
                        try:
                            rp = p.resolve()
                            key = os.path.normcase(str(rp))
                        except OSError:
                            rp = p
                            key = os.path.normcase(str(p))
                        if key in seen_files:
                            continue
                        seen_files.add(key)
                        try:
                            raw_candidates.append((p.stat().st_mtime, p))
                        except OSError:
                            continue
                except OSError:
                    continue

        raw_candidates.sort(key=lambda item: item[0], reverse=True)
        matched = []
        had_pending_locked = False
        for _, path in raw_candidates[:30]:
            try:
                stat = path.stat()
            except OSError:
                continue
            if started_after is not None and stat.st_mtime < started_after - 5.0:
                continue
            if created is not None and stat.st_mtime < float(created) - 60.0:
                continue
            if ended is not None and candidate_keys is None and stat.st_mtime > float(ended) + 120.0:
                continue
            if stability_seconds > 0 and timeout > 0:
                wait_limit = min(3.0, max(0.2, deadline - time.monotonic()))
                if not _wait_for_stable_file(path, stability_seconds=stability_seconds, timeout=wait_limit):
                    had_pending_locked = True
                    continue
            try:
                parsed = _read_ibt_metadata_only(path)
            except (OSError, ValueError):
                had_pending_locked = True
                continue
            if parsed is None:
                continue
            _, disk, info = parsed
            if candidate_filter is not None and not candidate_filter(path, stat, disk, info):
                continue
            cand_sub = info.get('iracingSubSessionId')
            cand_sid = info.get('iracingSessionId')
            has_exact_session_ids = bool(target_sub and cand_sub == target_sub and target_sid and cand_sid == target_sid)
            max_date_skew = 86400.0 if (has_exact_session_ids and (ended is None or stat.st_mtime <= float(ended) + 120.0)) else 120.0
            if ended is not None and disk.session_start_date > 0 and disk.session_start_date > float(ended) + max_date_skew:
                continue
            if target_sub and cand_sub != target_sub:
                continue
            if cand_sub and target_sub is not None and cand_sub != target_sub:
                continue
            if target_sid and cand_sid != target_sid:
                continue
            if cand_sid and target_sid is not None and cand_sid != target_sid:
                continue
            if target_track is not None and info.get('trackId') is not None and info['trackId'] != target_track:
                continue
            if target_car is not None and info.get('carId') is not None and info['carId'] != target_car:
                continue
            if live_st_range is not None and disk.session_end_time >= disk.session_start_time > 0:
                min_st, max_st = live_st_range
                if disk.session_end_time < min_st - 5.0 or disk.session_start_time > max_st + 5.0:
                    continue
            matched.append((disk.session_start_time, stat.st_mtime, path))

        matched.sort(key=lambda item: (item[0], item[1]))
        return [item[2] for item in matched], had_pending_locked

    last_found = []
    while True:
        found, had_pending_locked = _scan()
        if found:
            last_found = found
        if (found and not had_pending_locked) or time.monotonic() >= deadline:
            return last_found or found
        time.sleep(min(0.25, max(0.01, deadline - time.monotonic())))


def find_matching_ibt(telemetry_dir, session_meta, started_after=None, stability_seconds=0.0, timeout=0.0):
    """Locate the newest .ibt file in telemetry_dir matching session_meta."""
    matches = find_matching_ibts(
        telemetry_dir,
        session_meta,
        started_after=started_after,
        stability_seconds=stability_seconds,
        timeout=timeout,
    )
    return matches[-1] if matches else None
