import json
import math
from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from portable import export_session, import_session
from session_preview import second_lap_preview
from sims.iracing_ibt import (
    IbtFile,
    find_matching_ibt,
    find_matching_ibts,
    parse_ibt,
    reconcile_session_with_ibt,
    reconcile_session_with_ibts,
)
from sims.schema import (
    SIM_IRACING,
    TRACK_SURFACE_IN_PIT_STALL,
    TRACK_SURFACE_NOT_IN_WORLD,
    TRACK_SURFACE_OFF_TRACK,
    TRACK_SURFACE_ON_TRACK,
)
from telemetry import analyze
from tests.iracing_fixtures import IracingBinaryBuilder, circular_track_lat_lon


class IracingIbtTests(unittest.TestCase):
    def setUp(self):
        self.builder = IracingBinaryBuilder()

    def _make_sample(self, st, lap, lap_time, pct, angle, **overrides):
        lat, lon = circular_track_lat_lon(angle)
        circumference = 2 * math.pi * 150.0
        base = {
            'SessionTime': st,
            'SessionNum': 0,
            'Lap': lap,
            'LapCurrentLapTime': lap_time,
            'LapDist': pct * circumference,
            'LapDistPct': pct,
            'Speed': 45.0,
            'RPM': 7400.0,
            'Gear': 4,
            'Throttle': 0.85,
            'Brake': 0.10,
            'Clutch': 1.0,
            'SteeringWheelAngle': math.radians(45.0),     # +left in iRacing -> negative steer in VertexLab
            'SteeringWheelAngleMax': math.radians(540.0), # 540 deg lock-to-lock -> 270 deg half-lock
            'Lat': lat,
            'Lon': lon,
            'Alt': 412.5,
            'LatAccel': 9.80665,                          # +left in iRacing -> -1G accelX in VertexLab
            'LongAccel': -4.903325,                       # braking -> -0.5G accelZ
            'VertAccel': 0.2,
            'LFtempCM': 82.0,
            'RFtempCM': 85.0,
            'LRtempCM': 79.0,
            'RRtempCM': 81.0,
            'PlayerTrackSurface': TRACK_SURFACE_ON_TRACK,
            'PlayerCarPosition': 2,
            'PlayerCarMyIncidentCount': 0,
            'IsOnTrack': True,
            'IsReplayPlaying': False,
            'OnPitRoad': False,
            'LFshockVel_ST': (0.1, 0.2, 0.3, 0.4, 0.5, 0.6),
        }
        base.update(overrides)
        return base

    def test_parses_multilap_ibt_units_signs_gps_offtrack_and_360hz_channels(self):
        samples = []
        t = 10.0
        # Outlap starting in pit stall (Lap 0, partial=True)
        for k in range(5):
            samples.append(self._make_sample(
                t + k * 0.1, 0, k * 0.1, 0.85 + k * 0.03, 2 * math.pi * (0.85 + k * 0.03),
                PlayerTrackSurface=TRACK_SURFACE_IN_PIT_STALL if k < 2 else TRACK_SURFACE_ON_TRACK,
                Gear=0 if k == 0 else (-1 if k == 1 else 2),
                Clutch=0.25 if k == 0 else 1.0,
            ))
        t += 0.5
        # Two complete flying laps (Lap 1 & Lap 2), with an off-track excursion on Lap 1
        steps = 24
        for lap in (1, 2):
            for k in range(steps):
                pct = k / steps
                angle = 2 * math.pi * pct
                is_off = (lap == 1 and k == 10)
                samples.append(self._make_sample(
                    t, lap, k * 0.5, pct, angle,
                    PlayerTrackSurface=TRACK_SURFACE_OFF_TRACK if is_off else TRACK_SURFACE_ON_TRACK,
                    PlayerCarMyIncidentCount=1 if (lap == 1 and k >= 10) or lap == 2 else 0,
                ))
                t += 0.5
        # Final crossing sample on Lap 2 near start/finish so Lap 2 closes cleanly
        samples.append(self._make_sample(t, 2, steps * 0.5, 0.995, 2 * math.pi * 0.995, PlayerCarMyIncidentCount=1))

        blob = self.builder.build_ibt(samples)
        parsed = parse_ibt(blob)
        meta = parsed['meta']
        rows = parsed['rows']

        self.assertEqual(meta['sim'], SIM_IRACING)
        self.assertEqual(meta['telemetrySource'], 'ibt')
        self.assertEqual(meta['trackId'], 163)
        self.assertEqual(meta['trackName'], 'Circuit de Spa-Francorchamps')
        self.assertEqual(meta['trackConfig'], 'Grand Prix Pits')
        self.assertEqual(meta['carId'], 169)
        self.assertEqual(meta['carName'], 'Porsche 911 GT3 R (992)')
        self.assertEqual(meta['carOrdinal'], 0)
        self.assertEqual(meta['incidents'], 1)
        self.assertEqual(len(meta['sectors']), 3)
        self.assertEqual(len(rows), len(samples))

        # Verify unit and sign conversions
        first = rows[0]
        self.assertIsNone(first['gear'])          # iRacing Gear 0 (Neutral) -> None
        self.assertEqual(first['gearRaw'], 0)
        self.assertAlmostEqual(first['clutch'], 75.0)
        self.assertEqual(rows[1]['gear'], 0)      # iRacing Gear -1 (Reverse) -> 0 ('R')
        self.assertEqual(rows[1]['gearRaw'], -1)

        flying = rows[5]
        self.assertAlmostEqual(flying['speed'], 162.0, places=4)  # 45 m/s * 3.6
        self.assertAlmostEqual(flying['throttle'], 85.0, places=4)
        self.assertAlmostEqual(flying['brake'], 10.0, places=4)
        self.assertEqual(flying['gear'], 4)
        # +45 deg left out of 270 deg half-lock -> -1/6 * 127 = -21.167
        self.assertAlmostEqual(flying['steer'], -127.0 / 6.0, places=2)
        self.assertAlmostEqual(flying['steeringWheelAngle'], math.radians(45.0), places=5)
        self.assertAlmostEqual(flying['accelX'], -9.80665, places=4)
        self.assertAlmostEqual(flying['accelZ'], -4.903325, places=4)
        self.assertEqual(flying['tireTempsC'], [82.0, 85.0, 79.0, 81.0])
        self.assertFalse(flying['offTrack'])
        self.assertTrue(rows[5 + 10]['offTrack'])
        self.assertEqual(rows[5 + 10]['trackSurface'], TRACK_SURFACE_OFF_TRACK)

        # Verify lap analysis & closed-circuit distance from projected WGS-84 coordinates
        laps = analyze(rows)
        self.assertEqual(len(laps), 3)
        self.assertTrue(laps[0]['partial'])   # Outlap from pit stall
        self.assertFalse(laps[1]['partial'])  # Complete flying lap 1 (confirmed crossing into lap 2)
        self.assertTrue(laps[2]['partial'])   # Stops at pct=0.995 without confirmed crossing into lap 3
        self.assertEqual(laps[2]['invalidReason'], 'unconfirmed_crossing')
        expected_circumference = 2 * math.pi * 150.0
        self.assertGreater(laps[1]['rows'][-1]['d'], expected_circumference * 0.88)

        # Verify 360 Hz countAsTime channel expansion
        ibt = IbtFile(blob)
        self.assertEqual(ibt.high_rate_channels, ['LFshockVel_ST'])
        high_rate = ibt.read_high_rate_channel('LFshockVel_ST')
        self.assertEqual(len(high_rate), len(samples) * 6)
        self.assertAlmostEqual(high_rate[1][0] - high_rate[0][0], 1.0 / 360.0, places=6)
        self.assertAlmostEqual(high_rate[2][1], 0.3, places=5)

    def test_handles_truncated_unflushed_ibt_gracefully(self):
        samples = [self._make_sample(1.0 + i * 0.05, 1, i * 0.05, i * 0.01, i * 0.05) for i in range(10)]
        # Declare 50 records in header, truncate 1.5 records from file end
        truncated = self.builder.build_ibt(samples, declared_records=50, truncate_bytes=self.builder.buf_len + 7)
        ibt = IbtFile(truncated)
        self.assertEqual(ibt.record_count, 8)
        rows = list(ibt.iter_canonical_rows())
        self.assertEqual(len(rows), 8)

    def test_reconcile_session_with_ibt_preserves_obs_video_sync_across_pause(self):
        # Build .ibt with two active driving segments (SessionTime 100..102 and 130..132)
        # separated by an inactive garage pause (102..130)
        ibt_samples = []
        for k in range(21):  # 100.0 .. 102.0 at 10 Hz
            st = 100.0 + k * 0.1
            ibt_samples.append(self._make_sample(st, 1, k * 0.1, k * 0.02, k * 0.1))
        for k in range(1, 5):  # garage inactive
            ibt_samples.append(self._make_sample(105.0 + k, 1, 2.0, 0.4, 2.0, IsOnTrack=False))
        for k in range(21):  # 130.0 .. 132.0 at 10 Hz
            st = 130.0 + k * 0.1
            ibt_samples.append(self._make_sample(st, 1, 2.0 + k * 0.1, 0.42 + k * 0.02, 2.0 + k * 0.1))
        ibt_bytes = self.builder.build_ibt(ibt_samples, tick_rate=10)

        # Simulate live SHM capture that dropped half the ticks (every 0.2s) and paused OBS at t=2.0s
        live_rows = []
        for k in range(0, 21, 2):
            t_live = round(k * 0.1, 4)
            live_rows.append(dict(
                sim=SIM_IRACING, active=True, t=t_live, raceTime=100.0 + t_live,
                timestamp=int((100.0 + t_live) * 1000), lap=1, lapTime=t_live,
                x=float(k), z=0.0, speed=150.0, breakBefore=False, videoTime=t_live,
            ))
        for k in range(0, 21, 2):
            t_live = round(2.0 + k * 0.1, 4)
            live_rows.append(dict(
                sim=SIM_IRACING, active=True, t=t_live, raceTime=130.0 + k * 0.1,
                timestamp=int((130.0 + k * 0.1) * 1000), lap=1, lapTime=t_live,
                x=float(20 + k), z=0.0, speed=150.0, breakBefore=(k == 0), videoTime=5.0 + k * 0.1,
            ))
        live_meta = dict(
            id='a' * 32, sim=SIM_IRACING, name='Practice · Spa · Porsche', created=1735000000.0,
            ended=1735000040.0, duration=4.0, version=2, carOrdinal=0, carId=169, trackId=163,
            iracingSessionId=123456, iracingSubSessionId=654321, iracingSessionNum=0,
            telemetrySource='irsdk-shm', offset=0,
            syncSegments=[
                dict(tStart=0.0, tEnd=2.0, videoStart=0.0),
                dict(tStart=2.0, tEnd=4.0, videoStart=5.0),
            ],
            syncState='estimated',
        )

        updated_meta, reconciled_rows = reconcile_session_with_ibt(live_meta, live_rows, ibt_bytes)
        self.assertEqual(updated_meta['telemetrySource'], 'ibt')
        self.assertEqual(len(reconciled_rows), 42)  # Full lossless density restored (vs 22 live rows)
        self.assertEqual(updated_meta['trackName'], 'Circuit de Spa-Francorchamps')
        self.assertEqual(len(updated_meta['sectors']), 3)
        self.assertIsNotNone(updated_meta['originLatLon'])

        # Segment 1 video sync preserved: t=1.0 -> videoTime=1.0
        mid_seg1 = next(r for r in reconciled_rows if abs(r['t'] - 1.0) < 1e-4)
        self.assertAlmostEqual(mid_seg1['videoTime'], 1.0, places=4)
        self.assertFalse(mid_seg1['breakBefore'])

        # Segment 2 resume break & OBS offset preserved: t=3.0 -> videoTime=6.0
        seg2_start = next(r for r in reconciled_rows if r['breakBefore'])
        self.assertAlmostEqual(seg2_start['t'], 2.0, places=4)
        mid_seg2 = next(r for r in reconciled_rows if abs(r['t'] - 3.0) < 1e-4)
        self.assertAlmostEqual(mid_seg2['videoTime'], 6.0, places=4)

    def test_find_matching_ibt_and_vrtx_roundtrip_preserve_multisim_metadata_without_local_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tel_dir = root / 'iracing-telemetry'
            tel_dir.mkdir()
            samples = [self._make_sample(1.0 + i * 0.1, 1, i * 0.1, i * 0.05, i * 0.2) for i in range(12)]
            ibt_file = tel_dir / 'porsche_spa.ibt'
            ibt_file.write_bytes(self.builder.build_ibt(samples))

            meta_query = dict(
                sim=SIM_IRACING, created=ibt_file.stat().st_mtime - 5,
                trackId=163, carId=169, iracingSessionId=123456, iracingSubSessionId=654321,
            )
            found = find_matching_ibt(tel_dir, meta_query)
            self.assertEqual(found, ibt_file)

            # Parse, save locally, preview, export .vrtx, and import on another device
            parsed = parse_ibt(ibt_file)
            sid = 'c' * 32
            meta = dict(
                parsed['meta'],
                id=sid,
                replays=[{'name': 'coaching.rpy', 'size': 4096, 'mtime': 1735000010.0, 'path': 'C:\\secret\\coaching.rpy'}],
                replayPaths=['C:\\secret\\coaching.rpy'],
            )
            jsonl_path = root / f'{sid}.jsonl'
            jsonl_path.write_text(''.join(json.dumps(r) + '\n' for r in parsed['rows']), encoding='utf-8')
            preview = second_lap_preview(jsonl_path)
            self.assertIsNotNone(preview)
            self.assertIn('M', preview['path'])

            archive = root / 'iracing-stint.vrtx'
            export_session(meta, jsonl_path, archive, {'version': 1})
            with zipfile.ZipFile(archive) as zf:
                exported_meta = json.loads(zf.read('session.json'))
            self.assertEqual(exported_meta['sim'], SIM_IRACING)
            self.assertEqual(exported_meta['trackName'], 'Circuit de Spa-Francorchamps')
            self.assertEqual(exported_meta['carName'], 'Porsche 911 GT3 R (992)')
            self.assertEqual(exported_meta['telemetrySource'], 'ibt')
            self.assertNotIn('ibtPath', exported_meta)
            self.assertNotIn('replayPaths', exported_meta)
            self.assertEqual(exported_meta['replays'], [{'name': 'coaching.rpy', 'size': 4096, 'mtime': 1735000010.0}])

            dest = root / 'imported'
            imported = import_session(archive, dest)
            restored = json.loads((dest / f"{imported['id']}.json").read_text(encoding='utf-8'))
            self.assertEqual(restored['sim'], SIM_IRACING)
            self.assertEqual(restored['trackId'], 163)
            self.assertEqual(restored['sectors'], meta['sectors'])

    def test_filters_not_in_world_glitches_and_fixes_sf_lap_time_reset_lag(self):
        # Simulate iRacing crossing S/F from lap 1 (175.89s) -> lap 2 where LapCurrentLapTime lags ~0.2s
        # before resetting, plus a 1-tick NotInWorld (-1) tow glitch on lap 0.
        samples = [
            self._make_sample(175.88, 1, 175.88, 0.999, 6.27),
            self._make_sample(175.90, 2, 175.90, 0.001, 0.01),  # stale previous-lap clock!
            self._make_sample(175.92, 2, 175.92, 0.002, 0.02),  # stale previous-lap clock!
            self._make_sample(176.20, 2, 0.30, 0.010, 0.06),    # iRacing clock reset caught up
            self._make_sample(176.22, 0, 0.32, 0.0, 0.0, PlayerTrackSurface=TRACK_SURFACE_NOT_IN_WORLD),  # glitch!
            self._make_sample(176.24, 2, 0.34, 0.012, 0.08),
        ]
        parsed = parse_ibt(self.builder.build_ibt(samples))
        rows = parsed['rows']
        # The NotInWorld (-1) glitch tick must be dropped as inactive
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(r['trackSurface'] != TRACK_SURFACE_NOT_IN_WORLD for r in rows))
        # First two ticks of Lap 2 must have corrected elapsed lapTime (~0.00s, 0.02s), NOT 175.90s!
        lap2_rows = [r for r in rows if r['lap'] == 2]
        self.assertAlmostEqual(lap2_rows[0]['lapTime'], 0.0, places=4)
        self.assertAlmostEqual(lap2_rows[1]['lapTime'], 0.02, places=4)
        self.assertAlmostEqual(lap2_rows[2]['lapTime'], 0.30, places=4)

    def test_reconciles_multiple_ibts_across_esc_garage_pause_with_compact_rows(self):
        # iRacing creates separate .ibt files before and after ESC to garage.
        ibt1_samples = [self._make_sample(100.0 + k * 0.1, 1, k * 0.1, k * 0.02, k * 0.1) for k in range(11)]
        ibt2_samples = [self._make_sample(150.0 + k * 0.1, 2, k * 0.1, 0.5 + k * 0.02, 2.0 + k * 0.1) for k in range(11)]

        with tempfile.TemporaryDirectory() as tmp:
            tel_dir = Path(tmp)
            p1 = tel_dir / 'stint_part1.ibt'
            p2 = tel_dir / 'stint_part2.ibt'
            p1.write_bytes(self.builder.build_ibt(ibt1_samples, start_date=1735000000))
            p2.write_bytes(self.builder.build_ibt(ibt2_samples, start_date=1735000050))

            live_rows = [
                dict(sim=SIM_IRACING, active=True, t=round(k * 0.1, 4), raceTime=100.0 + k * 0.1,
                     timestamp=int((100.0 + k * 0.1) * 1000), lap=1, lapTime=k * 0.1,
                     x=0.0, z=0.0, speed=150.0, breakBefore=False, videoTime=round(k * 0.1, 4))
                for k in range(0, 11, 2)
            ] + [
                dict(sim=SIM_IRACING, active=True, t=round(1.0 + k * 0.1, 4), raceTime=150.0 + k * 0.1,
                     timestamp=int((150.0 + k * 0.1) * 1000), lap=2, lapTime=k * 0.1,
                     x=0.0, z=0.0, speed=150.0, breakBefore=(k == 0), videoTime=round(4.0 + k * 0.1, 4))
                for k in range(0, 11, 2)
            ]
            meta = dict(
                id='d' * 32, sim=SIM_IRACING, name='Practice · Spa', created=p1.stat().st_mtime - 10,
                ended=p2.stat().st_mtime + 10, duration=2.0, version=2, carOrdinal=0, carId=169, trackId=163,
                iracingSessionId=123456, iracingSubSessionId=654321, iracingSessionNum=0,
                telemetrySource='irsdk-shm', offset=0,
                syncSegments=[
                    dict(tStart=0.0, tEnd=1.0, videoStart=0.0),
                    dict(tStart=1.0, tEnd=2.0, videoStart=4.0),
                ],
                syncState='estimated',
            )
            matched = find_matching_ibts(tel_dir, meta, live_st_range=(100.0, 151.0))
            self.assertEqual(matched, [p1, p2])

            updated, rows = reconcile_session_with_ibts(meta, live_rows, matched)
            self.assertEqual(updated['telemetrySource'], 'ibt')
            self.assertEqual(len(updated['ibtPaths']), 2)
            self.assertEqual(len(rows), 22)
            # Compact rows must omit static session metadata like sectors/trackName
            self.assertNotIn('sectors', rows[0])
            self.assertNotIn('trackName', rows[0])
            # Second segment must carry breakBefore=True and videoTime aligned to 4.0s
            seg2 = next(r for r in rows if r['breakBefore'])
            self.assertAlmostEqual(seg2['t'], 1.0, places=4)
            self.assertAlmostEqual(seg2['videoTime'], 4.0, places=4)

    def test_wheel_slip_surface_temps_and_official_last_lap_time_from_ibt(self):
        # Build 2 laps: Lap 1 finishes around 12.00s with official LapLastLapTime=11.985 published
        # 2 ticks into Lap 2; include real wheel speeds and surface temperatures.
        samples = []
        for k in range(24):
            pct = k / 24.0
            samples.append(self._make_sample(
                10.0 + k * 0.5, 1, k * 0.5, pct, 2 * math.pi * pct,
                VelocityX=40.0, VelocityY=1.2,
                LFspeed=36.0, RFspeed=40.0, LRspeed=43.0, RRspeed=40.0,
                LFtempM=95.5, RFtempM=98.2, LRtempM=88.0, RRtempM=90.1,
                LFshockDefl=0.012, RFshockDefl=0.014, LRshockDefl=0.018, RRshockDefl=0.017,
            ))
        # Cross into Lap 2: tick 0 still has stale LapLastLapTime=0, tick 2 publishes official 11.985s!
        samples.append(self._make_sample(22.0, 2, 12.01, 0.002, 0.01, LapLastLapTime=0.0))
        samples.append(self._make_sample(22.1, 2, 0.10, 0.010, 0.06, LapLastLapTime=11.985))
        samples.append(self._make_sample(22.2, 2, 0.20, 0.020, 0.12, LapLastLapTime=11.985))

        parsed = parse_ibt(self.builder.build_ibt(samples))
        rows = parsed['rows']
        # Surface temp (M) takes priority over carcass temp (CM)
        self.assertEqual(rows[0]['tireTempsC'], [95.5, 98.2, 88.0, 90.1])
        # LF braking lockup (-10% slip -> negative ratio, ~0.86 combined), LR wheelspin (+7% ratio)
        self.assertLess(rows[0]['tireSlipRatio'][0], -0.09)
        self.assertGreater(rows[0]['tireSlipRatio'][2], 0.06)
        self.assertGreater(rows[0]['tireSlipCombined'][0], 0.8)
        self.assertEqual(rows[0]['suspension'], [0.012, 0.014, 0.018, 0.017])

        laps = analyze(rows)
        self.assertEqual(len(laps), 2)
        self.assertFalse(laps[0]['partial'])
        self.assertAlmostEqual(laps[0]['officialTime'], 11.985, places=4)
        self.assertTrue(laps[1]['partial'])

    def test_brake_abs_active_extracted_from_ibt(self):
        samples = [
            self._make_sample(10.0, 1, 0.0, 0.05, 0.1, Brake=0.35, BrakeABSactive=False),
            self._make_sample(10.1, 1, 0.1, 0.06, 0.12, Brake=0.82, BrakeABSactive=True),
            self._make_sample(10.2, 1, 0.2, 0.07, 0.14, Brake=0.0, BrakeABSactive=False),
        ]
        rows = parse_ibt(self.builder.build_ibt(samples))['rows']
        self.assertFalse(rows[0]['absActive'])
        self.assertTrue(rows[1]['absActive'])
        self.assertFalse(rows[2]['absActive'])

    def test_resolve_brand_matches_iracing_car_names_without_false_positives(self):
        from server import resolve_brand
        self.assertEqual(resolve_brand(0, 'BMW M2 Racing (G87)')['logo'], 'brand-bmw-m.png')
        self.assertEqual(resolve_brand(0, 'Toyota GR86')['logo'], 'emblem-toyota.svg')
        self.assertEqual(resolve_brand(0, 'Porsche 911 GT3 R (992)')['logo'], 'emblem-porsche.svg')
        self.assertEqual(resolve_brand(0, 'Global Mazda MX-5 Cup')['logo'], 'emblem-mazda.svg')
        self.assertEqual(resolve_brand(0, 'Mercedes-AMG GT3 2020')['logo'], 'brand-mercedes-amg.png')
        self.assertIsNone(resolve_brand(0, 'Dallara F3'))

    def test_runtime_library_reports_available_sims_and_filters_by_sim(self):
        from server import Runtime
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            s_ir = '11111111111111111111111111111111'
            s_fh = '22222222222222222222222222222222'
            (data_dir / f'{s_ir}.json').write_text(json.dumps({
                'id': s_ir, 'name': 'BMW M2', 'sim': 'iracing', 'carName': 'BMW M2 Racing (G87)', 'created': 200,
            }), encoding='utf-8')
            (data_dir / f'{s_ir}.jsonl').write_text('', encoding='utf-8')
            (data_dir / f'{s_fh}.json').write_text(json.dumps({
                'id': s_fh, 'name': 'FH6 Run', 'carOrdinal': 247, 'created': 100,
            }), encoding='utf-8')
            (data_dir / f'{s_fh}.jsonl').write_text('', encoding='utf-8')
            rt = Runtime(data_dir, sim_source='auto')
            try:
                all_page = rt.sessions(offset=0, limit=12)
                self.assertEqual(all_page['availableSims'], ['iracing', 'fh6'])
                self.assertEqual(all_page['simCounts'], {'iracing': 1, 'fh6': 1})
                self.assertEqual(all_page['total'], 2)
                ir_page = rt.sessions(offset=0, limit=12, sim='iracing')
                self.assertEqual([i['id'] for i in ir_page['items']], [s_ir])
                self.assertEqual(ir_page['availableSims'], ['iracing', 'fh6'])
                fh_page = rt.sessions(offset=0, limit=12, sim='fh6')
                self.assertEqual([i['id'] for i in fh_page['items']], [s_fh])
            finally:
                rt.close()

    def test_find_matching_ibts_polls_until_delayed_ibt_appears(self):
        import threading
        import time

        with tempfile.TemporaryDirectory() as tmp:
            tel_dir = Path(tmp)
            samples = [
                self._make_sample(10.0 + k * 0.1, 1, k * 0.1, k * 0.05, k * 0.1)
                for k in range(5)
            ]
            ibt_bytes = self.builder.build_ibt(samples, start_date=1735000000)
            target = tel_dir / 'delayed.ibt'
            meta = dict(
                sim=SIM_IRACING,
                created=time.time() - 5.0,
                ended=time.time() + 5.0,
                carId=169,
                trackId=163,
                iracingSessionId=123456,
                iracingSubSessionId=654321,
            )

            def write_later():
                time.sleep(0.15)
                target.write_bytes(ibt_bytes)

            writer = threading.Thread(target=write_later, daemon=True)
            writer.start()
            matched = find_matching_ibts(tel_dir, meta, stability_seconds=0.0, timeout=1.5)
            writer.join(timeout=2.0)
            self.assertEqual(matched, [target])

    def test_find_matching_ibts_scans_multiple_dirs_and_allows_timezone_skew(self):
        import time

        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            dir1 = Path(tmp1)
            dir2 = Path(tmp2)
            now = time.time()
            samples = [
                self._make_sample(20.0 + k * 0.1, 1, k * 0.1, k * 0.05, k * 0.1)
                for k in range(5)
            ]
            # Simulate 6-hour timezone skew in .ibt diskSubHeader.sessionStartDate
            ibt_bytes = self.builder.build_ibt(samples, start_date=int(now) + 6 * 3600)
            target = dir2 / 'onedrive_stint.ibt'
            target.write_bytes(ibt_bytes)
            meta = dict(
                sim=SIM_IRACING,
                created=now - 5.0,
                ended=now + 5.0,
                carId=169,
                trackId=163,
                iracingSessionId=123456,
                iracingSubSessionId=654321,
            )
            matched = find_matching_ibts([dir1, dir2], meta, stability_seconds=0.0, timeout=0.0)
            self.assertEqual(matched, [target])


if __name__ == '__main__':
    unittest.main()
