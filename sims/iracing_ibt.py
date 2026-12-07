"""Pure-Python iRacing .ibt binary telemetry parser and OBS-aligned post-session reconciliation."""
import math
from pathlib import Path
import statistics
import time

from sims.iracing_vars import (
    IRSDK_DISK_SUBHEADER_OFFSET,
    IRSDK_DISK_SUBHEADER_SIZE,
    IRSDK_HEADER_SIZE,
    IracingSampleMapper,
    parse_disk_subheader,
    parse_header,
    parse_var_headers,
)
from sims.iracing_yaml import extract_session_info, parse_iracing_yaml
from sims.schema import GeoProjector, SIM_IRACING, is_finite_number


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


def parse_ibt(source, origin=None, include_inactive=False):
    """Parse an .ibt file (path or bytes) into canonical metadata, rows, and channel info."""
    ibt = IbtFile(source)
    rows = list(ibt.iter_canonical_rows(origin=origin, include_inactive=include_inactive))
    meta = _build_ibt_session_meta(ibt, rows, projector_origin=origin)
    return {
        'meta': meta,
        'rows': rows,
        'header': ibt.header,
        'diskSubHeader': ibt.disk_subheader,
        'sessionInfo': ibt.session_info,
        'highRateChannels': ibt.high_rate_channels,
    }


def _video_time_for(meta, t):
    segments = meta.get('syncSegments') or []
    best = None
    for seg in segments:
        t_start = seg.get('tStart')
        t_end = seg.get('tEnd')
        v_start = seg.get('videoStart')
        if not (is_finite_number(t_start) and is_finite_number(t_end) and is_finite_number(v_start)):
            continue
        if t_start - 1e-6 <= t <= t_end + 1e-6:
            best = float(v_start) + max(0.0, t - float(t_start))
    return best


def _extract_live_segments(live_rows):
    """Group live SHM rows into contiguous pause-free SessionTime segments with their t offsets."""
    segments = []
    current = []
    for row in live_rows:
        st = row.get('raceTime')
        t = row.get('t')
        if not (is_finite_number(st) and is_finite_number(t)):
            continue
        if current and (row.get('breakBefore') or st < current[-1][0] - 0.05 or (st - current[-1][0]) > 1.5):
            segments.append(current)
            current = []
        current.append((float(st), float(t)))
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
        })
    return compiled


