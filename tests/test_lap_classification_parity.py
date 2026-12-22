"""Shared Python + Node parity regression tests for iRacing rollback and lap classification (cases 1-32)."""
import json
import math
from pathlib import Path
import subprocess
import unittest

from sims.iracing_ibt import IbtFile, _attach_official_lap_times
from sims.iracing_vars import compact_iracing_row
from telemetry import analyze
from tests.iracing_fixtures import IracingBinaryBuilder


VERTEX_ROOT = Path(__file__).resolve().parents[1]
HUB_BROWSER_CORE = VERTEX_ROOT.parent / 'LCPC-Hub' / 'apps' / 'web' / 'public' / 'vertexlab' / 'browser-core.js'


def _run_js_analyze(rows, module_path):
    script = (
        "const fs = require('fs'), vm = require('vm');"
        f"const code = fs.readFileSync({json.dumps(str(module_path))}, 'utf8');"
        "const sandbox = { module: { exports: {} }, exports: {} };"
        "sandbox.globalThis = sandbox;"
        "vm.runInNewContext(code, sandbox);"
        "const { analyze } = sandbox.VertexBrowserCore;"
        "let raw = '';"
        "process.stdin.on('data', c => raw += c);"
        "process.stdin.on('end', () => {"
        "  const out = analyze(JSON.parse(raw)).map(l => ({"
        "    id: l.id, number: l.number, iracingLap: l.iracingLap ?? null,"
        "    outlap: !!l.outlap, partial: !!l.partial, invalid: !!l.invalid,"
        "    lapRollback: !!l.lapRollback, recordEligible: !!l.recordEligible,"
        "    invalidReason: l.invalidReason ?? null, timingSource: l.timingSource ?? null,"
        "    officialTime: l.officialTime ?? null,"
        "  }));"
        "  process.stdout.write(JSON.stringify(out));"
        "});"
    )
    proc = subprocess.run(
        ['node', '-e', script],
        input=json.dumps(rows),
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(proc.stdout)


def _norm_py(laps):
    return [
        {
            'id': l['id'],
            'number': l['number'],
            'iracingLap': l.get('iracingLap'),
            'outlap': bool(l.get('outlap')),
            'partial': bool(l['partial']),
            'invalid': bool(l.get('invalid')),
            'lapRollback': bool(l.get('lapRollback')),
            'recordEligible': bool(l.get('recordEligible')),
            'invalidReason': l.get('invalidReason'),
            'timingSource': l.get('timingSource'),
            'officialTime': l.get('officialTime'),
        }
        for l in laps
    ]


def _make_lap(
    ir_lap,
    t_start,
    duration,
    track_len=5741.1,
    pct_start=0.001,
    pct_end=0.999,
    dt=0.5,
    speed=160.0,
    lt_offset=0.0,
    raw_lt_offset=None,
    surf_start=3,
    surf_end=3,
    on_pit_start=False,
    on_pit_end=False,
    break_first=False,
    official=None,
    last_time=None,
    last_time_raw=None,
    lap_completed=None,
    session_num=0,
    session_id=1,
    sub_session_id=1,
    include_pct=True,
    include_track_len=True,
    off_track_mid=False,
    x_base=0.0,
    closed_circle=False,
):
    steps = max(2, int(round(duration / dt)) + 1)
    rows = []
    for k in range(steps):
        frac = k / (steps - 1)
        t = round(t_start + frac * duration, 4)
        pct = round(pct_start + frac * (pct_end - pct_start), 5)
        if closed_circle:
            ang = 2 * math.pi * frac
            r = max(40.0, track_len / (2 * math.pi))
            x = round(x_base + r * (1.0 - math.cos(ang)), 3)
            z = round(r * math.sin(ang), 3)
        else:
            x = round(x_base + (frac * 30.0 if steps > 2 else k * 5.0), 3)
            z = 0.0
        row = {
            'sim': 'iracing',
            't': t,
            'timestamp': int(round(t * 1000)),
            'raceTime': round(100.0 + t, 4),
            'lap': ir_lap,
            'lapTime': round(lt_offset + frac * duration, 4),
            'speed': speed,
            'x': x,
            'z': z,
            'trackSurface': (surf_start if k == 0 else (surf_end if k == steps - 1 else (0 if (off_track_mid and k == steps // 2) else 3))),
            'onPitRoad': (on_pit_start if k == 0 else (on_pit_end if k == steps - 1 else False)),
            'breakBefore': break_first if k == 0 else False,
            'sessionNum': session_num,
            'iracingSessionId': session_id,
            'iracingSubSessionId': sub_session_id,
        }
        if include_pct:
            row['lapDistPct'] = pct
            row['lapDist'] = round(pct * track_len, 2)
        if include_track_len:
            row['trackLengthM'] = track_len
        if raw_lt_offset is not None:
            row['lapCurrentTimeRaw'] = round(raw_lt_offset + frac * duration, 4)
        if official is not None and k == steps - 1:
            row['officialLapTime'] = official
        if last_time is not None:
            row['lapLastTime'] = last_time
        if last_time_raw is not None:
            row['lapLastTimeRaw'] = last_time_raw
        if lap_completed is not None:
            row['lapCompleted'] = lap_completed
        if off_track_mid and k == steps // 2:
            row['offTrack'] = True
        rows.append(row)
    return rows


class LapClassificationParityTests(unittest.TestCase):
    def assertParity(self, rows):
        py_out = _norm_py(analyze(rows))
        vl_js = _run_js_analyze(rows, VERTEX_ROOT / 'public' / 'browser-core.js')
        self.assertEqual(py_out, vl_js, 'Mismatch between Python telemetry.py and VertexLab browser-core.js')
        if HUB_BROWSER_CORE.is_file():
            hub_js = _run_js_analyze(rows, HUB_BROWSER_CORE)
            self.assertEqual(py_out, hub_js, 'Mismatch between VertexLab and LCPC-Hub browser-core.js')
        return py_out

    def test_01_omar_exact_double_rollback_paul_ricard(self):
        rows = (
            _make_lap(6, 0.0, 162.344, pct_start=0.0443, pct_end=0.9999, lt_offset=173.15, surf_start=1, break_first=True)
            + _make_lap(7, 162.844, 4.984, pct_start=0.0, pct_end=0.0454, lt_offset=0.0)
            + _make_lap(6, 168.328, 132.390, pct_start=0.0456, pct_end=0.9999, lt_offset=1349.978, raw_lt_offset=1349.978)
            + _make_lap(7, 301.218, 4.984, pct_start=0.0001, pct_end=0.0468, lt_offset=0.0)
            + _make_lap(6, 306.702, 122.890, pct_start=0.0470, pct_end=1.0, lt_offset=1487.395, raw_lt_offset=1487.395)
            + _make_lap(7, 430.092, 128.047, pct_start=0.0001, pct_end=0.9999, official=128.067596)
            + _make_lap(8, 558.639, 129.125, pct_start=0.0001, pct_end=0.9999, official=129.134293)
            + _make_lap(9, 688.264, 20.0, pct_start=0.0001, pct_end=0.15)
        )
        out = self.assertParity(rows)
        self.assertEqual([l['iracingLap'] for l in out], [6, 7, 6, 7, 6, 7, 8, 9])
        # Outlap (0) partial
        self.assertTrue(out[0]['outlap'])
        self.assertTrue(out[0]['partial'])
        # Rollback fragments 1,2,3,4 ALL invalid, partial, ineligible, lap_rollback
        for idx in (1, 2, 3, 4):
            self.assertTrue(out[idx]['lapRollback'])
            self.assertTrue(out[idx]['invalid'])
            self.assertTrue(out[idx]['partial'])
            self.assertFalse(out[idx]['recordEligible'])
            self.assertEqual(out[idx]['invalidReason'], 'lap_rollback')
            self.assertIsNone(out[idx]['officialTime'])
        # Valid laps 5 (128.068s) and 6 (129.134s)
        for idx, exp_ms in ((5, 128068), (6, 129134)):
            self.assertFalse(out[idx]['partial'])
            self.assertFalse(out[idx]['invalid'])
            self.assertTrue(out[idx]['recordEligible'])
            self.assertEqual(out[idx]['timingSource'], 'official')
            self.assertEqual(round(out[idx]['officialTime'] * 1000), exp_ms)
        self.assertTrue(out[7]['partial'])

    def test_02_to_06_rollback_durations_and_consecutive(self):
        for dur in (1.0, 3.0, 5.0, 8.0):
            with self.subTest(rollback_s=dur):
                rows = (
                    _make_lap(1, 0.0, dur, pct_start=0.0, pct_end=0.04)
                    + _make_lap(0, dur + 0.5, 125.0, pct_start=0.041, pct_end=0.999, raw_lt_offset=300.0)
                    + _make_lap(1, dur + 126.0, 128.0, pct_start=0.001, pct_end=0.999, official=128.0)
                    + _make_lap(2, dur + 254.5, 5.0, pct_start=0.001, pct_end=0.04)
                )
                out = self.assertParity(rows)
                self.assertTrue(out[0]['lapRollback'] and out[1]['lapRollback'])
                self.assertFalse(out[0]['recordEligible'] or out[1]['recordEligible'])
                self.assertTrue(out[2]['recordEligible'])

        # Consecutive rollbacks 12 -> 13 -> 12 -> 13 -> 12
        rows = (
            _make_lap(13, 0.0, 2.0, pct_start=0.0, pct_end=0.02)
            + _make_lap(12, 2.5, 3.0, pct_start=0.021, pct_end=0.04)
            + _make_lap(13, 6.0, 2.0, pct_start=0.041, pct_end=0.06)
            + _make_lap(12, 8.5, 118.0, pct_start=0.061, pct_end=0.999, official=118.0)
            + _make_lap(13, 127.0, 128.0, pct_start=0.001, pct_end=0.999, official=128.0)
            + _make_lap(14, 255.5, 5.0, pct_start=0.001, pct_end=0.04)
        )
        out = self.assertParity(rows)
        for idx in (0, 1, 2, 3):
            self.assertTrue(out[idx]['invalid'])
            self.assertFalse(out[idx]['recordEligible'])
        self.assertTrue(out[4]['recordEligible'])

    def test_07_and_08_offtrack_sdk_invalidated_vs_isolated_1x_valid(self):
        # Case 7: SDK explicitly invalidates lap (lapLastTimeRaw=-1 with lapCompleted increment)
        rows_inv = (
            _make_lap(1, 0.0, 128.0, off_track_mid=True, lap_completed=0)
            + _make_lap(2, 128.5, 3.0, pct_start=0.001, pct_end=0.02, last_time_raw=-1.0, lap_completed=1)
        )
        out_inv = self.assertParity(rows_inv)
        self.assertTrue(out_inv[0]['invalid'])
        self.assertEqual(out_inv[0]['invalidReason'], 'sdk_invalidated')
        self.assertFalse(out_inv[0]['recordEligible'])

        # Case 8: Isolated 1x off-track WITH valid official time remains record-eligible
        rows_ok = (
            _make_lap(1, 0.0, 128.0, off_track_mid=True, official=128.1)
            + _make_lap(2, 128.5, 3.0, pct_start=0.001, pct_end=0.02)
        )
        out_ok = self.assertParity(rows_ok)
        self.assertFalse(out_ok[0]['invalid'])
        self.assertTrue(out_ok[0]['recordEligible'])

    def test_09_to_11_pit_exit_before_after_sf_and_pit_entry(self):
        rows = (
            _make_lap(0, 0.0, 4.0, pct_start=0.985, pct_end=0.999, surf_start=1, surf_end=1, on_pit_start=True, on_pit_end=True)
            + _make_lap(1, 4.5, 135.0, pct_start=0.002, pct_end=0.999, surf_start=2, surf_end=3, on_pit_start=True)
            + _make_lap(2, 140.0, 128.0, pct_start=0.001, pct_end=0.999, official=128.0)
            + _make_lap(3, 268.5, 132.0, pct_start=0.001, pct_end=0.999, on_pit_end=True, surf_end=2)
            + _make_lap(4, 401.0, 10.0, pct_start=0.001, pct_end=0.05, surf_start=2, on_pit_start=True)
        )
        out = self.assertParity(rows)
        self.assertTrue(out[0]['outlap'] and not out[0]['recordEligible'])
        self.assertTrue(out[1]['outlap'] and not out[1]['recordEligible'])
        self.assertTrue(out[2]['recordEligible'])
        self.assertTrue(out[3]['partial'] and not out[3]['recordEligible'])
        self.assertEqual(out[3]['invalidReason'], 'pit_road')

    def test_12_to_16_esc_tow_reset_session_change_and_phases(self):
        # ESC at 92% -> incomplete coverage on Paul Ricard (8% = 459m missing!)
        rows_esc = (
            _make_lap(1, 0.0, 128.0, official=128.0)
            + _make_lap(2, 128.5, 118.0, pct_start=0.001, pct_end=0.92)
            + _make_lap(2, 250.0, 10.0, pct_start=0.044, pct_end=0.10, break_first=True, surf_start=1, x_base=500.0)
        )
        out_esc = self.assertParity(rows_esc)
        self.assertTrue(out_esc[0]['recordEligible'])
        self.assertTrue(out_esc[1]['partial'] and not out_esc[1]['recordEligible'])

        # SessionID / SubSessionID change & Practice -> Qualy -> Race splits cleanly without rollback
        rows_ctx = (
            _make_lap(5, 0.0, 128.0, session_num=0, session_id=10, sub_session_id=100, official=128.0)
            + _make_lap(1, 128.5, 126.0, session_num=1, session_id=11, sub_session_id=100, official=126.0)
            + _make_lap(1, 255.0, 129.0, session_num=2, session_id=12, sub_session_id=101, official=129.0)
            + _make_lap(2, 384.5, 5.0, pct_start=0.001, pct_end=0.04, session_num=2, session_id=12, sub_session_id=101)
        )
        out_ctx = self.assertParity(rows_ctx)
        self.assertEqual(len(out_ctx), 4)
        self.assertFalse(any(l['lapRollback'] for l in out_ctx))

    def test_17_to_19_standing_rolling_start_and_last_lap_unconfirmed(self):
        # Standing start lap 1 (grid at pct=0.985, speed=0) -> eligible with official time
        rows_stand = (
            _make_lap(1, 0.0, 132.0, pct_start=0.002, pct_end=0.999, speed=0.0, official=132.1)
            + _make_lap(2, 132.5, 5.0, pct_start=0.001, pct_end=0.04)
        )
        out_stand = self.assertParity(rows_stand)
        self.assertTrue(out_stand[0]['recordEligible'])
        self.assertTrue(out_stand[1]['partial'] and not out_stand[1]['recordEligible'])

        # Rolling start lap 1 with official time
        rows_roll = (
            _make_lap(1, 0.0, 128.0, pct_start=0.001, pct_end=0.999, speed=180.0, official=128.05)
            + _make_lap(2, 128.5, 5.0, pct_start=0.001, pct_end=0.04, speed=180.0)
        )
        out_roll = self.assertParity(rows_roll)
        self.assertTrue(out_roll[0]['recordEligible'])

        # Last lap without confirmed crossing (did not return to S/F) -> partial
        rows_last = (
            _make_lap(1, 0.0, 128.0, closed_circle=True, official=128.0)
            + _make_lap(2, 128.5, 110.0, pct_start=0.001, pct_end=0.88, closed_circle=False)
        )
        out_last = self.assertParity(rows_last)
        self.assertTrue(out_last[0]['recordEligible'])
        self.assertTrue(out_last[1]['partial'] and not out_last[1]['recordEligible'])

    def test_20_to_24_identical_official_bogus_official_neg_raw_and_missing_pct(self):
        # Case 20: Two consecutive identical official lap times (128.123s)
        rows_same = (
            _make_lap(1, 0.0, 128.0, dt=0.2, last_time=128.123, last_time_raw=128.123, lap_completed=0)
            + _make_lap(2, 128.123, 128.0, dt=0.2, last_time=128.123, last_time_raw=128.123, lap_completed=1)
            + _make_lap(3, 256.246, 3.0, dt=0.2, pct_start=0.001, pct_end=0.02, last_time=128.123, last_time_raw=128.123, lap_completed=2)
        )
        out_same = self.assertParity(rows_same)
        self.assertAlmostEqual(out_same[0]['officialTime'], 128.123, places=3)
        self.assertAlmostEqual(out_same[1]['officialTime'], 128.123, places=3)
        self.assertTrue(out_same[0]['recordEligible'] and out_same[1]['recordEligible'])

        # Case 21: Bogus officialLapTime 12.500s and 120.001s on 125.0s lap rejected!
        for bogus in (12.500, 120.001):
            with self.subTest(bogus_official=bogus):
                rows_bogus = (
                    _make_lap(1, 0.0, 125.0, official=bogus)
                    + _make_lap(2, 125.5, 5.0, pct_start=0.001, pct_end=0.04)
                )
                out_bogus = self.assertParity(rows_bogus)
                self.assertIsNone(out_bogus[0]['officialTime'])
                self.assertEqual(out_bogus[0]['timingSource'], 'estimated')
                self.assertFalse(out_bogus[0]['recordEligible'])

        # Case 23: Accumulated LapCurrentLapTime > 1300s invalidates lap even if normalized lapTime was cleaned to 0
        rows_acc = (
            _make_lap(1, 0.0, 128.0, lt_offset=0.0, raw_lt_offset=1350.0, official=128.0)
            + _make_lap(2, 128.5, 5.0, pct_start=0.001, pct_end=0.04)
        )
        out_acc = self.assertParity(rows_acc)
        self.assertTrue(out_acc[0]['invalid'])
        self.assertEqual(out_acc[0]['invalidReason'], 'clock_mismatch')
        self.assertFalse(out_acc[0]['recordEligible'])

        # Case 24: Missing lapDistPct still classifies clean lap with official time
        rows_nopct = (
            _make_lap(1, 0.0, 128.0, include_pct=False, include_track_len=False, official=128.0)
            + _make_lap(2, 128.5, 5.0, include_pct=False, include_track_len=False)
        )
        out_nopct = self.assertParity(rows_nopct)
        self.assertTrue(out_nopct[0]['recordEligible'])

    def test_25_to_29_track_lengths_short_to_nordschleife(self):
        for name, length, dur in (
            ('Short 1.1km', 1100.0, 42.0),
            ('Spa', 7004.0, 132.0),
            ('Monza', 5793.0, 106.0),
            ('Paul Ricard', 5741.1, 127.7),
            ('Nordschleife', 20832.0, 495.0),
        ):
            with self.subTest(track=name):
                rows = (
                    _make_lap(1, 0.0, dur, track_len=length, dt=0.5, pct_start=0.001, pct_end=0.999, official=dur)
                    + _make_lap(2, dur + 0.5, 5.0, track_len=length, dt=0.5, pct_start=0.001, pct_end=0.04)
                )
                out = self.assertParity(rows)
                self.assertTrue(out[0]['recordEligible'], f'{name} valid lap should be eligible')

        # Nordschleife 4% start gap (~833m missing!) MUST be rejected even though 4% < old 5% threshold!
        rows_nord_gap = (
            _make_lap(1, 0.0, 495.0, track_len=20832.0, dt=0.5, pct_start=0.04, pct_end=0.999, official=495.0)
            + _make_lap(2, 495.5, 5.0, track_len=20832.0, dt=0.5, pct_start=0.001, pct_end=0.04)
        )
        out_nord = self.assertParity(rows_nord_gap)
        self.assertTrue(out_nord[0]['partial'])
        self.assertFalse(out_nord[0]['recordEligible'])

    def test_30_shm_vs_ibt_raw_sdk_fields_and_compaction(self):
        builder = IracingBinaryBuilder()
        samples = [
            dict(SessionTime=10.0 + k * 0.5, Lap=1, LapCompleted=0, LapCurrentLapTime=k * 0.5,
                 LapLastLapTime=-1.0, LapDistPct=k / 24.0, Speed=40.0, IsOnTrack=True,
                 PlayerTrackSurface=3, SessionNum=0, SessionFlags=0x0004)
            for k in range(25)
        ] + [
            dict(SessionTime=22.5, Lap=2, LapCompleted=1, LapCurrentLapTime=0.1,
                 LapLastLapTime=12.48, LapDistPct=0.002, Speed=40.0, IsOnTrack=True,
                 PlayerTrackSurface=3, SessionNum=0, SessionFlags=0x0004),
            dict(SessionTime=23.0, Lap=2, LapCompleted=1, LapCurrentLapTime=0.6,
                 LapLastLapTime=12.48, LapDistPct=0.01, Speed=40.0, IsOnTrack=True,
                 PlayerTrackSurface=3, SessionNum=0, SessionFlags=0x0004),
        ]
        ibt = IbtFile(builder.build_ibt(samples))
        rows = [compact_iracing_row(r) for r in ibt.iter_canonical_rows()]
        self.assertEqual(rows[0]['lapLastTimeRaw'], -1.0)
        self.assertNotIn('lapLastTime', rows[0])
        self.assertEqual(rows[0]['lapCompleted'], 0)
        self.assertEqual(rows[0]['lapCurrentTimeRaw'], 0.0)
        self.assertEqual(rows[0]['sessionFlags'], 4)
        _attach_official_lap_times(rows)
        out = self.assertParity(rows)
        self.assertAlmostEqual(out[0]['officialTime'], 12.48, places=3)
        self.assertTrue(out[0]['recordEligible'])

    def test_31_and_32_forza_and_generic_sims_unchanged(self):
        for sim in ('forza', 'ac'):
            with self.subTest(sim=sim):
                def mk(lap, base_t, finish=True):
                    pts = [[0, 0], [80, 0], [80, 80], [0, 80], [2, 1]] if finish else [[0, 0], [80, 0]]
                    return [
                        dict(sim=sim, t=base_t + k * 0.5, timestamp=(base_t + k * 0.5) * 1000,
                             lap=lap, x=x, z=z, speed=100, lapTime=k * 10)
                        for k, (x, z) in enumerate(pts)
                    ]
                full = self.assertParity(mk(0, 0) + mk(1, 3) + mk(2, 6))
                self.assertEqual([l['partial'] for l in full], [False, False, False])
                self.assertEqual([l['recordEligible'] for l in full], [True, True, True])
                aborted = self.assertParity(mk(0, 0) + mk(1, 3, False))
                self.assertEqual([l['partial'] for l in aborted], [False, True])

    def test_33_delayed_official_publication_all_latencies_and_ibt_parity(self):
        for delay_ms in (250, 500, 750, 1000, 1500):
            with self.subTest(delay_ms=delay_ms):
                delay_s = delay_ms / 1000.0
                lap1 = _make_lap(1, 0.0, 127.884, dt=0.25, last_time=135.169, last_time_raw=135.169, lap_completed=0)
                lap2 = _make_lap(2, 127.884, 127.797, dt=0.25, last_time=127.884, last_time_raw=127.884, lap_completed=1)
                lap3 = _make_lap(3, 255.681, 3.5, dt=0.05, pct_start=0.001, pct_end=0.025, lap_completed=2)
                for r in lap3:
                    dt_after = r['t'] - 255.681
                    if dt_after < delay_s:
                        r['lapLastTime'] = 127.884
                        r['lapLastTimeRaw'] = 127.884
                    else:
                        r['lapLastTime'] = 127.813202
                        r['lapLastTimeRaw'] = 127.813202
                rows = lap1 + lap2 + lap3
                out = self.assertParity(rows)
                self.assertAlmostEqual(out[1]['officialTime'], 127.813202, places=5)
                self.assertTrue(out[1]['recordEligible'])
                # IBT _attach_official_lap_times must also pick the delayed updated time, never stale baseline.
                ibt_rows = [dict(r) for r in rows]
                _attach_official_lap_times(ibt_rows)
                lap2_end = max((r for r in ibt_rows if r['lap'] == 2), key=lambda r: r['t'])
                self.assertAlmostEqual(lap2_end.get('officialLapTime'), 127.813202, places=5)

    def test_34_omar_and_spa_exact_delayed_publication_replay(self):
        # Omar 0523b016 L3=127.884499 -> L4 real=127.813202 arriving at +0.750s
        omar_l3 = _make_lap(3, 418.953, 127.860, dt=0.25, last_time=135.169495, lap_completed=2)
        omar_l4 = _make_lap(4, 546.828, 127.797, dt=0.25, last_time=127.884499, lap_completed=3)
        omar_l5 = _make_lap(5, 674.657, 3.0, dt=0.05, pct_start=0.0001, pct_end=0.02, lap_completed=4)
        for r in omar_l5:
            val = 127.884499 if (r['t'] - 674.657) < 0.75 else 127.813202
            r['lapLastTime'] = val
        omar_out = self.assertParity(omar_l3 + omar_l4 + omar_l5)
        self.assertAlmostEqual(omar_out[1]['officialTime'], 127.813202, places=5)

        # Spa a595b1dd L1=132.7379 -> L2 real=132.628601 arriving at +0.750s (no lapCompleted/raw fields)
        spa_l1 = _make_lap(1, 136.094, 132.719, dt=0.25, track_len=7004.0)
        spa_l2 = _make_lap(2, 268.828, 132.625, dt=0.25, track_len=7004.0, last_time=132.7379)
        spa_l3 = _make_lap(3, 401.469, 3.0, dt=0.05, track_len=7004.0, pct_start=0.0001, pct_end=0.02)
        for r in spa_l3:
            r['lapLastTime'] = 132.7379 if (r['t'] - 401.469) < 0.75 else 132.628601
        spa_out = self.assertParity(spa_l1 + spa_l2 + spa_l3)
        self.assertAlmostEqual(spa_out[1]['officialTime'], 132.628601, places=5)

    def test_35_stale_baseline_short_window_and_legacy_clear_rejected(self):
        # Short next lap (0.8s) still showing previous lapLastTime -> must NOT accept stale baseline.
        rows_short = (
            _make_lap(1, 0.0, 128.0, dt=0.2, last_time=128.05, lap_completed=0)
            + _make_lap(2, 128.2, 0.8, dt=0.2, pct_start=0.001, pct_end=0.01, last_time=128.05, lap_completed=1)
        )
        out_short = self.assertParity(rows_short)
        self.assertIsNone(out_short[0]['officialTime'])
        self.assertEqual(out_short[0]['timingSource'], 'estimated')
        self.assertFalse(out_short[0]['recordEligible'])

        # Legacy recording without raw fields where lapLastTime clears from positive -> absent at +0.562s (8cd5a0b1 L10).
        l10 = _make_lap(10, 0.0, 133.344, dt=0.25, last_time=133.1008)
        l11 = _make_lap(11, 133.36, 3.0, dt=0.05, pct_start=0.0001, pct_end=0.02)
        for r in l11:
            if (r['t'] - 133.36) < 0.562:
                r['lapLastTime'] = 133.1008
        out_clr = self.assertParity(l10 + l11)
        self.assertIsNone(out_clr[0]['officialTime'])
        self.assertFalse(out_clr[0]['recordEligible'])
        self.assertEqual(out_clr[0]['invalidReason'], 'no_official_time')

    def test_36_late_sdk_invalidation_overrides_embedded_official_time(self):
        l1 = _make_lap(1, 0.0, 128.0, dt=0.2, official=128.02, last_time=129.5, last_time_raw=129.5, lap_completed=0)
        l2 = _make_lap(2, 128.2, 3.0, dt=0.1, pct_start=0.001, pct_end=0.02, lap_completed=1)
        for r in l2:
            if (r['t'] - 128.2) < 0.8:
                r['lapLastTime'] = 128.02
                r['lapLastTimeRaw'] = 128.02
            else:
                r['lapLastTimeRaw'] = -1.0
        out = self.assertParity(l1 + l2)
        self.assertIsNone(out[0]['officialTime'])
        self.assertTrue(out[0]['invalid'])
        self.assertEqual(out[0]['invalidReason'], 'sdk_invalidated')
        self.assertFalse(out[0]['recordEligible'])

    def test_37_outlap_with_accumulated_pit_clock_is_not_invalid(self):
        rows = (
            _make_lap(6, 0.0, 28.672, pct_start=0.0443, pct_end=0.9945, lt_offset=724.8167, raw_lt_offset=724.8167, surf_start=1, on_pit_start=True)
            + _make_lap(7, 29.0, 128.0, pct_start=0.001, pct_end=0.999, official=128.0)
            + _make_lap(8, 157.5, 3.0, pct_start=0.001, pct_end=0.02)
        )
        out = self.assertParity(rows)
        self.assertTrue(out[0]['outlap'])
        self.assertTrue(out[0]['partial'])
        self.assertFalse(out[0]['invalid'])
        self.assertEqual(out[0]['invalidReason'], 'outlap')
        self.assertFalse(out[0]['recordEligible'])
        self.assertTrue(out[1]['recordEligible'])

    def test_38_stale_identical_time_without_lap_completed_increment_rejected(self):
        # Exact P0.1 reproducer: 5741.1m, 60Hz, 125.050s, LapLastLapTime=125.000, LapCompleted=4 -> 4, window=3.6s
        l1 = _make_lap(5, 0.0, 125.050, track_len=5741.1, dt=1.0 / 60.0,
                       last_time=125.000, last_time_raw=125.000, lap_completed=4)
        l2 = _make_lap(6, 125.050 + 1.0 / 60.0, 3.6, track_len=5741.1, dt=1.0 / 60.0,
                       pct_start=0.001, pct_end=0.03,
                       last_time=125.000, last_time_raw=125.000, lap_completed=4)
        rows = l1 + l2
        out = self.assertParity(rows)
        self.assertIsNone(out[0]['officialTime'])
        self.assertEqual(out[0]['timingSource'], 'estimated')
        self.assertFalse(out[0]['recordEligible'])
        self.assertFalse(out[0]['invalid'])
        self.assertEqual(out[0]['invalidReason'], 'no_official_time')
        # Verify IBT _attach_official_lap_times also rejects stale baseline when LapCompleted does not increment.
        ibt_rows = [dict(r) for r in rows]
        _attach_official_lap_times(ibt_rows)
        l1_end = max((r for r in ibt_rows if r['lap'] == 5), key=lambda r: r['t'])
        self.assertIsNone(l1_end.get('officialLapTime'))

    def test_39_unchanged_baseline_for_2_3_5_10s_rejected_with_or_without_lap_completed(self):
        for window_s in (2.0, 3.0, 5.0, 10.0):
            for has_lc in (True, False):
                with self.subTest(window_s=window_s, has_lc=has_lc):
                    lc = 4 if has_lc else None
                    l1 = _make_lap(5, 0.0, 125.02, dt=0.25, last_time=125.00,
                                   last_time_raw=(125.00 if has_lc else None), lap_completed=lc)
                    l2 = _make_lap(6, 125.27, window_s, dt=0.25, pct_start=0.001, pct_end=0.05,
                                   last_time=125.00, last_time_raw=(125.00 if has_lc else None), lap_completed=lc)
                    # Also stamp an embedded officialLapTime copying the stale baseline to prove it cannot leak back.
                    l1[-1]['officialLapTime'] = 125.00
                    out = self.assertParity(l1 + l2)
                    self.assertIsNone(out[0]['officialTime'])
                    self.assertEqual(out[0]['timingSource'], 'estimated')
                    self.assertFalse(out[0]['recordEligible'])
                    self.assertFalse(out[0]['invalid'])
                    self.assertEqual(out[0]['invalidReason'], 'no_official_time')

    def test_40_embedded_official_rejected_when_lap_completed_does_not_increment(self):
        l1 = _make_lap(5, 0.0, 125.0, dt=0.25, official=125.02, lap_completed=4)
        l2 = _make_lap(6, 125.25, 3.0, dt=0.25, pct_start=0.001, pct_end=0.03, lap_completed=4)
        out = self.assertParity(l1 + l2)
        self.assertIsNone(out[0]['officialTime'])
        self.assertEqual(out[0]['timingSource'], 'estimated')
        self.assertFalse(out[0]['recordEligible'])
        self.assertFalse(out[0]['invalid'])

    def test_41_case_a_timestamp_reset_at_crossing_rejected(self):
        # 20 Hz, lap 5, LapCompleted=4, last_time=125.000s, crosses to lap 6 at t=125.050s with timestamp=0
        l1 = _make_lap(5, 0.0, 125.0, dt=0.05, track_len=5741.1,
                       last_time=125.0, last_time_raw=125.0, lap_completed=4)
        l2 = _make_lap(6, 125.05, 3.0, dt=0.05, track_len=5741.1, pct_start=0.001, pct_end=0.03,
                       last_time=125.05, last_time_raw=125.05, lap_completed=5)
        for idx, r in enumerate(l2):
            r['timestamp'] = idx * 50  # reset to 0 while t continues
        out = self.assertParity(l1 + l2)
        self.assertIsNone(out[0]['officialTime'])
        self.assertFalse(out[0]['recordEligible'])
        self.assertEqual(out[0]['invalidReason'], 'unconfirmed_crossing')

    def test_42_case_b_persistent_lap_completed_drop_rejected_and_normal_kept(self):
        # Case B: LapCompleted drops 4 -> 0 and stays 0
        l1 = _make_lap(5, 0.0, 125.0, dt=0.05, track_len=5741.1,
                       last_time=125.0, last_time_raw=125.0, lap_completed=4)
        l2_drop = _make_lap(6, 125.05, 3.0, dt=0.05, track_len=5741.1, pct_start=0.001, pct_end=0.03,
                            last_time=125.05, last_time_raw=125.05, lap_completed=0)
        out_drop = self.assertParity(l1 + l2_drop)
        self.assertIsNone(out_drop[0]['officialTime'])
        self.assertFalse(out_drop[0]['recordEligible'])
        # IBT path must also reject Case B
        ibt_drop = [dict(r) for r in (l1 + l2_drop)]
        _attach_official_lap_times(ibt_drop)
        l1_end = max((r for r in ibt_drop if r['lap'] == 5), key=lambda r: r['t'])
        self.assertIsNone(l1_end.get('officialLapTime'))

        # Normal 4 -> 5 keeps official time
        l2_ok = _make_lap(6, 125.05, 3.0, dt=0.05, track_len=5741.1, pct_start=0.001, pct_end=0.03,
                          last_time=125.05, last_time_raw=125.05, lap_completed=5)
        out_ok = self.assertParity(l1 + l2_ok)
        self.assertAlmostEqual(out_ok[0]['officialTime'], 125.05, places=4)
        self.assertTrue(out_ok[0]['recordEligible'])

        # Transient 1-tick dip 4 -> 0 -> 5 still accepts official time
        l2_dip = [dict(r) for r in l2_ok]
        l2_dip[0]['lapCompleted'] = 0
        out_dip = self.assertParity(l1 + l2_dip)
        self.assertAlmostEqual(out_dip[0]['officialTime'], 125.05, places=4)
        self.assertTrue(out_dip[0]['recordEligible'])

    def test_43_mid_window_discontinuity_breaks_publication_scan(self):
        l1 = _make_lap(5, 0.0, 125.0, dt=0.1, track_len=5741.1,
                       last_time=124.5, last_time_raw=124.5, lap_completed=4)
        l2 = _make_lap(6, 125.1, 1.0, dt=0.1, track_len=5741.1, pct_start=0.001, pct_end=0.015,
                       last_time=124.5, last_time_raw=124.5, lap_completed=4)
        # After a tow/break inside l2 (still within the 3s window), a new official time appears; scan must stop before breakBefore.
        l2_after = _make_lap(6, 126.5, 1.0, dt=0.1, track_len=5741.1, pct_start=0.02, pct_end=0.03,
                             last_time=125.1, last_time_raw=125.1, lap_completed=5, break_first=True, x_base=500.0)
        out = self.assertParity(l1 + l2 + l2_after)
        self.assertIsNone(out[0]['officialTime'])
        self.assertFalse(out[0]['recordEligible'])

    def test_44_mid_track_start_end_and_sandwiched_valid_lap(self):
        rows = (
            _make_lap(1, 0.0, 60.0, pct_start=0.45, pct_end=0.999)
            + _make_lap(2, 60.1, 128.0, pct_start=0.001, pct_end=0.999, last_time=128.05, last_time_raw=128.05, lap_completed=1)
            + _make_lap(3, 188.2, 55.0, pct_start=0.001, pct_end=0.42, last_time=128.05, last_time_raw=128.05, lap_completed=2)
        )
        out = self.assertParity(rows)
        self.assertTrue(out[0]['partial'] and not out[0]['recordEligible'])
        self.assertFalse(out[1]['partial'])
        self.assertTrue(out[1]['recordEligible'])
        self.assertAlmostEqual(out[1]['officialTime'], 128.05, places=4)
        self.assertTrue(out[2]['partial'] and not out[2]['recordEligible'])

        # Test that starts and ends mid-track (single fragment)
        mid_only = _make_lap(1, 0.0, 40.0, pct_start=0.25, pct_end=0.65)
        out_mid = self.assertParity(mid_only)
        self.assertTrue(out_mid[0]['partial'] and not out_mid[0]['recordEligible'])

    def test_45_pit_approach_surface2_off_pit_road_vs_actual_pit_lane(self):
        # Apron approach (trackSurface=2, onPitRoad=False) without official time -> NOT pit_road, stays no_official_time
        l1 = _make_lap(1, 0.0, 140.0, dt=0.1, track_len=5741.1, pct_start=0.001, pct_end=0.999)
        for r in l1:
            if 0.929 <= r['lapDistPct'] <= 0.931:
                r['trackSurface'] = 2
                r['onPitRoad'] = False
        l2 = _make_lap(2, 140.1, 3.0, dt=0.1, track_len=5741.1, pct_start=0.001, pct_end=0.03)
        out_apron = self.assertParity(l1 + l2)
        self.assertFalse(out_apron[0]['partial'])
        self.assertEqual(out_apron[0]['invalidReason'], 'no_official_time')
        self.assertFalse(out_apron[0]['recordEligible'])

        # Real pit lane entry (onPitRoad=True) WITH official time -> MUST be excluded as pit_road
        l1_pit = _make_lap(1, 0.0, 152.0, dt=0.1, track_len=5741.1, pct_start=0.001, pct_end=0.999, on_pit_end=True, surf_end=2)
        l2_pit = _make_lap(2, 152.1, 3.0, dt=0.1, track_len=5741.1, pct_start=0.001, pct_end=0.03,
                           last_time=152.311, last_time_raw=152.311, lap_completed=1, on_pit_start=True, surf_start=2)
        out_pit = self.assertParity(l1_pit + l2_pit)
        self.assertTrue(out_pit[0]['partial'])
        self.assertFalse(out_pit[0]['recordEligible'])
        self.assertEqual(out_pit[0]['invalidReason'], 'pit_road')
        self.assertAlmostEqual(out_pit[0]['officialTime'], 152.311, places=3)

    def test_46_final_lap_proximity_never_certifies_without_crossing(self):
        # Closed circle returning within 20m of S/F at pct=0.999, but capture ends without crossing -> MUST be partial!
        l1 = _make_lap(1, 0.0, 128.0, closed_circle=True, official=128.0, lap_completed=0)
        l2 = _make_lap(2, 128.1, 127.8, closed_circle=True, pct_start=0.001, pct_end=0.999,
                       last_time=128.0, last_time_raw=128.0, lap_completed=1)
        out = self.assertParity(l1 + l2)
        self.assertTrue(out[0]['recordEligible'])
        self.assertTrue(out[1]['partial'])
        self.assertFalse(out[1]['recordEligible'])
        self.assertEqual(out[1]['invalidReason'], 'unconfirmed_crossing')

        # Whereas if the driver crosses S/F and stops immediately after (even 1 sample), the closed lap IS certified.
        l2_cross = _make_lap(2, 128.1, 128.0, closed_circle=True, pct_start=0.001, pct_end=0.999,
                             last_time=128.0, last_time_raw=128.0, lap_completed=1)
        l3_stop = _make_lap(3, 256.2, 0.5, dt=0.1, pct_start=0.0005, pct_end=0.001, speed=0.0,
                            last_time=128.05, last_time_raw=128.05, lap_completed=2)
        out_stop = self.assertParity(l1 + l2_cross + l3_stop)
        self.assertTrue(out_stop[1]['recordEligible'])
        self.assertAlmostEqual(out_stop[1]['officialTime'], 128.05, places=3)
        self.assertTrue(out_stop[2]['partial'])

    def test_47_center_hub_round_ms_and_gap_safe_duration(self):
        import center_hub
        self.assertEqual(center_hub._round_ms(125.0005), 125001)
        self.assertEqual(center_hub._round_ms(145.5461), 145546)
        # Gap inside rows must NOT add lost time
        dur = center_hub._observed_lap_duration([
            {'t': 0.0}, {'t': 1.0}, {'t': 50.0, 'gap': True}, {'t': 52.0}
        ])
        self.assertAlmostEqual(dur, 3.0, places=6)

    def test_48_variant_a_persistent_drop_after_brief_increment_rejected(self):
        # 20 Hz, lap 5 complete (0.0001 -> 0.9999, closed circle, t=0..125, LapCompleted=4, last=125.000)
        # Lap 6 at 125.05 for 3.5s: first 2 ticks LapCompleted=5 with 125.000; tick 2 onward drops persistently to 0 and 125.050 appears
        l5 = _make_lap(5, 0.0, 125.0, dt=0.05, track_len=5741.1, closed_circle=True,
                       pct_start=0.0001, pct_end=0.9999,
                       last_time=125.0, last_time_raw=125.0, lap_completed=4)
        l6 = _make_lap(6, 125.05, 3.5, dt=0.05, track_len=5741.1,
                       pct_start=0.0001, pct_end=0.03,
                       last_time=125.0, last_time_raw=125.0, lap_completed=5)
        for idx, r in enumerate(l6):
            if idx >= 2:
                r['lapCompleted'] = 0
                r['lapLastTime'] = 125.05
                r['lapLastTimeRaw'] = 125.05
        out = self.assertParity(l5 + l6)
        self.assertIsNone(out[0]['officialTime'])
        self.assertFalse(out[0]['recordEligible'])
        # IBT path must also reject Variant A
        ibt_rows = [dict(r) for r in (l5 + l6)]
        _attach_official_lap_times(ibt_rows)
        l5_end = max((r for r in ibt_rows if r['lap'] == 5), key=lambda r: r['t'])
        self.assertIsNone(l5_end.get('officialLapTime'))

    def test_49_variant_b_midlap_drop_to_zero_then_0_to_1_rejected(self):
        # 20 Hz, lap 5 starts at LapCompleted=4, drops mid-lap to 0 persistently, crosses 0 -> 1 with 125.050
        l5 = _make_lap(5, 0.0, 125.0, dt=0.05, track_len=5741.1, closed_circle=True,
                       pct_start=0.0001, pct_end=0.9999,
                       last_time=125.0, last_time_raw=125.0, lap_completed=4)
        mid = len(l5) // 2
        for r in l5[mid:]:
            r['lapCompleted'] = 0
        l6 = _make_lap(6, 125.05, 3.5, dt=0.05, track_len=5741.1,
                       pct_start=0.0001, pct_end=0.03,
                       last_time=125.05, last_time_raw=125.05, lap_completed=1)
        out = self.assertParity(l5 + l6)
        self.assertIsNone(out[0]['officialTime'])
        self.assertFalse(out[0]['recordEligible'])
        # IBT path must also reject Variant B
        ibt_rows = [dict(r) for r in (l5 + l6)]
        _attach_official_lap_times(ibt_rows)
        l5_end = max((r for r in ibt_rows if r['lap'] == 5), key=lambda r: r['t'])
        self.assertIsNone(l5_end.get('officialLapTime'))

    def test_50_already_confirmed_before_later_reset_and_midlap_transient_preserved(self):
        # Case 1: ticks 0-1 already confirm LapCompleted=5 AND 125.050 BEFORE tick 2 drops persistently to 0
        l5 = _make_lap(5, 0.0, 125.0, dt=0.05, track_len=5741.1, closed_circle=True,
                       pct_start=0.0001, pct_end=0.9999,
                       last_time=125.0, last_time_raw=125.0, lap_completed=4)
        l6 = _make_lap(6, 125.05, 3.5, dt=0.05, track_len=5741.1,
                       pct_start=0.0001, pct_end=0.03,
                       last_time=125.05, last_time_raw=125.05, lap_completed=5)
        for idx, r in enumerate(l6):
            if idx >= 2:
                r['lapCompleted'] = 0
        out_conf = self.assertParity(l5 + l6)
        self.assertAlmostEqual(out_conf[0]['officialTime'], 125.05, places=4)
        self.assertTrue(out_conf[0]['recordEligible'])
        ibt_conf = [dict(r) for r in (l5 + l6)]
        _attach_official_lap_times(ibt_conf)
        l5_end_c = max((r for r in ibt_conf if r['lap'] == 5), key=lambda r: r['t'])
        self.assertAlmostEqual(l5_end_c.get('officialLapTime'), 125.05, places=4)

        # Case 2: mid-lap 1-tick transient 4 -> 0 -> 4 still allows normal 4 -> 5 confirmation
        l5_tr = [dict(r) for r in l5]
        l5_tr[len(l5_tr) // 2]['lapCompleted'] = 0
        l6_ok = _make_lap(6, 125.05, 3.5, dt=0.05, track_len=5741.1,
                          pct_start=0.0001, pct_end=0.03,
                          last_time=125.05, last_time_raw=125.05, lap_completed=5)
        out_tr = self.assertParity(l5_tr + l6_ok)
        self.assertAlmostEqual(out_tr[0]['officialTime'], 125.05, places=4)
        self.assertTrue(out_tr[0]['recordEligible'])


if __name__ == '__main__':
    unittest.main()
