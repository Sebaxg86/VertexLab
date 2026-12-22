"""FH6 324-byte little-endian Data Out decoder. See README for source."""
import math
import struct

def decode(data):
    if len(data) != 324:
        raise ValueError(f'Expected 324 bytes, received {len(data)}')
    def f(offset):
        value = struct.unpack_from('<f', data, offset)[0]
        if not math.isfinite(value):
            raise ValueError('Non-finite telemetry')
        return value
    return dict(active=struct.unpack_from('<i', data)[0] == 1,
                timestamp=struct.unpack_from('<I', data, 4)[0],
                x=f(244), y=f(248), z=f(252), speed=f(256)*3.6,
                distance=f(292), lapTime=f(304), raceTime=f(308),
                lap=struct.unpack_from('<H', data, 312)[0],
                racePosition=data[314],
                carOrdinal=struct.unpack_from('<i', data, 212)[0],
                carClass=struct.unpack_from('<i', data, 216)[0],
                carPI=struct.unpack_from('<i', data, 220)[0],
                rpm=f(16), engineMaxRpm=f(8), gear=data[319],
                smashableVelDiff=f(236), smashableMass=f(240),
                steer=struct.unpack_from('<b', data, 320)[0],
                accelX=f(20), accelY=f(24), accelZ=f(28),
                tireTempsC=[(f(268+i*4)-32)*5/9 for i in range(4)],
                tireSlipCombined=[f(180+i*4) for i in range(4)],
                tireSlipRatio=[f(84+i*4) for i in range(4)],
                suspension=[f(68+i*4) for i in range(4)],
                throttle=data[315]/255*100, brake=data[316]/255*100)

def _is_finite_num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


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
    if not (_is_finite_num(pt) and _is_finite_num(ct)):
        return False
    dt = ct - pt
    if dt < 0.0 or dt > 1.0:
        return False
    pts, cts = prev.get('timestamp'), cur.get('timestamp')
    if _is_finite_num(pts) and _is_finite_num(cts) and cts < pts:
        return False
    prt, crt = prev.get('raceTime'), cur.get('raceTime')
    if _is_finite_num(prt) and _is_finite_num(crt) and (crt + 1e-3 < prt):
        return False
    step = math.hypot(cur['x'] - prev['x'], cur['z'] - prev['z'])
    if step > 100.0:
        return False
    return True


def _has_midlap_completed_drop(lrows):
    max_completed = None
    last_completed = None
    for r in lrows:
        cc = r.get('lapCompleted')
        if _is_valid_completed(cc):
            last_completed = cc
            if max_completed is None or cc > max_completed:
                max_completed = cc
    return max_completed is not None and last_completed < max_completed


def _pre_reset_window_end(r_end, nxt_rows, limit_t):
    cont_end = 0
    for idx, cand in enumerate(nxt_rows):
        if cand['t'] > limit_t:
            break
        if idx > 0 and not _is_continuous_step(nxt_rows[idx - 1], cand):
            break
        cont_end = idx + 1
    base_completed = r_end.get('lapCompleted')
    if not _is_valid_completed(base_completed) or cont_end == 0:
        return cont_end, cont_end
    suffix_max = [-1] * (cont_end + 1)
    for k in range(cont_end - 1, -1, -1):
        cc = nxt_rows[k].get('lapCompleted')
        suffix_max[k] = cc if (_is_valid_completed(cc) and cc > suffix_max[k + 1]) else suffix_max[k + 1]
    hi = base_completed
    for k in range(cont_end):
        cc = nxt_rows[k].get('lapCompleted')
        if _is_valid_completed(cc):
            if cc < hi and suffix_max[k + 1] < hi:
                return k, cont_end
            if cc > hi:
                hi = cc
    return cont_end, cont_end


def _is_midlap_pit(row):
    return (
        row.get('onPitRoad') is True
        or row.get('trackSurface') == 1
        or (row.get('trackSurface') == 2 and row.get('onPitRoad') is None)
    )