def reconcile_session_with_ibt(session_meta, live_rows, ibt_source):
    """Upgrade a live SHM iRacing session with lossless .ibt rows while preserving OBS video sync.

    Maps each .ibt sample's exact SessionTime onto the live pause-free timeline `t` and recomputes
    `videoTime` from `session_meta['syncSegments']` so video alignment stays drift-free.
    """
    ibt = ibt_source if isinstance(ibt_source, IbtFile) else IbtFile(ibt_source)
    origin = session_meta.get('originLatLon')
    projector = GeoProjector(origin=origin)
    mapper = IracingSampleMapper(ibt.var_headers)

    target_session_num = session_meta.get('iracingSessionNum')
    live_segments = _extract_live_segments(live_rows or [])

    if not live_segments:
        # Standalone fallback: no live rows to anchor against.
        rows = list(ibt.iter_canonical_rows(origin=origin, include_inactive=False))
        updated = dict(session_meta)
        built = _build_ibt_session_meta(ibt, rows, projector_origin=projector.origin)
        for key in (
            'carId', 'carName', 'trackId', 'trackName', 'trackConfig', 'trackLengthM',
            'sessionType', 'sectors', 'incidents', 'originLatLon', 'iracingSessionId',
            'iracingSubSessionId', 'iracingSessionNum', 'ibtPath',
        ):
            if built.get(key) is not None:
                updated[key] = built[key]
        updated['telemetrySource'] = 'ibt'
        if rows:
            updated['duration'] = rows[-1]['t']
        return updated, rows

    buf_len = ibt.header.buf_len
    base = ibt.data_offset
    view = memoryview(ibt._data)
    edge_tol = 0.25

    reconciled = []
    seg_idx = 0
    prev_seg_used = -1
    prev_t = -1.0

    for i in range(ibt.record_count):
        row = mapper.map_sample(view[base + i * buf_len:base + (i + 1) * buf_len], ibt.session_info, projector)
        if not row['active']:
            continue
        if target_session_num is not None and row.get('sessionNum') != target_session_num:
            continue
        st = row['raceTime']
        while seg_idx < len(live_segments) and st > live_segments[seg_idx]['stEnd'] + edge_tol:
            seg_idx += 1
        if seg_idx >= len(live_segments):
            break
        seg = live_segments[seg_idx]
        if st < seg['stStart'] - edge_tol:
            continue

        mapped_t = round(max(0.0, st + seg['offset']), 6)
        # Keep monotonic timeline across adjacent segments.
        if mapped_t < prev_t:
            mapped_t = prev_t
        break_before = bool(reconciled) and seg_idx != prev_seg_used
        row['t'] = mapped_t
        row['breakBefore'] = break_before
        row['videoTime'] = _video_time_for(session_meta, mapped_t)
        row['originLatLon'] = projector.origin
        reconciled.append(row)
        prev_t = mapped_t
        prev_seg_used = seg_idx

    if not reconciled:
        # Never discard valid live telemetry if the .ibt did not overlap this stint.
        return dict(session_meta), list(live_rows)

    updated = dict(session_meta)
    info = ibt.session_info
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
        if info.get(info_key) is not None:
            updated[meta_key] = info[info_key]
    if info.get('sectors'):
        updated['sectors'] = info['sectors']
    incidents = max((r['incidents'] for r in reconciled if isinstance(r.get('incidents'), int)), default=None)
    if incidents is not None:
        updated['incidents'] = incidents
    if projector.origin is not None:
        updated['originLatLon'] = projector.origin
    updated['telemetrySource'] = 'ibt'
    updated['duration'] = reconciled[-1]['t']
    if ibt.path is not None:
        updated['ibtPath'] = str(ibt.path.resolve())
    return updated, reconciled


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
            return sig[0] > 0
        time.sleep(min(poll, max(0.0, deadline - now)))


def find_matching_ibt(telemetry_dir, session_meta, started_after=None, stability_seconds=0.0, timeout=0.0):
    """Locate the .ibt file in telemetry_dir matching session_meta (newest matching candidate)."""
    directory = Path(telemetry_dir)
    if not directory.is_dir():
        return None
    candidates = sorted(directory.glob('*.ibt'), key=lambda p: p.stat().st_mtime, reverse=True)
    target_sub = session_meta.get('iracingSubSessionId')
    target_sid = session_meta.get('iracingSessionId')
    target_track = session_meta.get('trackId')
    target_car = session_meta.get('carId')
    created = session_meta.get('created')

    for path in candidates[:20]:
        try:
            stat = path.stat()
        except OSError:
            continue
        if started_after is not None and stat.st_mtime < started_after - 5.0:
            continue
        if created is not None and stat.st_mtime < float(created) - 300.0:
            continue
        if stability_seconds > 0 and timeout > 0:
            if not _wait_for_stable_file(path, stability_seconds=stability_seconds, timeout=timeout):
                continue
        try:
            parsed = _read_ibt_metadata_only(path)
        except (OSError, ValueError):
            continue
        if parsed is None:
            continue
        _, _, info = parsed
        if target_sub and info.get('iracingSubSessionId') and info['iracingSubSessionId'] != target_sub:
            continue
        if target_sid and info.get('iracingSessionId') and info['iracingSessionId'] != target_sid:
            continue
        if target_track is not None and info.get('trackId') is not None and info['trackId'] != target_track:
            continue
        if target_car is not None and info.get('carId') is not None and info['carId'] != target_car:
            continue
        return path
    return None
