import json
import math
from pathlib import Path
import struct
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from connect_config import ConnectConfig
from connect_service import ConnectRuntime
from game_presence import GamePresence
from recorder import Recorder
from server import Runtime
from sims.iracing import IracingAdapter
from sims.iracing_shm import (
    BytesIracingMemory,
    IRSDK_TELEM_CMD_RESTART,
    IRSDK_TELEM_CMD_START,
    IracingShmReader,
    IracingShmSource,
)
from sims.schema import SIM_FH6, SIM_IRACING, TRACK_SURFACE_ON_TRACK
from test_connect import CompanionOBS
from test_racelab import FakeOBS, packet as fh6_packet
from tests.iracing_fixtures import DEFAULT_YAML, IracingBinaryBuilder, circular_track_lat_lon


class IracingShmAndLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.builder = IracingBinaryBuilder()

    def _sample(self, st, on_track=True, session_num=0, lap=1, speed=40.0, replay=False, pct=0.1, angle=0.5):
        lat, lon = circular_track_lat_lon(angle)
        return {
            'SessionTime': st,
            'SessionNum': session_num,
            'Lap': lap,
            'LapCurrentLapTime': max(0.0, st - 10.0),
            'LapDist': pct * 942.0,
            'LapDistPct': pct,
            'Speed': speed,
            'RPM': 6500.0 if on_track else 0.0,
            'Gear': 3 if speed > 1 else 0,
            'Throttle': 0.7 if speed > 1 else 0.0,
            'Brake': 0.0,
            'Clutch': 1.0,
            'SteeringWheelAngle': 0.0,
            'SteeringWheelAngleMax': math.radians(540.0),
            'Lat': lat,
            'Lon': lon,
            'Alt': 400.0,
            'LatAccel': 0.0,
            'LongAccel': 0.0,
            'VertAccel': 0.0,
            'LFtempCM': 80.0,
            'RFtempCM': 80.0,
            'LRtempCM': 80.0,
            'RRtempCM': 80.0,
            'PlayerTrackSurface': TRACK_SURFACE_ON_TRACK if on_track else -1,
            'PlayerCarPosition': 0,  # Solo practice / test drive -> position is 0
            'PlayerCarMyIncidentCount': 0,
            'IsOnTrack': on_track,
            'IsReplayPlaying': replay,
            'OnPitRoad': False,
        }

    def test_shm_reader_detects_tear_reloads_yaml_and_signals_disconnect(self):
        # Unavailable memory stays cleanly idle
        offline = BytesIracingMemory(available=False)
        reader = IracingShmReader(backend=offline)
        self.assertEqual(reader.poll(), ('idle', None))
        self.assertFalse(reader.connected)

        # Build live shared memory with tear injection on the very first buffer read
        buf, layout = self.builder.build_shm(self._sample(10.0), tick=10)
        tear_once = {'done': False}

        def inject_tear(offset, length, raw_buf):
            if not tear_once['done'] and offset == layout['buf0_offset']:
                tear_once['done'] = True
                # Simulate iRacing advancing tickCount mid-read on slot 0
                struct.pack_into('<i', raw_buf, 48, 11)

        backend = BytesIracingMemory(buf, available=True, on_read=inject_tear)
        reader = IracingShmReader(backend=backend)
        event, row = reader.poll()
        self.assertEqual(event, 'row')
        self.assertEqual(row['iracingTick'], 11)  # Retried and captured consistent tick 11
        self.assertEqual(row['carName'], 'Porsche 911 GT3 R (992)')
        self.assertEqual(row['trackName'], 'Circuit de Spa-Francorchamps')

        # Duplicate tick returns idle
        self.assertEqual(reader.poll(), ('idle', None))

        # Updating sessionInfoUpdate reloads YAML (e.g., car changed)
        new_yaml = DEFAULT_YAML.replace('Porsche 911 GT3 R (992)', 'Ferrari 296 GT3').replace('CarID: 169', 'CarID: 173')
        self.builder.update_shm(
            backend.buffer, layout, self._sample(11.0), tick=12, slot=1,
            yaml_text=new_yaml, session_info_update=2,
        )
        event, row = reader.poll()
        self.assertEqual(event, 'row')
        self.assertEqual(row['carId'], 173)
        self.assertEqual(row['carName'], 'Ferrari 296 GT3')

        # Status = 0 transitions to disconnected cleanly
        self.builder.update_shm(backend.buffer, layout, self._sample(12.0), tick=13, status=0)
        event, row = reader.poll()
        self.assertEqual(event, 'disconnected')
        self.assertIsNone(row)
        self.assertFalse(reader.connected)

    def test_iracing_stint_lifecycle_no_menu_dead_time_pause_in_garage_split_on_qualy_and_reconcile(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / 'sessions'
            tel_dir = root / 'iracing-telemetry'
            replay_dir = root / 'iracing-replay'
            tel_dir.mkdir()
            replay_dir.mkdir()

            # Pre-existing replay must be ignored
            (replay_dir / 'old.rpy').write_bytes(b'old-replay')

            adapter = IracingAdapter(
                telemetry_dir=tel_dir,
                replay_dir=replay_dir,
                reconcile_ibt=True,
                ibt_stability_seconds=0.0,
                ibt_wait_timeout=0.0,
                replay_stability_seconds=0.0,
                replay_wait_timeout=0.0,
            )
            obs = FakeOBS()
            rec = Recorder(data_dir, obs, adapters={SIM_IRACING: adapter})

            buf, layout = self.builder.build_shm(self._sample(5.0, on_track=False), tick=1)
            backend = BytesIracingMemory(buf)
            reader = IracingShmReader(backend=backend)

            # 1. In lobby before clicking Test -> NEVER starts recording or OBS
            _, row = reader.poll()
            rec.feed(row, wall=100.0)
            self.assertIsNone(rec.meta)
            self.assertEqual(obs.calls, [])

            # 2. User clicks Test (stationary on pit stall / grid, racePosition=0) -> starts Stint 1 + OBS!
            self.builder.update_shm(backend.buffer, layout, self._sample(10.0, on_track=True, speed=0.0), tick=2)
            _, row = reader.poll()
            rec.feed(row, wall=105.0)
            self.assertIsNotNone(rec.meta)
            stint1_id = rec.meta['id']
            self.assertEqual(rec.meta['sim'], SIM_IRACING)
            self.assertEqual(rec.meta['sessionType'], 'Practice')
            self.assertEqual(obs.calls, ['start'])

            # Drives in Practice
            self.builder.update_shm(backend.buffer, layout, self._sample(11.0, on_track=True, speed=45.0, pct=0.15, angle=0.8), tick=3)
            _, row = reader.poll()
            rec.feed(row, wall=106.0)

            # Brief 50ms tow/reset inactive glitch must NOT slam OBS.pause()/resume()
            self.builder.update_shm(backend.buffer, layout, self._sample(11.05, on_track=False), tick=4)
            _, row = reader.poll()
            rec.feed(row, wall=106.05)
            self.assertEqual(rec.mode, 'recording')
            self.assertEqual(obs.calls, ['start'])
            self.builder.update_shm(backend.buffer, layout, self._sample(11.10, on_track=True, speed=46.0, pct=0.16, angle=0.82), tick=5)
            _, row = reader.poll()
            rec.feed(row, wall=106.10)
            self.assertEqual(obs.calls, ['start'])

            # 3. Hits ESC / Garage (or watches replay) for 300s -> PAUSES OBS after 1s debounce, does NOT close stint!
            self.builder.update_shm(backend.buffer, layout, self._sample(12.0, on_track=False), tick=6)
            _, row = reader.poll()
            rec.feed(row, wall=107.0)
            self.builder.update_shm(backend.buffer, layout, self._sample(312.0, on_track=True, replay=True), tick=7)
            _, row = reader.poll()
            rec.feed(row, wall=407.0)
            self.assertIsNotNone(rec.meta)
            self.assertEqual(rec.meta['id'], stint1_id)
            self.assertEqual(rec.mode, 'paused')
            self.assertEqual(obs.calls, ['start', 'pause'])

            # 4. Clicks Test again in same Practice session -> resumes same Stint 1 seamlessly
            obs.wall, obs.duration = 410.0, 2.0
            self.builder.update_shm(backend.buffer, layout, self._sample(315.0, on_track=True, speed=48.0, pct=0.25, angle=1.2), tick=8)
            _, row = reader.poll()
            rec.feed(row, wall=410.0)
            self.assertEqual(rec.meta['id'], stint1_id)
            self.assertEqual(rec.mode, 'recording')
            self.assertEqual(obs.calls, ['start', 'pause', 'resume'])

            # Drop an .ibt and a new .rpy file before transitioning Practice -> Qualify
            ibt_samples = [
                self._sample(10.0, on_track=True, speed=0.0, pct=0.1, angle=0.5),
                self._sample(10.5, on_track=True, speed=25.0, pct=0.12, angle=0.65),
                self._sample(11.0, on_track=True, speed=45.0, pct=0.15, angle=0.8),
                self._sample(315.0, on_track=True, speed=48.0, pct=0.25, angle=1.2),
            ]
            (tel_dir / 'practice.ibt').write_bytes(self.builder.build_ibt(ibt_samples))
            (replay_dir / 'coach-stint1.rpy').write_bytes(b'new-replay-bytes')

            # 5. Server moves to Qualify lobby (sessionNum=1, IsOnTrack=False):
            #    closes Stint 1 (reconciles .ibt + attaches .rpy!) and does NOT open Stint 2 while in lobby!
            self.builder.update_shm(backend.buffer, layout, self._sample(400.0, on_track=False, session_num=1), tick=9)
            _, row = reader.poll()
            rec.feed(row, wall=495.0)
            self.assertIsNone(rec.meta)
            self.assertEqual(obs.calls, ['start', 'pause', 'resume', 'stop'])

            stint1_meta = json.loads((data_dir / f'{stint1_id}.json').read_text(encoding='utf-8'))
            self.assertEqual(stint1_meta['telemetrySource'], 'ibt')
            self.assertEqual([r['name'] for r in stint1_meta['replays']], ['coach-stint1.rpy'])
            stint1_rows = [json.loads(line) for line in (data_dir / f'{stint1_id}.jsonl').read_text().splitlines()]
            self.assertEqual(len(stint1_rows), 4)

            # 6. Driver clicks Qualify (IsOnTrack=True, sessionNum=1) -> opens Stint 2!
            self.builder.update_shm(backend.buffer, layout, self._sample(410.0, on_track=True, session_num=1, speed=50.0), tick=10)
            _, row = reader.poll()
            rec.feed(row, wall=505.0)
            self.assertIsNotNone(rec.meta)
            stint2_id = rec.meta['id']
            self.assertNotEqual(stint2_id, stint1_id)
            self.assertEqual(rec.meta['sessionType'], 'Lone Qualify')

            # 7. Sim disconnects -> closes Stint 2 cleanly
            rec.on_sim_disconnect(SIM_IRACING, wall=510.0)
            self.assertIsNone(rec.meta)
            stint2_meta = json.loads((data_dir / f'{stint2_id}.json').read_text(encoding='utf-8'))
            self.assertEqual(stint2_meta['events'][-1]['reason'], 'iracing-disconnected')

    def test_runtime_iracing_source_status_library_and_cross_sim_arbitration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime = Runtime(root / 'sessions', FakeOBS(), iracing_config={'reconcileIbt': False})
            try:
                buf, layout = self.builder.build_shm(self._sample(10.0, on_track=True, speed=55.0), tick=1)
                backend = BytesIracingMemory(buf)
                runtime.start_iracing(backend=backend, idle_poll=0.01, active_wait=0.01)

                deadline = time.monotonic() + 2.0
                while runtime.status()['recording'] is None and time.monotonic() < deadline:
                    time.sleep(0.01)

                status = runtime.status()
                self.assertEqual(status['activeSim'], SIM_IRACING)
                self.assertTrue(status['iracingConnected'])
                self.assertEqual(status['carName'], 'Porsche 911 GT3 R (992)')
                self.assertEqual(status['recordingSim'], SIM_IRACING)

                # While recording iRacing (.obs-owned.json exists in data/), /api/library must NEVER fail!
                self.assertTrue((root / 'sessions' / '.obs-owned.json').is_file())
                live_library = runtime.sessions(offset=0, limit=12)
                self.assertEqual(live_library['total'], 1)

                # While recording iRacing, an FH6 UDP packet must NOT clobber active sim or recording
                runtime.ingest(fh6_packet(active=True, event=True, car=1009))
                runtime.pending.join()
                self.assertEqual(runtime.status()['activeSim'], SIM_IRACING)
                self.assertEqual(runtime.recorder.meta['sim'], SIM_IRACING)

                # Disconnect iRacing -> automatically closes stint
                self.builder.update_shm(backend.buffer, layout, self._sample(11.0), tick=2, status=0)
                deadline = time.monotonic() + 2.0
                while runtime.status()['recording'] is not None and time.monotonic() < deadline:
                    time.sleep(0.01)

                sessions = runtime.sessions()
                self.assertEqual(len(sessions), 1)
                self.assertEqual(sessions[0]['sim'], SIM_IRACING)
                self.assertEqual(sessions[0]['carName'], 'Porsche 911 GT3 R (992)')
                self.assertEqual(sessions[0]['trackName'], 'Circuit de Spa-Francorchamps')

                page = runtime.sessions(offset=0, limit=12)
                self.assertEqual(page['items'][0]['sim'], SIM_IRACING)
                self.assertEqual(page['items'][0]['trackId'], 163)
                self.assertEqual(page['items'][0]['carName'], 'Porsche 911 GT3 R (992)')
            finally:
                runtime.close()

    def test_connect_runtime_iracing_mode_and_game_presence(self):
        presence = GamePresence(probe=lambda: {'fh6': False, 'iracing': True})
        self.assertTrue(presence.get())
        self.assertFalse(presence.get('fh6'))
        self.assertTrue(presence.get('iracing'))
        self.assertEqual(presence.sims(), {'fh6': False, 'iracing': True})

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = ConnectConfig(root / 'connect.json', root / 'sessions')
            obs = CompanionOBS()
            rt = ConnectRuntime(cfg, obs)
            try:
                rt.command('connect/sim', {'simSource': SIM_IRACING, 'reconcileIbt': False})
                self.assertEqual(ConnectConfig(cfg.path).values['simSource'], SIM_IRACING)
                self.assertFalse(ConnectConfig(cfg.path).values['reconcileIbt'])

                # Confirm iRacing connection and finish setup without needing FH6 UDP
                buf, _ = self.builder.build_shm(self._sample(20.0, on_track=False), tick=1)
                rt.stop_iracing()
                rt.start_iracing(backend=BytesIracingMemory(buf), idle_poll=0.01, active_wait=0.01)
                deadline = time.monotonic() + 2.0
                while not rt.status()['connect']['iracingConnected'] and time.monotonic() < deadline:
                    time.sleep(0.01)

                rt.command('connect/sim', {'confirmIracing': True})
                rt.command('connect/complete', {'telemetryOnly': True, 'auto': True})
                status = rt.status()['connect']
                self.assertTrue(status['ready'])
                self.assertTrue(status['iracingConnected'])
                self.assertTrue(status['simConnected'])
                self.assertFalse(status['forzaConnected'])
            finally:
                rt.close()

    def test_shm_source_auto_starts_disk_telemetry_and_flushes(self):
        buf, layout = self.builder.build_shm(
            {
                **self._sample(10.0, on_track=True, speed=35.0),
                'IsDiskLoggingEnabled': False,
                'IsDiskLoggingActive': False,
            },
            tick=1,
        )
        backend = BytesIracingMemory(buf)
        cmds = []
        rows = []
        source = IracingShmSource(
            on_row=lambda r, _w: rows.append(r),
            backend=backend,
            idle_poll=0.01,
            active_wait=0.01,
            auto_start_disk_telemetry=True,
            telem_broadcaster=lambda mode: cmds.append(mode) or True,
        )
        source.start()
        try:
            deadline = time.monotonic() + 2.0
            while not cmds and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(cmds, [IRSDK_TELEM_CMD_START])

            # Subsequent 60 Hz ticks within throttle window (< 3s) must NOT spam START
            self.builder.update_shm(
                backend.buffer,
                layout,
                {
                    **self._sample(10.05, on_track=True, speed=36.0),
                    'IsDiskLoggingEnabled': False,
                    'IsDiskLoggingActive': False,
                },
                tick=2,
            )
            deadline = time.monotonic() + 2.0
            while len(rows) < 2 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(cmds, [IRSDK_TELEM_CMD_START])

            # Explicit flush sends RESTART command to roll/flush current .ibt file
            self.assertTrue(source.flush_disk_telemetry())
            self.assertEqual(cmds, [IRSDK_TELEM_CMD_START, IRSDK_TELEM_CMD_RESTART])
        finally:
            source.stop()

    def test_dead_reckoning_gps_and_body_dynamics_slip_fallbacks(self):
        # 1. Missing Lat/Lon + missing LFspeed..RRspeed -> dead reckoning (x, z) and body-dynamics slip
        s0 = {
            **self._sample(10.0, on_track=True, speed=30.0),
            'Lat': 0.0,
            'Lon': 0.0,
            'VelocityX': 30.0,
            'VelocityY': 0.8,
            'Yaw': 0.0,
            'YawRate': 0.4,
            'LatAccel': 9.80665,
            'LongAccel': -2.5,
            'SteeringWheelAngle': 0.25,
        }
        buf, layout = self.builder.build_shm(s0, tick=1)
        backend = BytesIracingMemory(buf)
        reader = IracingShmReader(backend=backend)
        ev, r0 = reader.poll()
        self.assertEqual(ev, 'row')
        self.assertIsNone(r0['lat'])
        self.assertIsNone(r0['lon'])
        self.assertEqual((r0['x'], r0['z']), (0.0, 0.0))
        self.assertTrue(all(isinstance(v, float) and v >= 0.0 for v in r0['tireSlipCombined']))

        for step in range(1, 5):
            yaw = step * 0.2
            s_next = {
                **s0,
                'SessionTime': 10.0 + step * 0.2,
                'Yaw': yaw,
            }
            self.builder.update_shm(backend.buffer, layout, s_next, tick=step + 1)
            _, rk = reader.poll()
        self.assertNotEqual((rk['x'], rk['z']), (0.0, 0.0))
        self.assertGreater(abs(rk['x']), 5.0)
        self.assertGreater(abs(rk['z']), 1.0)

        # 2. Exact WGS-84 GPS + wheel speeds take priority when provided
        s_exact = {
            **self._sample(11.0, on_track=True, speed=40.0, angle=0.6),
            'VelocityX': 40.0,
            'VelocityY': 1.0,
            'LFspeed': 35.0,
            'RFspeed': 40.0,
            'LRspeed': 42.0,
            'RRspeed': 40.0,
        }
        self.builder.update_shm(backend.buffer, layout, s_exact, tick=10)
        _, r_exact = reader.poll()
        self.assertIsNotNone(r_exact['lat'])
        self.assertIsNotNone(r_exact['lon'])
        self.assertIsNotNone(r_exact['tireSlipRatio'][0])
        self.assertLess(r_exact['tireSlipRatio'][0], -0.1)


if __name__ == '__main__':
    unittest.main()
