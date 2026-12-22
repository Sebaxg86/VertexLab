"""Data-driven per-segment video/telemetry synchronization diagnostics and safe calibration.

No track, rig, HUD, or universal offset constants are embedded here.
Adjustments modify only videoStart values of syncSegments and validate
monotonicity, non-overlap, and optional MP4 duration bounds.
"""
import copy
import math
import statistics
from collections import defaultdict


def _finite(val):
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def diagnose_sync_segments(meta, mp4_duration=None):
    """Inspect syncSegments for negative overlaps, large pause gaps, monotonicity, and MP4 bounds."""
    segments = (meta or {}).get('syncSegments') or []
    issues = []
    details = []
    prev_t_end = None
    prev_v_end = None
    for idx, seg in enumerate(segments):
        if not isinstance(seg, dict):
            issues.append(dict(code='invalid_segment', segment=idx + 1))
            continue
        t_start = seg.get('tStart')
        t_end = seg.get('tEnd')
        v_start = seg.get('videoStart')
        if not (_finite(t_start) and _finite(t_end) and _finite(v_start)):
            issues.append(dict(code='missing_numeric_fields', segment=idx + 1))
            continue
        t_start, t_end, v_start = float(t_start), float(t_end), float(v_start)
        if t_end < t_start:
            issues.append(dict(code='inverted_telemetry_range', segment=idx + 1, tStart=t_start, tEnd=t_end))
        if v_start < -1e-6:
            issues.append(dict(code='negative_video_start', segment=idx + 1, videoStart=v_start))
        v_end = v_start + max(0.0, t_end - t_start)
        gap_from_prev = None
        if prev_t_end is not None and t_start < prev_t_end - 1e-6:
            issues.append(dict(code='telemetry_overlap', segment=idx + 1, tStart=t_start, prevTEnd=prev_t_end))
        if prev_v_end is not None:
            gap_from_prev = v_start - prev_v_end
            if gap_from_prev < -1e-6:
                issues.append(dict(
                    code='video_overlap',
                    segment=idx + 1,
                    videoStart=v_start,
                    prevVideoEnd=prev_v_end,
                    overlapSeconds=round(gap_from_prev, 6),
                ))
        if mp4_duration is not None and _finite(mp4_duration) and v_end > float(mp4_duration) + 0.1:
            issues.append(dict(
                code='exceeds_mp4_duration',
                segment=idx + 1,
                videoEnd=round(v_end, 6),
                mp4Duration=float(mp4_duration),
            ))
        details.append(dict(
            segment=idx + 1,
            tStart=t_start,
            tEnd=t_end,
            videoStart=v_start,
            videoEnd=round(v_end, 6),
            gapFromPrev=round(gap_from_prev, 6) if gap_from_prev is not None else None,
        ))
        prev_t_end = t_end
        prev_v_end = v_end
    return dict(
        segmentCount=len(segments),
        healthy=not issues,
        issues=issues,
        segments=details,
    )


