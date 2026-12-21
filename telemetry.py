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
            or (is_iracing and is_gap)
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
            return bool(item['rows']) and all(
                r.get('trackSurface') in (1, 2) or r.get('onPitRoad') for r in item['rows']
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
                dt = n_start['t'] - c_end['t']
                step = math.hypot(n_start['x'] - c_end['x'], n_start['z'] - c_end['z'])
                if (
                    not n_start.get('breakBefore')
                    and 0 <= dt <= 1.0
                    and step <= 100
                    and isinstance(c_pct, (int, float)) and not isinstance(c_pct, bool) and c_pct >= 0.90
                    and isinstance(n_pct, (int, float)) and not isinstance(n_pct, bool) and n_pct <= 0.05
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

    def extract_official_time(index):
        lrows = laps[index]['rows']
        for r in reversed(lrows):
            val = r.get('officialLapTime')
            if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val) and val > 0:
                return float(val)
        if is_iracing and index + 1 < len(laps):
            r_end = lrows[-1]
            nxt_rows = laps[index + 1]['rows']
            r_next = nxt_rows[0]
            step = math.hypot(r_next['x'] - r_end['x'], r_next['z'] - r_end['z'])
            if not r_next.get('breakBefore') and 0 <= r_next['t'] - r_end['t'] <= 1.0 and step <= 100:
                baseline = r_end.get('lapLastTime')
                dur = max(r_end['t'] - lrows[0]['t'], max((r.get('lapTime') or 0 for r in lrows), default=0))
                limit_t = r_next['t'] + 2.0
                for cand in nxt_rows:
                    if cand['t'] > limit_t:
                        break
                    val = cand.get('lapLastTime')
                    if (
                        isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val) and val > 0
                        and (baseline is None or abs(val - baseline) > 1e-5)
                    ):
                        if abs(val - dur) <= 5.0:
                            return float(val)
                        break
        return None

    def is_complete(index, official=None):
        lap = laps[index]
        lrows = lap['rows']
        if len(lrows) < 2 or any(r['gap'] for r in lrows) or lap.get('outlap'):
            return False
        first_pct = lrows[0].get('lapDistPct')
        last_pct = lrows[-1].get('lapDistPct')
        first_surface = lrows[0].get('trackSurface')
        if (isinstance(first_pct, (int, float)) and not isinstance(first_pct, bool) and math.isfinite(first_pct) and first_pct > 0.05) or first_surface in (1, 2):
            return False
        if isinstance(last_pct, (int, float)) and not isinstance(last_pct, bool) and math.isfinite(last_pct) and last_pct < 0.90:
            return False
        if (index > 0 or is_iracing) and index < len(laps)-1:
            if not is_iracing:
                return True
            if index == 0:
                start_clock = lrows[0].get('lapTime')
                if (not isinstance(start_clock, (int, float)) or isinstance(start_clock, bool)
                        or not 0 <= start_clock <= 1
                        or not any(isinstance(r.get('lapTime'), (int, float)) and r['lapTime'] > 0 for r in lrows)):
                    return False
            if isinstance(official, (int, float)) and not isinstance(official, bool) and math.isfinite(official) and official > 0:
                return True
            next_lap = laps[index + 1]
            r_end = lrows[-1]
            n_start = next_lap['rows'][0]
            dt = n_start['t'] - r_end['t']
            step = math.hypot(n_start['x'] - r_end['x'], n_start['z'] - r_end['z'])
            n_pct = n_start.get('lapDistPct')
            pct_reset_ok = (
                not (isinstance(n_pct, (int, float)) and not isinstance(n_pct, bool) and math.isfinite(n_pct))
                or n_pct <= 0.05
            )
            return (
                next_lap['number'] == lap['number'] + 1
                and not n_start.get('breakBefore')
                and 0 <= dt <= 1.0
                and step <= 100
                and pct_reset_ok
            )
        lt0 = lrows[0].get('lapTime')
        max_lt = max((r.get('lapTime') or 0 for r in lrows if isinstance(r.get('lapTime'), (int, float)) and math.isfinite(r.get('lapTime'))), default=0)
        if not isinstance(lt0, (int, float)) or not math.isfinite(lt0) or max_lt <= 0:
            return False
        if index == 0 and len(laps) > 1:
            return 0 <= lt0 <= 1.0 and laps[1]['number'] != lap['number']
        if index == len(laps)-1:
            if not (0 <= lt0 <= 1.0):
                return False
            line_row = lrows[0] if index > 0 else next((r for r in lrows if isinstance(r.get('lapTime'), (int, float)) and r['lapTime'] > 0), lrows[0])
            close_dist = math.hypot(lrows[-1]['x']-line_row['x'], lrows[-1]['z']-line_row['z'])
            lap_d = lrows[-1]['d']
            prev_ds = [laps[j]['rows'][-1]['d'] for j in range(len(laps)-1) if len(laps[j]['rows']) > 1 and laps[j]['rows'][-1]['d'] > 100]
            ref_d = prev_ds[-1] if prev_ds else 0
            if ref_d > 0:
                return close_dist <= 60 and lap_d >= ref_d*.85
            return lap_d >= 200 and max_lt >= 10 and close_dist <= 60
        return False
    for i, lap in enumerate(laps):
        official = extract_official_time(i)
        if official is not None:
            lap['officialTime'] = official
        if is_iracing and lap['rows'][0].get('trackSurface') in (1, 2):
            lap['outlap'] = True
        lap['partial'] = not is_complete(i, official=official)
    for i, lap in enumerate(laps):
        lap['id'] = i
        if is_iracing:
            lap['iracingLap'] = lap['number']
            lap['number'] = i
    return laps
