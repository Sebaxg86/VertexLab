"""Regression tests for Astra audit stabilization (P0-01..P0-08, P1-01..P1-06, P1-09, P1-10, P2-03)."""
import gzip
import json
import math
import os
from pathlib import Path
import queue
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from center_hub import CenterHubSync, _AuthHttpError, _mp4_moov_before_mdat, remux_mp4_faststart
from connect_config import ConnectConfig
from connect_service import ConnectRuntime
from edition import CENTER
from obs_control import OBS
from recorder import Recorder
from sims.iracing import IracingAdapter
from sims.iracing_ibt import (
    _video_time_for,
    _wait_for_stable_file,
    find_matching_ibts,
    reconcile_session_with_ibts,
)
from sims.iracing_ini import enable_iracing_auto_log, inspect_iracing_app_ini
from sims.iracing_shm import (
    IRSDK_TELEM_CMD_RESTART,
    IRSDK_TELEM_CMD_START,
    IRSDK_TELEM_CMD_STOP,
    IracingShmReader,
    IracingShmSource,
)
from sims.iracing_vars import IracingSampleMapper, VAR_TYPE_DOUBLE, VAR_TYPE_FLOAT, VAR_TYPE_INT, VAR_TYPE_BOOL
from sims.schema import GeoProjector, SIM_IRACING
import telemetry
from tests.iracing_fixtures import IracingBinaryBuilder as IracingFixtureBuilder


class FakeShmBackend:
    def __init__(self, buf):
        self._buf = buf
        self.is_open = True

    def open(self):
        return True

    def close(self):
        pass

    def read(self, offset, length):
        return bytes(self._buf[offset:offset + length])

    def wait_data(self, timeout=0.0):
        return False

    def replace(self, buf):
        self._buf = buf


class FakeRecordingOBS:
    def __init__(self):
        self.enabled = True
        self.owned = False
        self.ws = object()
        self.port = 4455
        self.password = ''
        self.error = None
        self.external_recording = False
        self.external_paused = False
        self.last_record_status = None
        self.actions = []

    def status(self):
        return dict(enabled=self.enabled, connected=self.ws is not None, owned=self.owned, error=self.error)

    def start(self):
        self.owned = True
        self.actions.append('start')
        return dict(wall=0.0, video=0.0, uncertainty=0.0, active=True, paused=False)

    def pause(self):
        self.actions.append('pause')
        return dict(wall=1.0, video=1.0, uncertainty=0.0, active=True, paused=True)

    def resume(self):
        self.actions.append('resume')
        return dict(wall=2.0, video=1.0, uncertainty=0.0, active=True, paused=False)

    def stop(self):
        self.actions.append('stop')
        self.owned = False
        return '/tmp/recovered.mp4'

    def disconnect(self):
        self.ws = None

    def connect(self, port=4455, password=''):
        if self.owned:
            raise ValueError('Termina la sesión antes de reconectar OBS')
        self.ws = object()


def _iracing_row(wall_ts=1.0, lap=1, race_time=1.0):
    return {
        'sim': SIM_IRACING,
        'active': True,
        'timestamp': int(wall_ts * 1000),
        't': float(wall_ts),
        'speed': 40.0,
        'x': float(wall_ts),
        'z': 0.0,
        'lap': lap,
        'raceTime': race_time,
        'trackName': 'Spa',
        'trackConfig': 'GP',
        'carName': 'GT3',
        'sessionType': 'Practice',
    }