def estimate_segment_deltas(events, sync_segments, min_events=3, frame_tolerance_ms=33.4):
    """Estimate per-segment videoStart adjustments from matched (segment, channel, delta_ms) events.

    Each event dict may provide:
      - segment (1-based index) OR t_telemetry_s (resolved against sync_segments)
      - channel ('gear', 'brake', 'throttle', etc.)
      - delta_ms (= 1000 * (mp4_s - old_mapping_s)) OR (mp4_s and old_mapping_s)
    """
    by_seg = defaultdict(list)
    by_seg_ch = defaultdict(list)
    for ev in events or []:
        if not isinstance(ev, dict):
            continue
        delta_ms = ev.get('delta_ms')
        if not _finite(delta_ms):
            mp4_s = ev.get('mp4_s')
            old_s = ev.get('old_mapping_s')
            if _finite(mp4_s) and _finite(old_s):
                delta_ms = 1000.0 * (float(mp4_s) - float(old_s))
            else:
                continue
        delta_ms = float(delta_ms)
        seg_num = ev.get('segment')
        if not isinstance(seg_num, int) or seg_num < 1:
            t_val = ev.get('t_telemetry_s')
            if not _finite(t_val):
                continue
            t_f = float(t_val)
            seg_num = None
            for i in range(len(sync_segments or []) - 1, -1, -1):
                s = sync_segments[i]
                if _finite(s.get('tStart')) and _finite(s.get('tEnd')) and s['tStart'] - 1e-6 <= t_f <= s['tEnd'] + 1e-6:
                    seg_num = i + 1
                    break
        if seg_num is None or seg_num > len(sync_segments or []):
            continue
        ch = str(ev.get('channel') or 'unknown')
        by_seg[seg_num].append(delta_ms)
        by_seg_ch[(seg_num, ch)].append(delta_ms)

    results = {}
    for idx in range(1, len(sync_segments or []) + 1):
        vals = by_seg.get(idx, [])
        channels = {}
        for (s_n, ch), ch_vals in sorted(by_seg_ch.items()):
            if s_n != idx:
                continue
            channels[ch] = dict(
                count=len(ch_vals),
                medianMs=round(statistics.median(ch_vals), 2),
                absMedianMs=round(statistics.median(abs(v) for v in ch_vals), 2),
            )
        if len(vals) < min_events:
            results[idx] = dict(
                count=len(vals),
                recommendedDeltaSeconds=0.0,
                applied=False,
                reason='insufficient_events',
                channels=channels,
            )
            continue
        med_ms = statistics.median(vals)
        abs_med_ms = statistics.median(abs(v) for v in vals)
        should_adjust = abs(med_ms) >= frame_tolerance_ms
        results[idx] = dict(
            count=len(vals),
            medianMs=round(med_ms, 2),
            absMedianMs=round(abs_med_ms, 2),
            recommendedDeltaSeconds=round(med_ms / 1000.0, 3) if should_adjust else 0.0,
            applied=should_adjust,
            reason='median_exceeds_frame' if should_adjust else 'within_frame_tolerance',
            channels=channels,
        )
    return results


def apply_segment_video_calibration(meta, segment_deltas, mp4_duration=None):
    """Return a deep-copied metadata dict with adjusted videoStart values only.

    `segment_deltas` maps 1-based segment index (int) to delta in seconds (float).
    Raises ValueError if the resulting timeline would introduce negative videoStart,
    an overlap between segments, or exceed `mp4_duration` (when provided).
    """
    updated = copy.deepcopy(meta)
    segments = updated.get('syncSegments')
    if not isinstance(segments, list) or not segments:
        raise ValueError('La sesión no tiene syncSegments válidos')

    previous_starts = [float(seg['videoStart']) for seg in segments]
    applied_deltas = {}
    for seg_idx, delta_s in (segment_deltas or {}).items():
        idx = int(seg_idx) - 1
        if idx < 0 or idx >= len(segments):
            raise ValueError(f'Índice de tramo fuera de rango: {seg_idx}')
        if not _finite(delta_s):
            raise ValueError(f'Delta inválido para tramo {seg_idx}: {delta_s}')
        delta_f = float(delta_s)
        if abs(delta_f) < 1e-9:
            continue
        new_start = round(float(segments[idx]['videoStart']) + delta_f, 3)
        if new_start < 0.0:
            raise ValueError(f'videoStart negativo en tramo {seg_idx}: {new_start}')
        segments[idx]['videoStart'] = new_start
        applied_deltas[str(seg_idx)] = round(delta_f, 3)

    diag = diagnose_sync_segments(updated, mp4_duration=mp4_duration)
    if not diag['healthy']:
        raise ValueError(f'Calibración rechazada por diagnóstico: {diag["issues"]}')

    if applied_deltas:
        updated['syncCalibration'] = dict(
            method='event-median-segment-calibration-v1',
            previousVideoStarts=previous_starts,
            appliedDeltasSeconds=applied_deltas,
        )
    return updated
