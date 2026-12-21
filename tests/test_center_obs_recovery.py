"""Exercise the OBS v5 command path and Center recovery without a real rig."""
import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from center_hub import CenterHubSync
from connect_service import ConnectRuntime
from obs_control import OBS
from recorder import Recorder


class Socket:
    def __init__(self):
        self.active = False
        self.paused = False
        self.duration = 0
        self.commands = []
        self.reject = None
        self.drop_ack = None
        self.timeout = 4
        self.on_start = None

    def close(self):
        pass

    def gettimeout(self):
        return self.timeout

    def settimeout(self, timeout):
        self.timeout = timeout

    def status(self):
        return dict(outputActive=self.active, outputPaused=self.paused, outputDuration=self.duration)

    def send(self, message):
        request = json.loads(message)['d']
        command = request['requestType']
        self.commands.append(command)
        accepted = self.reject != command
        if command == 'StartRecord' and accepted:
            if self.on_start:
                self.on_start()
            self.active = True
        if command in ('PauseRecord', 'ResumeRecord') and accepted:
            self.paused = command == 'PauseRecord'
        if command == 'StopRecord' and accepted:
            self.active = False
        self.response = dict(op=7, d=dict(
            requestId=request['requestId'], requestStatus=dict(result=accepted),
            responseData=dict(self.status(), outputPath='recording.mp4')))

    def recv(self):
        if self.commands[-1] == self.drop_ack:
            self.drop_ack = None
            raise ConnectionError('ACK perdido')
        return json.dumps(self.response)


class CenterObsRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.socket = Socket()
        self.completed = []
        self.config = SimpleNamespace(
            values=dict(complete=True, auto=True, telemetryOnly=False, obsPort=4455,
                        hubEnabled=True, hubUrl='https://example.invalid'),
            password=lambda: '', hub_token=lambda: 'x' * 24)
        self.reset_recorder()

    def reset_recorder(self):
        self.obs = OBS()
        self.obs.ws = self.socket
        self.obs.enabled = True
        self.obs.ANCHOR_SAMPLES = 1
        self.obs.last_record_status = self.socket.status()
        self.rec = Recorder(self.root, self.obs, require_gate_for_manual=True)
        self.rec.authorization_provider = lambda: ('A', 1)
        self.rec.on_session_finished = self.completed.append
        self.runtime = ConnectRuntime.__new__(ConnectRuntime)
        self.runtime.recorder = self.rec
        self.runtime.config = self.config
        self.runtime.lock = threading.RLock()
        self.runtime._last_obs_reconnect_at = 0.0

    def begin(self):
        self.sid = self.rec.begin(time.monotonic(), manual=True, name='Piloto A')
        self.rec.file.write(json.dumps(dict(t=0, timestamp=1, lap=1, x=0, z=0, speed=10)) + '\n')
        self.addCleanup(self.rec.file.close)

    def watch_once(self):
        def reconnect(port, password):
            self.obs.ws = self.socket
            self.obs.last_record_status = self.socket.status()
            return 'localhost'
        self.runtime.monitor_stop = SimpleNamespace(wait=Mock(side_effect=[False, True]))
        with patch.object(self.obs, '_connect_once', side_effect=reconnect):
            self.runtime.watch_obs()

    def metadata(self):
        return json.loads((self.root / (self.sid + '.json')).read_text())

    def assert_quarantined(self):
        self.assertTrue(self.metadata()['videoQuarantined'])
        self.assertIsNone(self.metadata()['videoPath'])
        self.assertEqual([m['id'] for m in self.completed], [self.sid])
        self.assertFalse(self.obs.owned)
        self.assertFalse(self.rec._lease_path().exists())

    def test_lost_start_ack_persists_intent_before_send_and_stops_while_session_open(self):
        snapshots = []
        self.socket.on_start = lambda: snapshots.append((self.obs.owned, self.rec._read_obs_lease()))
        self.socket.drop_ack = 'StartRecord'
        self.begin()
        self.assertTrue(snapshots[0][0])
        self.assertEqual(snapshots[0][1]['sessionId'], self.sid)
        self.assertTrue(self.obs.owned)
        self.assertTrue(self.socket.active)
        self.watch_once()
        self.assertFalse(self.socket.active)
        self.assertFalse(self.obs.owned)
        self.assertIsNotNone(self.rec.meta)
        self.rec.finish('hub-auth-lost')
        self.assert_quarantined()

    def test_no_send_if_lease_cannot_be_saved(self):
        with patch.object(self.rec, '_write_obs_lease', side_effect=OSError('disco lleno')):
            self.begin()
        self.assertNotIn('StartRecord', self.socket.commands)
        self.assertFalse(self.obs.owned)
        self.rec.finish()
        self.assert_quarantined()

    def test_refused_start_and_external_recording_are_never_stopped(self):
        self.socket.reject = 'StartRecord'
        self.begin()
        self.assertFalse(self.obs.owned)
        self.assertFalse(self.rec._lease_path().exists())
        self.rec.finish()
        self.socket.active = True
        self.begin()
        self.rec.finish()
        self.assertNotIn('StopRecord', self.socket.commands)
        self.assertEqual(self.socket.commands.count('StartRecord'), 1)

    def test_stop_retries_live_socket_and_does_not_attach_next_drivers_video(self):
        self.begin()
        self.socket.reject = 'StopRecord'
        self.rec.finish('hub-session-ended')
        self.assertTrue(self.obs.owned)
        self.assertTrue(self.metadata()['videoQuarantined'])
        self.assertEqual(self.completed, [])
        with self.assertRaisesRegex(ValueError, 'pendiente'):
            self.rec.begin(time.monotonic())
        self.socket.reject = None
        self.watch_once()
        self.watch_once()
        self.assertEqual(self.socket.commands.count('StopRecord'), 2)
        self.assert_quarantined()
        self.assertTrue(self.rec.auto)
        self.assertEqual(self.rec.mode, 'armed')

    def test_lost_stop_ack_already_idle_rearms_without_second_stop(self):
        self.begin()
        self.socket.drop_ack = 'StopRecord'
        self.rec.finish('hub-auth-lost')
        self.rec.auto = False
        self.watch_once()
        self.assertEqual(self.socket.commands.count('StopRecord'), 1)
        self.assert_quarantined()
        self.assertTrue(self.rec.auto)

    def test_reconnect_while_recording_preserves_mode_and_auto_preference(self):
        self.begin()
        self.socket.drop_ack = 'GetRecordStatus'
        self.watch_once()
        self.assertFalse(self.rec.auto)
        self.watch_once()
        self.assertTrue(self.rec.auto)
        self.assertTrue(self.obs.owned)
        self.assertEqual(self.rec.mode, 'recording')
        self.rec.finish()
        self.assertEqual(self.metadata()['videoPath'], 'recording.mp4')
        self.assertNotIn('videoQuarantined', self.metadata())

    def test_replaced_output_between_healthy_probes_is_never_claimed(self):
        self.socket.duration = 60000
        self.begin()
        self.socket.duration = 1000
        self.rec.finish()
        self.assertNotIn('StopRecord', self.socket.commands)
        self.assertTrue(self.socket.active)
        self.assert_quarantined()

    def test_external_resume_repauses_and_quarantines_the_entire_file(self):
        self.begin()
        self.socket.duration = 10000
        self.rec.pause()
        self.socket.paused = False
        self.socket.duration = 30000
        self.watch_once()
        self.assertTrue(self.socket.paused)
        self.rec.finish('hub-session-ended')
        self.assert_quarantined()

    def test_external_resume_and_repause_before_stop_is_also_detected(self):
        self.begin()
        self.socket.duration = 10000
        self.rec.pause()
        self.socket.duration = 30000
        self.rec.finish('hub-session-ended')
        self.assert_quarantined()

    def test_terminal_pause_keeps_video_when_clock_is_unchanged(self):
        self.begin()
        self.socket.duration = 10000
        self.rec.pause()
        self.rec.finish('hub-session-ended')
        self.assertEqual(self.metadata()['videoPath'], 'recording.mp4')
        self.assertNotIn('videoQuarantined', self.metadata())

    def test_replaced_recording_is_not_stopped_on_reconnect(self):
        self.socket.duration = 60000
        self.begin()
        self.obs.disconnect()
        self.rec.finish('hub-auth-lost')
        self.socket.duration = 1000
        self.watch_once()
        self.assertTrue(self.socket.active)
        self.assertTrue(self.obs.external_recording)
        self.assertNotIn('StopRecord', self.socket.commands)
        self.assert_quarantined()

    def test_restart_retry_preserves_ownership_and_recovers_only_original_telemetry(self):
        self.begin()
        self.rec.file.close()
        self.reset_recorder()
        self.socket.reject = 'StopRecord'
        self.assertFalse(self.rec.recover_obs_recording())
        self.assertTrue(self.obs.owned)
        self.socket.reject = None
        self.config.values['auto'] = False
        self.watch_once()
        self.assert_quarantined()
        self.assertIsNotNone(self.metadata()['ended'])
        self.assertFalse(self.rec.auto)
        self.assertEqual(self.rec.mode, 'idle')

    def test_restart_between_start_request_and_frontend_activation(self):
        self.socket.drop_ack = 'StartRecord'
        self.begin()
        self.rec.file.close()
        self.socket.active = False
        self.reset_recorder()
        self.assertFalse(self.rec.recover_obs_recording())
        self.assertTrue(self.obs.stop_pending)
        self.assertTrue(self.obs.owned)
        self.assertEqual(self.completed, [])
        self.socket.active = True
        self.watch_once()
        self.assertFalse(self.socket.active)
        self.assertEqual(self.socket.commands.count('StopRecord'), 1)
        self.assert_quarantined()

    def test_restart_while_idle_recovers_even_when_output_path_is_unknown(self):
        self.begin()
        self.socket.drop_ack = 'StopRecord'
        self.rec.finish('hub-auth-lost')
        self.reset_recorder()
        self.rec.recover_obs_recording()
        self.rec.recover_obs_recording()
        self.assert_quarantined()

    def test_sync_quarantine_forbids_path_and_backup_remux_and_upload(self):
        self.begin()
        self.socket.drop_ack = 'StopRecord'
        self.rec.finish('hub-auth-lost')
        self.watch_once()
        self.assert_quarantined()
        backup = self.root / (self.sid + '.mp4')
        backup.write_bytes(b'mixed')
        hub = CenterHubSync(self.config, self.root, lambda: {})
        item = dict(external_session_id=self.sid, reservation_id='A')
        for path in (None, str(backup)):
            with self.subTest(path=path):
                meta_path = self.root / (self.sid + '.json')
                meta_path.write_text(json.dumps(dict(self.metadata(), videoPath=path)))
                with patch.object(hub, '_request_json', return_value=dict(accepted=True, session_id='ok')), \
                     patch.object(hub, '_upload_media') as upload, \
                     patch('center_hub.remux_mp4_faststart') as remux:
                    self.assertEqual(hub.sync_one(item)['status'], 'synced')
                    remux.assert_not_called()
                    self.assertEqual([c.args[0].split('/')[-1] for c in upload.call_args_list],
                                     ['telemetry', 'archive'])
                self.assertTrue(backup.exists())

    def test_terminal_pause_tolerates_small_encoder_drain_while_paused(self):
        self.begin()
        self.socket.duration = 10000
        self.rec.pause()
        self.socket.duration = 10350
        self.rec.finish('hub-session-ended')
        self.assertEqual(self.metadata()['videoPath'], 'recording.mp4')
        self.assertNotIn('videoQuarantined', self.metadata())

    def test_pause_settle_captures_post_drain_duration(self):
        self.begin()
        self.obs.ANCHOR_SAMPLES = 5
        self.obs.PAUSE_SETTLE_POLL = 0
        seq = iter([10000, 10066, 10100, 10100])
        orig_anchor = self.obs.anchor

        def draining_anchor():
            self.socket.duration = next(seq, 10100)
            return orig_anchor()

        with patch.object(self.obs, 'anchor', side_effect=draining_anchor):
            self.obs.pause()
        self.assertEqual(self.obs._paused_duration, 10100)
        self.rec.finish('hub-session-ended')
        self.assertEqual(self.metadata()['videoPath'], 'recording.mp4')
        self.assertNotIn('videoQuarantined', self.metadata())

    def test_attach_video_clears_quarantine_and_enqueues_for_hub_upload(self):
        self.begin()
        self.socket.drop_ack = 'StopRecord'
        self.rec.finish('hub-auth-lost')
        self.watch_once()
        self.assert_quarantined()
        mp4 = self.root / 'recovered.mp4'
        mp4.write_bytes(b'ftypmp42')
        hub = CenterHubSync(self.config, self.root, lambda: {})
        res = hub.attach_video_and_enqueue(self.sid, str(mp4))
        self.assertTrue(res['ok'])
        self.assertTrue(res['queued'])
        updated = self.metadata()
        self.assertEqual(updated['videoPath'], str(mp4.resolve()))
        self.assertNotIn('videoQuarantined', updated)
        self.assertNotIn('videoQuarantineReason', updated)
        self.assertEqual(updated['syncState'], 'estimated')
        queued_items = [q for q in hub._queue if q['external_session_id'] == self.sid]
        self.assertEqual(len(queued_items), 1)
        self.assertEqual(queued_items[0]['status'], 'pending')