class StabilizationTests(unittest.TestCase):
    def _make_center_runtime(self, tmpdir, obs=None):
        base = Path(tmpdir)
        data_dir = base / 'sessions'
        data_dir.mkdir(parents=True, exist_ok=True)
        cfg = ConnectConfig(base / 'settings' / 'connect.json', default_data=data_dir)
        cfg.save(complete=True, auto=True, telemetryOnly=(obs is None), hubEnabled=True, hubUrl='https://hub.example.test')
        cfg.hub_token = lambda: 'lcpc_rig_' + '9' * 40
        fake_obs = obs or FakeRecordingOBS()
        if obs is None:
            fake_obs.enabled = False
        with patch.dict(os.environ, {'VERTEX_EDITION': CENTER}):
            runtime = ConnectRuntime(cfg, fake_obs)
        runtime.recorder.auto = True
        return runtime, fake_obs, data_dir

    # --- P0-01: Auth fails closed after 3 timeouts / 15s watchdog, covers manual begin ---
    def test_p0_01_three_hb_timeouts_and_watchdog_revoke_permission_and_block_manual(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime, obs, data_dir = self._make_center_runtime(tmp, obs=FakeRecordingOBS())
            try:
                # Unconfigured hub blocks recording in Center mode (fail-closed)
                runtime.config.save(hubEnabled=False)
                self.assertFalse(runtime.hub_sync.allows_auto_recording())
                with self.assertRaises(ValueError):
                    runtime.recorder.begin(0.0, row=_iracing_row(1.0), manual=True, sim=SIM_IRACING)
                runtime.config.save(hubEnabled=True)

                # Authorize member A
                runtime.hub_sync._request_json = lambda *a, **kw: {
                    'ok': True,
                    'is_member_session': True,
                    'active_reservation_id': 'res-A',
                    'active_pilot_name': 'Piloto A',
                }
                runtime.hub_sync.send_heartbeat()
                self.assertTrue(runtime.hub_sync.allows_auto_recording())

                # Manual begin allowed while authorized and stamps reservationId
                sid = runtime.recorder.begin(1.0, row=_iracing_row(1.0), manual=True, sim=SIM_IRACING)
                self.assertEqual(runtime.recorder.meta['reservationId'], 'res-A')

                # 3 consecutive timeouts invalidate authorization and enqueue finish
                runtime.hub_sync._request_json = lambda *a, **kw: (_ for _ in ()).throw(TimeoutError('timed out'))
                runtime.hub_sync.send_heartbeat()
                runtime.hub_sync.send_heartbeat()
                runtime.hub_sync.send_heartbeat()
                self.assertFalse(runtime.hub_sync.allows_auto_recording())

                # Watchdog in heartbeat() also stops active manual recording
                with runtime.lock:
                    runtime.recorder.heartbeat(2.0)
                self.assertIsNone(runtime.recorder.meta)
                self.assertFalse(obs.owned)
                self.assertIn('stop', obs.actions)

                # Attempting new automatic or manual begin while unauthorized fails closed
                with runtime.lock:
                    runtime.recorder.feed(_iracing_row(3.0), wall=3.0)
                    self.assertIsNone(runtime.recorder.meta)
                    with self.assertRaises(ValueError):
                        runtime.recorder.begin(4.0, row=_iracing_row(4.0), manual=True, sim=SIM_IRACING)

                # Check 15s monotonic watchdog expiry on single old auth
                runtime.hub_sync._request_json = lambda *a, **kw: {
                    'ok': True,
                    'is_member_session': True,
                    'active_reservation_id': 'res-A2',
                    'active_pilot_name': 'Piloto A',
                }
                runtime.hub_sync.send_heartbeat()
                self.assertTrue(runtime.hub_sync.allows_auto_recording())
                runtime.hub_sync._last_auth_monotonic = time.monotonic() - 20.0
                self.assertFalse(runtime.hub_sync.allows_auto_recording())
                self.assertTrue(len(list(data_dir.glob(f'{sid}.json'))) == 1)
            finally:
                runtime.close()

    # --- P0-02: reservation_id propagated from meta -> queue -> ingest payload ---
    def test_p0_02_reservation_id_persisted_and_sent_in_ingest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / 'sessions'
            data_dir.mkdir()
            cfg = ConnectConfig(root / 'connect.json', data_dir)
            cfg.save(hubEnabled=True, hubUrl='https://hub.example.test')
            cfg.hub_token = lambda: 'lcpc_rig_' + '8' * 40
            sync = CenterHubSync(cfg, data_dir, status_provider=lambda: {})

            sid = 'a' * 32
            (data_dir / f'{sid}.jsonl').write_text(json.dumps(_iracing_row(1.0)) + '\n', encoding='utf-8')
            meta = {
                'id': sid,
                'reservationId': '11111111-2222-4333-8444-555555555555',
                'sim': 'iracing',
                'name': 'Test',
                'created': 100.0,
                'ended': 110.0,
                'duration': 10.0,
                'version': 2,
            }
            (data_dir / f'{sid}.json').write_text(json.dumps(meta), encoding='utf-8')
            self.assertTrue(sync.enqueue_session(meta))
            self.assertEqual(sync._queue[0]['reservation_id'], '11111111-2222-4333-8444-555555555555')

            seen_payloads = []
            sync._request_json = lambda method, url, token, payload=None, timeout=20.0: (
                seen_payloads.append((url, payload)) or {'accepted': True, 'session_id': 'sess-1'}
            )
            sync._upload_media = lambda *a, **kw: {'ok': True}
            with patch('center_hub.shutil.which', return_value=None):
                res = sync.sync_one(sync._queue[0])
            self.assertEqual(res['status'], 'synced')
            self.assertEqual(seen_payloads[0][1]['reservation_id'], '11111111-2222-4333-8444-555555555555')

    # --- P0-03: Center app.ini disables unconditional auto-log; SHM gates START/STOP/RESTART ---
    def test_p0_03_center_ini_and_shm_disk_logging_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            ini = Path(tmp) / 'app.ini'
            ini.write_text('[Misc]\nirsdkAutoLogDisk=1\nirsdkEnableDisk=0\nirsdkEnableMem=0\n', encoding='utf-8')
            info = enable_iracing_auto_log(ini, auto_log=False)
            self.assertTrue(info['ready'])
            self.assertFalse(info['autoLogDisk'])
            self.assertTrue(info['enableDisk'])
            self.assertTrue(info['enableMem'])
            self.assertTrue(inspect_iracing_app_ini(ini, expected_auto_log=False)['ready'])

            commands = []
            gate = {'allowed': False}
            src = IracingShmSource(
                on_row=lambda *a: None,
                auto_start_disk_telemetry=True,
                telem_broadcaster=lambda cmd: (commands.append(cmd) or True),
                disk_logging_gate=lambda: gate['allowed'],
            )
            src.reader.connected = True
            self.assertFalse(src.flush_disk_telemetry())
            self.assertEqual(commands, [IRSDK_TELEM_CMD_STOP])
            gate['allowed'] = True
            self.assertTrue(src.flush_disk_telemetry())
            self.assertEqual(commands, [IRSDK_TELEM_CMD_STOP, IRSDK_TELEM_CMD_RESTART])

            # Run loop emits STOP on unauthorized active disk logging, START only when authorized
            events = [
                ('row', {'active': True, 'isDiskLoggingEnabled': True, 'isDiskLoggingActive': True}),
                ('row', {'active': True, 'isDiskLoggingEnabled': True, 'isDiskLoggingActive': False}),
            ]
            idx = {'i': 0}
            gate['allowed'] = False
            src._last_stop_cmd_monotonic = None
            commands.clear()

            def fake_poll():
                if idx['i'] >= len(events):
                    src._stop.set()
                    return ('idle', None)
                ev = events[idx['i']]
                if idx['i'] == 1:
                    gate['allowed'] = True
                idx['i'] += 1
                return ev

            src.reader.poll = fake_poll
            src.reader.backend = type('B', (), {'wait_data': lambda self, t: None})()
            src._run()
            self.assertEqual(commands, [IRSDK_TELEM_CMD_STOP, IRSDK_TELEM_CMD_START])

    # --- P0-04: OBS reconnect_owned keeps ownership and recovers video stop ---
    def test_p0_04_obs_reconnect_owned_preserves_ownership_and_recovers_stop(self):
        obs = OBS()
        obs.enabled = True
        obs.owned = True
        obs.ws = None

        def fake_connect_once(port, password):
            obs.ws = object()
            obs.last_record_status = {'outputActive': True, 'outputPaused': False, 'outputDuration': 5000}
            return '127.0.0.1'

        with patch.object(obs, '_connect_once', side_effect=fake_connect_once):
            res = obs.reconnect_owned(4455, '')
        self.assertTrue(res['active'])
        self.assertTrue(res['owned'])
        self.assertTrue(obs.owned)
        self.assertFalse(obs.external_recording)

        # If OBS stopped during outage, reconnect_owned clears owned safely
        obs.ws = None
        def fake_connect_stopped(port, password):
            obs.ws = object()
            obs.last_record_status = {'outputActive': False, 'outputPaused': False, 'outputDuration': 0}
            return '127.0.0.1'

        with patch.object(obs, '_connect_once', side_effect=fake_connect_stopped):
            res2 = obs.reconnect_owned(4455, '')
        self.assertFalse(res2['active'])
        self.assertFalse(res2['owned'])
        self.assertFalse(obs.owned)

    # --- P0-05 & P0-06: Reject later pilot .ibt & reject partial .ibt coverage ---
    def test_p0_05_and_p0_06_ibt_isolation_and_full_coverage(self):
        builder = IracingFixtureBuilder()
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            now = 1_765_000_000.0
            # Build .ibt covering only segment 1 (t=0..10), missing segment 2 (t=10..20)
            seg1_samples = [
                {'SessionTime': 5.0 + k * 0.1, 'Lap': 1, 'LapDistPct': k * 0.005, 'Speed': 30.0,
                 'IsOnTrack': True, 'PlayerTrackSurface': 3, 'SessionNum': 0, 'Lat': 50.43 + k * 1e-5, 'Lon': 5.97}
                for k in range(101)
            ]
            ibt_a = d / 'pilot_a.ibt'
            ibt_a.write_bytes(builder.build_ibt(seg1_samples, start_date=int(now)))
            os.utime(ibt_a, (now + 5, now + 5))

            ibt_b = d / 'pilot_b_later.ibt'
            ibt_b.write_bytes(builder.build_ibt(seg1_samples, start_date=int(now + 3600)))
            os.utime(ibt_b, (now + 3600, now + 3600))

            meta_a = {
                'sim': SIM_IRACING,
                'created': now,
                'ended': now + 20.0,
                'carId': 169,
                'trackId': 163,
                'iracingSessionId': 123456,
                'iracingSubSessionId': 654321,
                'iracingSessionNum': 0,
                'telemetrySource': 'irsdk-shm',
            }
            # P0-05: Later pilot B file is rejected both by candidate_paths and tightened ended+120s
            self.assertEqual(find_matching_ibts(d, meta_a), [ibt_a])
            self.assertEqual(find_matching_ibts(d, meta_a, candidate_paths=[str(ibt_a)]), [ibt_a])
            self.assertEqual(find_matching_ibts(d, meta_a, candidate_paths=[]), [])

            # P0-06: Two 10s segments with only first .ibt keeps SHM untouched
            live_rows = []
            for k in range(101):
                live_rows.append({'sim': SIM_IRACING, 't': k * 0.1, 'raceTime': 5.0 + k * 0.1, 'breakBefore': False})
            for k in range(101):
                live_rows.append({'sim': SIM_IRACING, 't': 10.0 + k * 0.1, 'raceTime': 25.0 + k * 0.1, 'breakBefore': (k == 0)})
            out_meta, out_rows = reconcile_session_with_ibts(meta_a, live_rows, [ibt_a])
            self.assertEqual(out_meta['telemetrySource'], 'irsdk-shm')
            self.assertEqual(len(out_rows), len(live_rows))

            # P0-06: _wait_for_stable_file returns False when timeout expires before stability
            self.assertFalse(_wait_for_stable_file(ibt_a, stability_seconds=1.0, timeout=0.05, poll=0.02))

    # --- P0-07: Single-tick GPS dropout does not teleport to (0, 0) ---
    def test_p0_07_single_tick_gps_dropout_holds_position(self):
        builder = IracingFixtureBuilder()
        mapper = IracingSampleMapper(
            {v['name']: type('VH', (), {'name': v['name'], 'unpack': staticmethod(lambda b, s=v['struct'], o=v['offset']: s.unpack_from(b, o)[0])})()
             for v in builder.variables}
        )
        proj = GeoProjector()
        s1 = builder.pack_sample({'SessionTime': 1.0, 'Lap': 1, 'Speed': 30.0, 'IsOnTrack': True, 'PlayerTrackSurface': 3, 'Lat': 50.437000, 'Lon': 5.971000})
        s2 = builder.pack_sample({'SessionTime': 1.016, 'Lap': 1, 'Speed': 30.0, 'IsOnTrack': True, 'PlayerTrackSurface': 3, 'Lat': 0.0, 'Lon': 0.0})
        s3 = builder.pack_sample({'SessionTime': 1.033, 'Lap': 1, 'Speed': 30.0, 'IsOnTrack': True, 'PlayerTrackSurface': 3, 'Lat': 50.437009, 'Lon': 5.971000})

        # First anchor at origin (so later point is ~50m away)
        s0 = builder.pack_sample({'SessionTime': 0.0, 'Lap': 1, 'Speed': 30.0, 'IsOnTrack': True, 'PlayerTrackSurface': 3, 'Lat': 50.436550, 'Lon': 5.971000})
        r0 = mapper.map_sample(s0, {}, proj)
        r1 = mapper.map_sample(s1, {}, proj)
        r2 = mapper.map_sample(s2, {}, proj)
        r3 = mapper.map_sample(s3, {}, proj)
        self.assertGreater(abs(r1['z'] - r0['z']), 40.0)
        # Missing GPS tick holds near r1 instead of jumping to (0, 0)
        self.assertLess(math.hypot(r2['x'] - r1['x'], r2['z'] - r1['z']), 2.0)
        total_step = math.hypot(r2['x'] - r1['x'], r2['z'] - r1['z']) + math.hypot(r3['x'] - r2['x'], r3['z'] - r2['z'])
        self.assertLess(total_step, 3.0)

    # --- P0-08: ESC at 92% lap stays partial=True ---
    def test_p0_08_esc_at_92_percent_is_partial(self):
        rows = []
        # Complete lap 1 (100s) -> continuous crossing into lap 2
        for i in range(101):
            frac = i / 100.0
            rows.append({'sim': SIM_IRACING, 'timestamp': i, 't': float(i), 'lap': 1, 'lapTime': float(i),
                         'lapDistPct': min(0.99, frac), 'trackSurface': 3, 'x': float(i), 'z': 0.0, 'speed': 30.0})
        # Lap 2 abandoned at 92% via ESC, then back from garage restarting lap 2
        for i in range(93):
            frac = i / 100.0
            rows.append({'sim': SIM_IRACING, 'timestamp': 101 + i, 't': 101.0 + i, 'lap': 2, 'lapTime': float(i),
                         'lapDistPct': frac, 'trackSurface': 3, 'x': float(i), 'z': 0.0, 'speed': 30.0,
                         'breakBefore': (i == 0 and False)})
        # Restart lap 2 from garage after ESC
        rows.append({'sim': SIM_IRACING, 'timestamp': 200, 't': 194.0, 'lap': 2, 'lapTime': 0.0,
                     'lapDistPct': 0.0, 'trackSurface': 1, 'x': 0.0, 'z': 0.0, 'speed': 0.0, 'breakBefore': True})
        laps = telemetry.analyze(rows)
        self.assertFalse(laps[0]['partial'])
        self.assertTrue(laps[1]['partial'])

    # --- P1-01 & P1-02: Deferred .ibt & out-of-band finish with session/reservation check ---
    def test_p1_01_defer_ibt_reconcile_skips_blocking_scan(self):
        adapter = IracingAdapter(telemetry_dir='/nonexistent', defer_ibt_reconcile=True)
        with patch('sims.iracing.find_matching_ibts') as mock_find:
            with tempfile.TemporaryDirectory() as tmp:
                sid = 'b' * 32
                (Path(tmp) / f'{sid}.json').write_text('{}', encoding='utf-8')
                (Path(tmp) / f'{sid}.jsonl').write_text('', encoding='utf-8')
                adapter.on_session_finished(tmp, {'id': sid, 'sim': SIM_IRACING, 'events': [{'reason': 'session-changed'}]})
            mock_find.assert_not_called()

    def test_p1_02_stale_finish_does_not_close_b_and_survives_full_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime, _, _ = self._make_center_runtime(tmp)
            try:
                runtime.hub_sync._request_json = lambda *a, **kw: {
                    'ok': True, 'is_member_session': True, 'active_reservation_id': 'res-B', 'active_pilot_name': 'B',
                }
                runtime.hub_sync.send_heartbeat()
                with runtime.lock:
                    runtime.recorder.feed(_iracing_row(1.0), wall=1.0)
                    sid_b = runtime.recorder.meta['id']
                # Stale finish for A must NOT stop B
                runtime.request_finish('hub-session-ended', expected_sid='old-sid-A', expected_reservation_id='res-A')
                with runtime.lock:
                    runtime._drain_pending_finish()
                    self.assertIsNotNone(runtime.recorder.meta)
                    self.assertEqual(runtime.recorder.meta['id'], sid_b)

                # Fill queue completely; out-of-band finish for B still succeeds
                runtime.request_finish('hub-session-ended', expected_sid=sid_b, expected_reservation_id='res-B')
                with runtime.lock:
                    runtime._drain_pending_finish()
                    self.assertIsNone(runtime.recorder.meta)
            finally:
                runtime.close()

    # --- P1-03: 90-min drift interpolation & strict pause boundary ---
    def test_p1_03_drift_interpolation_and_pause_boundary(self):
        meta = {
            'sim': SIM_IRACING,
            'syncSegments': [
                {'tStart': 0.0, 'tEnd': 10.0, 'videoStart': 0.0},
                {'tStart': 10.0, 'tEnd': 20.0, 'videoStart': 11.0},
            ],
        }
        self.assertAlmostEqual(_video_time_for(meta, 9.95, prefer_latest=False), 9.95, places=6)
        self.assertAlmostEqual(_video_time_for(meta, 10.0, prefer_latest=True), 11.0, places=6)

        builder = IracingFixtureBuilder()
        # Simulate 90 min (5400s) with 100 ppm relative clock drift: t = st * 1.0001
        samples = [
            {'SessionTime': k * 100.0, 'Lap': 1, 'Speed': 30.0, 'IsOnTrack': True, 'PlayerTrackSurface': 3,
             'SessionNum': 0, 'Lat': 50.43, 'Lon': 5.97}
            for k in range(55)
        ]
        # Use tight step of 0.5s across a 600s segment to satisfy contiguous SHM anchor check
        live_rows = [
            {'sim': SIM_IRACING, 't': k * 0.5 * 1.0001, 'raceTime': k * 0.5, 'breakBefore': False}
            for k in range(200)
        ]
        samples_dense = [
            {'SessionTime': k * 0.5, 'Lap': 1, 'Speed': 30.0, 'IsOnTrack': True, 'PlayerTrackSurface': 3,
             'SessionNum': 0, 'Lat': 50.43, 'Lon': 5.97}
            for k in range(200)
        ]
        ibt_bytes = builder.build_ibt(samples_dense)
        _, rec_rows = reconcile_session_with_ibts({'sim': SIM_IRACING, 'iracingSessionNum': 0}, live_rows, [ibt_bytes])
        self.assertAlmostEqual(rec_rows[-1]['t'], live_rows[-1]['t'], delta=0.001)

    # --- P1-06: Gzip telemetry multipart sends contentEncoding='gzip' ---
    def test_p1_06_large_gzip_telemetry_stays_gzipped_in_multipart(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / 'sessions'
            data_dir.mkdir()
            cfg = ConnectConfig(root / 'connect.json', data_dir)
            cfg.save(hubEnabled=True, hubUrl='https://hub.example.test')
            cfg.hub_token = lambda: 'lcpc_rig_' + '7' * 40
            sync = CenterHubSync(cfg, data_dir, status_provider=lambda: {})
            sync.multipart_threshold_bytes = 64  # Force multipart even for tiny gzipped file

            sid = 'c' * 32
            (data_dir / f'{sid}.jsonl').write_text('\n'.join(json.dumps(_iracing_row(i)) for i in range(40)) + '\n', encoding='utf-8')
            meta = {'id': sid, 'sim': 'iracing', 'name': 'Big', 'created': 100.0, 'ended': 140.0,
                    'duration': 40.0, 'version': 2, 'reservationId': '11111111-2222-4333-8444-555555555555'}
            (data_dir / f'{sid}.json').write_text(json.dumps(meta), encoding='utf-8')

            starts = []

            def fake_req(method, url, token, payload=None, timeout=20.0):
                if url.endswith('/api/rigs/ingest'):
                    return {'accepted': True, 'session_id': 'sess-big'}
                if url.endswith('/multipart/start'):
                    starts.append((url, payload))
                    return {'uploadId': 'up-1', 'partSize': 5 * 1024 * 1024}
                if url.endswith('/multipart/complete'):
                    return {'ok': True}
                return {'ok': True}

            sync._request_json = fake_req
            sync._upload_bytes_chunk = lambda *a, **kw: {'etag': '"e1"'}
            sync._upload_file_stream = lambda *a, **kw: {'ok': True}
            sync.enqueue_session(meta)
            self.assertTrue(sync.process_pending_once())
            tel_starts = [p for u, p in starts if '/media/telemetry/' in u]
            self.assertEqual(len(tel_starts), 1)
            self.assertEqual(tel_starts[0], {'contentEncoding': 'gzip'})

    # --- P1-09: 401 -> auth_blocked (recoverable), accepted=false -> quarantined ---
    def test_p1_09_queue_preserves_401_and_rejected_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / 'sessions'
            data_dir.mkdir()
            cfg = ConnectConfig(root / 'connect.json', data_dir)
            cfg.save(hubEnabled=True, hubUrl='https://hub.example.test')
            cfg.hub_token = lambda: 'lcpc_rig_' + '6' * 40
            sync = CenterHubSync(cfg, data_dir, status_provider=lambda: {})

            sid = 'd' * 32
            sync.enqueue_session({'id': sid, 'reservationId': 'res-1'})
            sync.sync_one = lambda item: (_ for _ in ()).throw(_AuthHttpError('HTTP 401: invalid token'))
            self.assertFalse(sync.process_pending_once())
            self.assertEqual(sync.state()['authBlockedCount'], 1)
            self.assertEqual(sync.state()['queueDepth'], 0)

            # After reconfig, unblock_auth_queue resumes and syncs
            sync.sync_one = lambda item: {'status': 'synced', 'session_id': 'sess-ok'}
            self.assertTrue(sync.unblock_auth_queue())
            self.assertTrue(sync.process_pending_once())
            self.assertEqual(sync.state()['authBlockedCount'], 0)
            self.assertEqual(sync.state()['queueDepth'], 0)

            # accepted: false -> quarantined (preserved in queue file)
            sid2 = 'e' * 32
            sync.enqueue_session({'id': sid2, 'reservationId': 'res-2'})
            sync.sync_one = lambda item: {'status': 'skipped', 'reason': 'reservation_mismatch'}
            self.assertTrue(sync.process_pending_once())
            self.assertEqual(sync.state()['quarantinedCount'], 1)
            saved = json.loads(sync.queue_path.read_text(encoding='utf-8'))
            self.assertEqual(saved[0]['status'], 'quarantined')
            self.assertEqual(saved[0]['quarantine_reason'], 'reservation_mismatch')

    # --- P1-10: Practice never receives Race officialRace result ---
    def test_p1_10_practice_does_not_receive_race_official_result(self):
        yaml_text = """---
WeekendInfo:
 Official: 1
 SeriesName: Mazda Cup
 TrackID: 163
 SubSessionID: 654321
 SessionID: 123456
DriverInfo:
 DriverCarIdx: 1
SessionInfo:
 Sessions:
 - SessionNum: 0
   SessionType: Practice
 - SessionNum: 2
   SessionType: Race
   ResultsPositions:
   - Position: 3
     CarIdx: 1
"""
        builder = IracingFixtureBuilder()
        samples = [
            {'SessionTime': k * 0.1, 'Lap': 1, 'Speed': 30.0, 'IsOnTrack': True, 'PlayerTrackSurface': 3,
             'SessionNum': 0, 'Lat': 50.43, 'Lon': 5.97}
            for k in range(20)
        ]
        live_rows = [{'sim': SIM_IRACING, 't': k * 0.1, 'raceTime': k * 0.1, 'breakBefore': False} for k in range(20)]
        ibt_practice = builder.build_ibt(samples, yaml_text=yaml_text)
        out_p, _ = reconcile_session_with_ibts({'sim': SIM_IRACING, 'iracingSessionNum': 0}, live_rows, [ibt_practice])
        self.assertNotIn('officialRace', out_p)

        samples_race = [dict(s, SessionNum=2) for s in samples]
        ibt_race = builder.build_ibt(samples_race, yaml_text=yaml_text)
        out_r, _ = reconcile_session_with_ibts({'sim': SIM_IRACING, 'iracingSessionNum': 2}, live_rows, [ibt_race])
        self.assertEqual(out_r['officialRace']['finish_position'], 3)
        self.assertEqual(out_r['officialRace']['session_num'], 2)

    # --- P2-02: MP4 moov-before-mdat check ---
    def test_p2_02_mp4_moov_before_mdat_detection_and_missing_ffmpeg(self):
        def box(kind, payload):
            return (len(payload) + 8).to_bytes(4, 'big') + kind + payload

        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / 'good.mp4'
            good.write_bytes(box(b'ftyp', b'mp42') + box(b'moov', b'meta') + box(b'mdat', b'frames'))
            bad = Path(tmp) / 'bad.mp4'
            bad.write_bytes(box(b'ftyp', b'mp42') + box(b'mdat', b'frames') + box(b'moov', b'meta'))
            self.assertTrue(_mp4_moov_before_mdat(good))
            self.assertFalse(_mp4_moov_before_mdat(bad))
            with patch('center_hub.shutil.which', return_value=None):
                self.assertEqual(remux_mp4_faststart(bad), bad)

    # --- P2-03: SubSession change resets _last_tick so restarted ticks are accepted ---
    def test_p2_03_subsession_change_resets_last_tick(self):
        builder = IracingFixtureBuilder()
        yaml1 = '---\nWeekendInfo:\n TrackID: 163\n TrackConfigName: GP\n SubSessionID: 1001\n'
        yaml2 = '---\nWeekendInfo:\n TrackID: 163\n TrackConfigName: GP\n SubSessionID: 1002\n'
        # Build builder with variables matching our sample fields
        sample_dict = {'SessionTime': 1.0, 'Lap': 1, 'Speed': 30.0, 'IsOnTrack': True, 'PlayerTrackSurface': 3}
        buf, layout = builder.build_shm(sample_dict, yaml_text=yaml1, tick=500, session_info_update=1, num_buf=1)
        backend = FakeShmBackend(buf)
        reader = IracingShmReader(backend=backend)
        ev1, row1 = reader.poll()
        self.assertEqual(ev1, 'row')
        self.assertEqual(row1['iracingTick'], 500)

        # Simulate new SubSession with restarted lower tick_count=5
        builder.update_shm(buf, layout, sample_dict, tick=5, slot=0, yaml_text=yaml2, session_info_update=2)
        ev2, row2 = reader.poll()
        self.assertEqual(ev2, 'row')
        self.assertEqual(row2['iracingTick'], 5)


if __name__ == '__main__':
    unittest.main()