def _median_step(rows):
    dts = []
    limit = min(len(rows), 21)
    for i in range(1, limit):
        dt = rows[i]['t'] - rows[i - 1]['t']
        if _is_finite_num(dt) and dt > 0:
            dts.append(float(dt))
    if not dts:
        return 1.0 / 60.0
    dts.sort()
    mid = dts[len(dts) // 2]
    return max(1.0 / 60.0, min(1.0, mid))


def _infer_track_length_m(laps):
    for lap in laps:
        for r in lap['rows']:
            tl = r.get('trackLengthM')
            if _is_finite_num(tl) and tl > 0:
                return float(tl)
    ratios = []
    for lap in laps:
        for r in lap['rows']:
            pct = r.get('lapDistPct')
            dist = r.get('lapDist')
            if _is_finite_num(pct) and _is_finite_num(dist) and pct >= 0.5 and dist > 100.0:
                ratios.append(float(dist) / float(pct))
    if ratios:
        ratios.sort()
        return ratios[len(ratios) // 2]
    span_ds = []
    for lap in laps:
        lrows = lap['rows']
        if len(lrows) < 2:
            continue
        p0, p1 = lrows[0].get('lapDistPct'), lrows[-1].get('lapDistPct')
        if _is_finite_num(p0) and _is_finite_num(p1) and p0 <= 0.05 and p1 >= 0.95:
            d_end = lrows[-1].get('d', 0.0)
            if _is_finite_num(d_end) and d_end > 100.0:
                span_ds.append(float(d_end))
    return max(span_ds) if span_ds else None


def analyze(rows):
    laps = []
    is_iracing = bool(rows) and rows[0].get('sim') == 'iracing'
    for row in rows:
        row = dict(row)
        prev_lap = laps[-1] if laps else None
        previous = prev_lap['rows'][-1] if prev_lap and prev_lap['rows'] else None
        step = math.hypot(row['x']-previous['x'], row['z']-previous['z']) if previous else 0
        # Gaps and teleports break the polyline and do not add fictitious distance.
        is_gap = bool(previous and (row.get('breakBefore') or row['t']-previous['t'] > 1 or step > 100))
        new_lap = (
            not laps
            or row['lap'] != prev_lap['number']
            or row['timestamp'] < previous['timestamp']
            or (is_iracing and not _is_continuous_step(previous, row))
        )
        if new_lap:
            laps.append(dict(number=row['lap'], rows=[], partial=True))
            previous = None
            step = 0
            is_gap = False
        lap = laps[-1]
        row['gap'] = is_gap
        row['d'] = (previous['d'] if previous else 0) + (step if not is_gap else 0)
        lap['rows'].append(row)

    if is_iracing and laps:
        def is_pit_only(item):
            lrows = item['rows']
            return bool(lrows) and all(
                r.get('onPitRoad') is True or r.get('trackSurface') in (1, 2) for r in lrows
            ) and any(
                r.get('onPitRoad') is True or r.get('trackSurface') == 1 for r in lrows
            )
        def is_parked_pit_box(item):
            return bool(item['rows']) and all(
                r.get('trackSurface') == 1 for r in item['rows']
            ) and item['rows'][-1]['d'] < 10.0

        merged = []
        idx = 0
        while idx < len(laps):
            cur = laps[idx]
            if idx + 1 < len(laps) and is_pit_only(cur):
                nxt = laps[idx + 1]
                c_end = cur['rows'][-1]
                n_start = nxt['rows'][0]
                c_pct = c_end.get('lapDistPct')
                n_pct = n_start.get('lapDistPct')
                if (
                    _is_continuous_step(c_end, n_start)
                    and nxt['number'] >= cur['number']
                    and _is_finite_num(c_pct) and c_pct >= 0.90
                    and _is_finite_num(n_pct) and n_pct <= 0.05
                ):
                    rebuilt = []
                    for r in cur['rows'] + nxt['rows']:
                        r = dict(r)
                        p = rebuilt[-1] if rebuilt else None
                        s = math.hypot(r['x'] - p['x'], r['z'] - p['z']) if p else 0
                        g = bool(p and (r.get('breakBefore') or r['t'] - p['t'] > 1 or s > 100))
                        r['gap'] = g
                        r['d'] = (p['d'] if p else 0) + (s if not g else 0)
                        rebuilt.append(r)
                    merged.append(dict(nxt, rows=rebuilt, outlap=True))
                    idx += 2
                    continue
            merged.append(cur)
            idx += 1
        filtered = [item for item in merged if not is_parked_pit_box(item)]
        laps = filtered if filtered else merged

    # Explicit iRacing rollback detection BEFORE official timing and BEFORE renumbering.
    if is_iracing and len(laps) > 1:
        for i in range(1, len(laps)):
            prev_lap = laps[i - 1]
            cur_lap = laps[i]
            if cur_lap['number'] >= prev_lap['number']:
                continue
            p_end = prev_lap['rows'][-1]
            c_start = cur_lap['rows'][0]
            if not _is_continuous_step(p_end, c_start):
                continue
            p_pct, c_pct = p_end.get('lapDistPct'), c_start.get('lapDistPct')
            wrapped = _is_finite_num(p_pct) and _is_finite_num(c_pct) and p_pct >= 0.85 and c_pct <= 0.15
            if not wrapped:
                for target in (prev_lap, cur_lap):
                    target['lapRollback'] = True
                    target['invalid'] = True
                    target['partial'] = True
                    target['recordEligible'] = False
                    target['invalidReason'] = 'lap_rollback'

    track_len_m = _infer_track_length_m(laps) if is_iracing else None

    def is_valid_crossing(index):
        if index + 1 >= len(laps):
            return False
        cur_lap = laps[index]
        next_lap = laps[index + 1]
        if cur_lap.get('lapRollback') or next_lap.get('lapRollback'):
            return False
        if next_lap['number'] != cur_lap['number'] + 1:
            return False
        r_end = cur_lap['rows'][-1]
        r_next = next_lap['rows'][0]
        if not _is_continuous_step(r_end, r_next):
            return False
        p_pct, n_pct = r_end.get('lapDistPct'), r_next.get('lapDistPct')
        if _is_finite_num(p_pct) and _is_finite_num(n_pct) and not (p_pct >= 0.85 and n_pct <= 0.15):
            return False
        if _has_midlap_completed_drop(cur_lap['rows']):
            return False
        eff_end, _ = _pre_reset_window_end(r_end, next_lap['rows'], r_next['t'] + 3.0)
        if eff_end == 0:
            return False
        return True

    def extract_official_time(index):
        lap = laps[index]
        lrows = lap['rows']
        if is_iracing and lap.get('lapRollback'):
            return None, False
        if not is_iracing:
            for r in reversed(lrows):
                val = r.get('officialLapTime')
                if _is_finite_num(val) and val > 0:
                    return float(val), False
            return None, False

        crossing = is_valid_crossing(index)
        if not crossing:
            return None, False

        r_end = lrows[-1]
        r_next = laps[index + 1]['rows'][0]
        measured_dur = r_next['t'] - lrows[0]['t']
        if measured_dur <= 0:
            measured_dur = max((r.get('lapTime') or 0.0 for r in lrows if _is_finite_num(r.get('lapTime'))), default=0.0)
        dt_step = _median_step(lrows)
        tol = max(0.35, min(1.5, 4.0 * max(dt_step, 1.0 / 60.0) + 0.005 * max(measured_dur, 0.0)))
        identical_tol = max(0.10, 2.5 * dt_step)

        nxt_rows = laps[index + 1]['rows']
        raw_baseline = r_end.get('lapLastTime')
        baseline = float(raw_baseline) if (_is_finite_num(raw_baseline) and raw_baseline > 0.0) else None
        base_raw = r_end.get('lapLastTimeRaw')
        base_raw_neg = _is_finite_num(base_raw) and base_raw < 0.0
        base_completed = r_end.get('lapCompleted')
        base_completed_valid = _is_valid_completed(base_completed)

        # Scan the full SDK publication window before accepting identical times or embedded fallbacks.
        pub_window_s = 3.0
        identical_min_window_s = 2.0
        limit_t = r_next['t'] + pub_window_s

        changed_val = None
        invalidated_after_change = False
        neg_confirmed = False
        baseline_cleared = False
        last_baseline_t = None
        last_cand_t = r_next['t']
        saw_cand_completed = False
        any_completed_inc = False
        last_valid_completed = None

        eff_end, cont_end = _pre_reset_window_end(r_end, nxt_rows, limit_t)
        if eff_end == 0:
            return None, False

        for c_idx in range(eff_end):
            cand = nxt_rows[c_idx]
            last_cand_t = cand['t']
            cand_completed = cand.get('lapCompleted')
            cand_completed_valid = _is_valid_completed(cand_completed)
            if cand_completed_valid:
                saw_cand_completed = True
                last_valid_completed = cand_completed
            completed_inc = base_completed_valid and cand_completed_valid and cand_completed > base_completed
            if completed_inc:
                any_completed_inc = True
            raw_last = cand.get('lapLastTimeRaw')
            val = cand.get('lapLastTime')
            if _is_finite_num(raw_last) and raw_last < 0.0:
                if changed_val is not None:
                    invalidated_after_change = True
                    changed_val = None
                if (not base_raw_neg) or completed_inc or (cand['t'] >= r_next['t'] + 1.5):
                    neg_confirmed = True
            elif _is_finite_num(val) and val > 0.0:
                val_f = float(val)
                if baseline is None or abs(val_f - baseline) > 1e-5:
                    changed_val = val_f
                    invalidated_after_change = False
                    neg_confirmed = False
                    baseline_cleared = False
                else:
                    if not baseline_cleared and not invalidated_after_change:
                        last_baseline_t = cand['t']
            else:
                if baseline is not None and changed_val is None:
                    baseline_cleared = True

        if invalidated_after_change or (changed_val is None and neg_confirmed):
            return None, True
        if base_completed_valid and last_valid_completed is not None and last_valid_completed < base_completed and not any_completed_inc:
            return None, False
        if changed_val is not None:
            if abs(changed_val - measured_dur) <= tol:
                return changed_val, False
            return None, False
        if baseline_cleared:
            return None, False

        full_window_seen = (last_cand_t - r_next['t']) >= identical_min_window_s
        if (
            baseline is not None
            and any_completed_inc
            and last_baseline_t is not None
            and full_window_seen
            and (last_baseline_t - r_next['t']) >= identical_min_window_s
            and abs(baseline - measured_dur) <= identical_tol
        ):
            return baseline, False

        # Never let embedded officialLapTime reintroduce a stale baseline, unadvanced lap, or post-reset sample.
        if eff_end < cont_end:
            return None, False
        if base_completed_valid and saw_cand_completed and not any_completed_inc:
            return None, False
        if last_baseline_t is not None:
            return None, False

        for r in reversed(lrows):
            val = r.get('officialLapTime')
            if _is_finite_num(val) and val > 0.0:
                val_f = float(val)
                if abs(val_f - measured_dur) > tol:
                    return None, False
                if baseline is not None and abs(val_f - baseline) <= 1e-5:
                    return None, False
                return val_f, False
        return None, False

    def is_complete_non_iracing(index):
        lap = laps[index]
        lrows = lap['rows']
        if len(lrows) < 2 or any(r['gap'] for r in lrows) or lap.get('outlap'):
            return False
        first_pct = lrows[0].get('lapDistPct')
        last_pct = lrows[-1].get('lapDistPct')
        first_surface = lrows[0].get('trackSurface')
        if (_is_finite_num(first_pct) and first_pct > 0.05) or first_surface in (1, 2):
            return False
        if _is_finite_num(last_pct) and last_pct < 0.90:
            return False
        if index > 0 and index < len(laps)-1:
            return True
        lt0 = lrows[0].get('lapTime')
        max_lt = max((r.get('lapTime') or 0 for r in lrows if _is_finite_num(r.get('lapTime'))), default=0)
        if not _is_finite_num(lt0) or max_lt <= 0:
            return False
        if index == 0 and len(laps) > 1:
            return 0 <= lt0 <= 1.0 and laps[1]['number'] != lap['number']
        if index == len(laps)-1:
            if not (0 <= lt0 <= 1.0):
                return False
            line_row = lrows[0] if index > 0 else next((r for r in lrows if _is_finite_num(r.get('lapTime')) and r['lapTime'] > 0), lrows[0])
            close_dist = math.hypot(lrows[-1]['x']-line_row['x'], lrows[-1]['z']-line_row['z'])
            lap_d = lrows[-1]['d']
            prev_ds = [laps[j]['rows'][-1]['d'] for j in range(len(laps)-1) if len(laps[j]['rows']) > 1 and laps[j]['rows'][-1]['d'] > 100]
            ref_d = prev_ds[-1] if prev_ds else 0
            if ref_d > 0:
                return close_dist <= 60 and lap_d >= ref_d*.85
            return lap_d >= 200 and max_lt >= 10 and close_dist <= 60
        return False

    def _median_pct_step(lrows):
        dps = []
        limit = min(len(lrows), 21)
        for i in range(1, limit):
            p0, p1 = lrows[i - 1].get('lapDistPct'), lrows[i].get('lapDistPct')
            if _is_finite_num(p0) and _is_finite_num(p1):
                dp = float(p1) - float(p0)
                if 0.0 < dp < 0.2:
                    dps.append(dp)
        if not dps:
            return 0.0
        dps.sort()
        return dps[len(dps) // 2]

    def classify_iracing_lap(index, official, sdk_invalidated):
        lap = laps[index]
        lrows = lap['rows']
        r0, r1 = lrows[0], lrows[-1]
        dt_step = _median_step(lrows)
        pct_step = _median_pct_step(lrows)
        is_rollback = bool(lap.get('lapRollback'))
        is_outlap = bool(
            lap.get('outlap')
            or r0.get('onPitRoad') is True
            or r0.get('trackSurface') == 1
            or (r0.get('trackSurface') == 2 and r0.get('onPitRoad') is not False)
        )
        if is_outlap:
            lap['outlap'] = True
        pit_road = any(_is_midlap_pit(r) for r in lrows[1:])
        has_gap = len(lrows) < 2 or any(r['gap'] for r in lrows)

        lt0 = r0.get('lapTime')
        max_lt = max((r.get('lapTime') or 0.0 for r in lrows if _is_finite_num(r.get('lapTime'))), default=0.0)
        start_speed_ms = max(0.0, float(r0.get('speed') or 0.0)) / 3.6 if _is_finite_num(r0.get('speed')) else 0.0
        end_speed_ms = max(0.0, float(r1.get('speed') or 0.0)) / 3.6 if _is_finite_num(r1.get('speed')) else 0.0
        standing_start = (
            index == 0
            and start_speed_ms < (10.0 / 3.6)
            and _is_finite_num(lt0) and 0.0 <= lt0 <= 1.5
        )

        # Clock integrity check (raw SDK clock + normalized lapTime). Outlaps starting in pit box may carry accumulated clock.
        clock_mismatch = False
        if not is_outlap:
            raw_lt0 = r0.get('lapCurrentTimeRaw')
            if _is_finite_num(raw_lt0):
                if raw_lt0 < 0.0:
                    if not any(
                        r['t'] <= r0['t'] + 1.0 and _is_finite_num(r.get('lapCurrentTimeRaw')) and r['lapCurrentTimeRaw'] >= 0.0
                        for r in lrows[1:]
                    ):
                        clock_mismatch = True
                elif raw_lt0 > 2.0:
                    if not any(
                        r['t'] <= r0['t'] + 1.0 and _is_finite_num(r.get('lapCurrentTimeRaw')) and 0.0 <= r['lapCurrentTimeRaw'] <= 2.0
                        for r in lrows[1:]
                    ):
                        clock_mismatch = True
            if _is_finite_num(lt0) and not (0.0 <= lt0 <= max(1.5, 3.0 * dt_step)):
                clock_mismatch = True
            if not _is_finite_num(lt0) or max_lt <= 0.0:
                if official is None and index == len(laps) - 1:
                    clock_mismatch = True

        # Physical start/end coverage check (no blind 5% / 90% loss on long tracks).
        first_pct = r0.get('lapDistPct')
        last_pct = r1.get('lapDistPct')
        start_ok = True
        if _is_finite_num(first_pct):
            if standing_start:
                start_ok = (first_pct <= 0.15 or first_pct >= 0.85)
            elif track_len_m is not None:
                max_start_m = max(65.0, min(150.0, start_speed_ms * max(dt_step, 1.0 / 60.0) * 6.0 + 45.0))
                start_ok = (first_pct * track_len_m <= max_start_m) or (pct_step > 0.0 and first_pct <= pct_step * 1.25 and first_pct <= 0.05)
            else:
                start_ok = (first_pct <= 0.025)
        end_ok = True
        if _is_finite_num(last_pct):
            if track_len_m is not None:
                max_end_m = max(75.0, min(180.0, end_speed_ms * max(dt_step, 1.0 / 60.0) * 6.0 + 55.0))
                end_ok = ((1.0 - last_pct) * track_len_m <= max_end_m) or (pct_step > 0.0 and (1.0 - last_pct) <= pct_step * 1.25 and last_pct >= 0.95)
            else:
                end_ok = (last_pct >= (0.94 if dt_step >= 0.4 else 0.96))

        crossing_ok = False
        if index < len(laps) - 1:
            if is_valid_crossing(index):
                n_start = laps[index + 1]['rows'][0]
                n_pct = n_start.get('lapDistPct')
                n_speed_ms = max(0.0, float(n_start.get('speed') or 0.0)) / 3.6 if _is_finite_num(n_start.get('speed')) else 0.0
                if _is_finite_num(n_pct):
                    if track_len_m is not None:
                        n_max_m = max(65.0, min(150.0, n_speed_ms * max(dt_step, 1.0 / 60.0) * 6.0 + 45.0))
                        crossing_ok = (n_pct * track_len_m <= n_max_m)
                    else:
                        crossing_ok = (n_pct <= 0.025)
                else:
                    crossing_ok = True
            if index == 0 and not (_is_finite_num(lt0) and 0.0 <= lt0 <= max(1.5, 3.0 * dt_step) and max_lt > 0.0):
                crossing_ok = False
        else:
            # Never certify a final iRacing lap without a confirmed subsequent crossing and SDK publication.
            crossing_ok = False

        if _has_midlap_completed_drop(lrows):
            crossing_ok = False
        invalid = is_rollback or clock_mismatch or sdk_invalidated
        partial = is_rollback or invalid or is_outlap or pit_road or has_gap or (not start_ok) or (not end_ok) or (not crossing_ok)
        timing_source = 'official' if official is not None else 'estimated'
        record_eligible = (not partial) and (not is_outlap) and (not invalid) and (not is_rollback) and (timing_source == 'official')

        reason = None
        if is_rollback:
            reason = 'lap_rollback'
        elif is_outlap:
            reason = 'outlap'
        elif pit_road:
            reason = 'pit_road'
        elif has_gap:
            reason = 'gap'
        elif clock_mismatch:
            reason = 'clock_mismatch'
        elif sdk_invalidated:
            reason = 'sdk_invalidated'
        elif not start_ok or not end_ok:
            reason = 'incomplete_coverage'
        elif not crossing_ok:
            reason = 'unconfirmed_crossing'
        elif timing_source != 'official':
            reason = 'no_official_time'

        lap['lapRollback'] = is_rollback
        lap['invalid'] = invalid
        lap['partial'] = partial
        lap['timingSource'] = timing_source
        lap['recordEligible'] = record_eligible
        lap['invalidReason'] = reason

    for i, lap in enumerate(laps):
        official, sdk_invalidated = extract_official_time(i)
        if official is not None:
            lap['officialTime'] = official
        if is_iracing:
            classify_iracing_lap(i, official, sdk_invalidated)
        else:
            lap['partial'] = not is_complete_non_iracing(i)
            lap['lapRollback'] = False
            lap['invalid'] = False
            lap['timingSource'] = 'official' if official is not None else 'estimated'
            lap['recordEligible'] = bool((not lap['partial']) and (not lap.get('outlap')))
            lap['invalidReason'] = 'incomplete' if lap['partial'] else None
    for i, lap in enumerate(laps):
        lap['id'] = i
        if is_iracing:
            lap['iracingLap'] = lap['number']
            lap['number'] = i
    return laps
