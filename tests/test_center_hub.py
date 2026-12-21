from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from center_hub import CenterHubSync, _AuthHttpError, _clean_vertex_meta, remux_mp4_faststart
from connect_config import ConnectConfig
from connect_service import ConnectRuntime
from edition import CENTER, PERSONAL, current_edition
from sims.iracing_yaml import extract_official_race_result


class OfficialRaceYamlTests(unittest.TestCase):
    def test_extracts_official_win_and_pole(self):
        yaml_data = {
            'WeekendInfo': {
                'Official': 1,
                'SeriesName': 'Global Mazda MX-5 Fanatec Cup',
                'SubSessionID': 998877,
            },
            'DriverInfo': {
                'DriverCarIdx': 4,
            },
            'QualifyResultsInfo': {
                'Results': [
                    {'Position': 0, 'CarIdx': 4},
                    {'Position': 1, 'CarIdx': 7},
                ],
            },
            'SessionInfo': {
                'Sessions': [
                    {'SessionNum': 0, 'SessionType': 'Practice'},
                    {
                        'SessionNum': 1,
                        'SessionType': 'Lone Qualify',
                        'ResultsPositions': [
                            {'Position': 1, 'CarIdx': 4},
                            {'Position': 2, 'CarIdx': 7},
                        ],
                    },
                    {
                        'SessionNum': 2,
                        'SessionType': 'Race',
                        'ResultsPositions': [
                            {'Position': 1, 'CarIdx': 4},
                            {'Position': 2, 'CarIdx': 7},
                        ],
                    },
                ],
            },
        }
        result = extract_official_race_result(yaml_data, session_num=2)
        self.assertEqual(
            result,
            {
                'official': True,
                'series_name': 'Global Mazda MX-5 Fanatec Cup',
                'finish_position': 1,
                'start_position': 1,
                'pole': True,
                'session_num': 2,
            },
        )
        # Practice stint inside same weekend must NOT claim the Race result
        self.assertIsNone(extract_official_race_result(yaml_data, session_num=0))

    def test_unofficial_session_returns_none(self):
        yaml_data = {
            'WeekendInfo': {'Official': 0, 'SeriesName': 'Hosted Session'},
            'DriverInfo': {'DriverCarIdx': 2},
            'SessionInfo': {
                'Sessions': [
                    {'SessionNum': 0, 'SessionType': 'Race', 'ResultsPositions': [{'Position': 1, 'CarIdx': 2}]},
                ],
            },
        }
        self.assertIsNone(extract_official_race_result(yaml_data))


class RemuxFaststartTests(unittest.TestCase):
    def test_missing_ffmpeg_returns_original_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / 'lap.mp4'
            video.write_bytes(b'ftypmp42')
            with patch('center_hub.shutil.which', return_value=None):
                out = remux_mp4_faststart(video)
            self.assertEqual(out, video)
            self.assertEqual(video.read_bytes(), b'ftypmp42')

    def test_runs_ffmpeg_faststart_copy_atomically(self):
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / 'lap.mp4'
            video.write_bytes(b'old-bytes')

            def fake_run(cmd, **_kwargs):
                Path(cmd[-1]).write_bytes(b'faststart-moov-bytes')

                class Done:
                    returncode = 0

                return Done()

            with patch('center_hub.subprocess.run', side_effect=fake_run) as mock_run:
                out = remux_mp4_faststart(video, ffmpeg_bin='ffmpeg')

            self.assertEqual(out, video)
            self.assertEqual(video.read_bytes(), b'faststart-moov-bytes')
            called_cmd = mock_run.call_args[0][0]
            self.assertIn('+faststart', called_cmd)
            self.assertIn('copy', called_cmd)


class EditionTests(unittest.TestCase):
    def test_edition_resolution(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop('VERTEX_EDITION', None)
                self.assertEqual(current_edition(root=root), PERSONAL)

                (root / 'edition.json').write_text(json.dumps({'edition': CENTER}), encoding='utf-8')
                self.assertEqual(current_edition(root=root), CENTER)

            with patch.dict(os.environ, {'VERTEX_EDITION': PERSONAL}):
                self.assertEqual(current_edition(root=root), PERSONAL)


class CenterHubSyncTests(unittest.TestCase):
    def setUp(self):
        if os.name != 'nt':
            # These tests exercise the Hub, not DPAPI. On Windows keep the real round-trip.
            tokens = {}
            def fake_secret(value, decrypt=False):
                if not value:
                    return ''
                if decrypt:
                    return tokens[value]
                key = f'test-secret-{len(tokens)}'
                tokens[key] = value
                return key
            mock = patch('connect_config.protect_password', side_effect=fake_secret)
            mock.start()
            self.addCleanup(mock.stop)

    def _write_sample_session(self, data_dir: Path, sid: str, with_video=True):
        rows = []
        # 2 complete laps (lap 0 and lap 1) around a circle so telemetry.analyze finds valid laps
        import math

        for lap_num, lap_dur in ((0, 62.0), (1, 60.5)):
            steps = 160
            for idx in range(steps):
                frac = idx / (steps - 1)
                angle = frac * 2 * math.pi
                t = lap_num * 62.0 + frac * lap_dur
                rows.append({
                    'sim': 'iracing',
                    'timestamp': 1_765_000_000.0 + t,
                    't': t,
                    'lap': lap_num,
                    'lapTime': frac * lap_dur,
                    'lapDistPct': min(0.99, frac),
                    'trackSurface': 3,
                    'onPitRoad': False,
                    'x': 120.0 * math.cos(angle),
                    'z': 120.0 * math.sin(angle),
                    'speed': 42.0,
                    'throttle': 0.9,
                    'brake': 0.0,
                    'gear': 4,
                    'rpm': 6500,
                    'steer': 0.1,
                })

        jsonl_path = data_dir / f'{sid}.jsonl'
        jsonl_path.write_text('\n'.join(json.dumps(r) for r in rows) + '\n', encoding='utf-8')

        meta = {
            'id': sid,
            'name': 'Laguna Seca Test',
            'reservationId': '00000000-0000-4000-8000-000000009002',
            'sim': 'iracing',
            'version': 2,
            'offset': 0,
            'syncState': 'estimated',
            'syncSegments': [{
                'tStart': 0.0,
                'tEnd': 125.0,
                'videoStart': 0.0,
                'uncertainty': 0.0,
                'anchorObservations': [{'wall': 1.0, 'video': 0.0}],
            }],
            'shiftLights': {'firstRpm': 5800.0, 'redlineRpm': 7000.0},
            'sectors': [{'num': 0, 'startPct': 0.0}, {'num': 1, 'startPct': 0.5}],
            'created': 1_765_000_000.0,
            'ended': 1_765_000_125.0,
            'duration': 125.0,
            'trackName': 'Laguna Seca',
            'trackConfig': 'Full Course',
            'carName': 'Mazda MX-5 Cup',
            'sessionType': 'Race',
            'officialRace': {
                'official': True,
                'series_name': 'Global Mazda MX-5 Cup',
                'finish_position': 1,
                'start_position': 2,
                'pole': False,
                'session_num': 2,
            },
        }
        if with_video:
            mp4 = data_dir / f'{sid}.mp4'
            mp4.write_bytes(b'fake-mp4-data')
            meta['videoPath'] = str(mp4)

        (data_dir / f'{sid}.json').write_text(json.dumps(meta), encoding='utf-8')
        return meta

    def test_queue_or_ingest_mismatch_quarantines_without_sending_media(self):
        for conflict in ('missing', 'queue', 'server'):
            with self.subTest(conflict=conflict), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                cfg = ConnectConfig(root / 'connect.json', default_data=root)
                cfg.set_hub(enabled=True, hub_url='https://hub.example.test', token='x' * 48)
                hub = CenterHubSync(cfg, root, lambda: {})
                meta = self._write_sample_session(root, 'conflicting')
                if conflict == 'missing':
                    del meta['reservationId']
                    (root / 'conflicting.json').write_text(json.dumps(meta))
                hub.enqueue_session(meta)
                if conflict == 'queue':
                    hub._queue[0]['reservation_id'] = 'other'
                with patch.object(hub, '_request_json', return_value={
                        'accepted': True, 'session_id': 'ok', 'reservation_id': 'other'}) as post, \
                        patch.object(hub, '_upload_media') as upload:
                    hub.process_pending_once()
                    self.assertEqual(hub._queue[0]['status'], 'quarantined')
                    self.assertEqual(post.call_count, int(conflict == 'server'))
                    upload.assert_not_called()

    def test_config_roundtrip_and_end_to_end_sync(self):
        received = {
            'headers': [],
            'user_agents': [],
            'heartbeat': [],
            'ingest': [],
            'uploads': {},
            'accept_ingest': True,
            'fail_ingest_once': False,
        }
        test_token = 'lcpc_rig_' + 'a' * 48
        session_uuid = '00000000-0000-4000-8000-000000009001'

        class MockHubHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get('Content-Length') or 0)
                body = json.loads(self.rfile.read(length).decode('utf-8')) if length else {}
                received['headers'].append(self.headers.get('Authorization'))
                received['user_agents'].append(self.headers.get('User-Agent'))
                if self.headers.get('Authorization') != f'Bearer {test_token}':
                    self.send_response(401)
                    self.end_headers()
                    return
                if self.path == '/api/rigs/heartbeat':
                    received['heartbeat'].append(body)
                    payload = json.dumps({'ok': True, 'simulator_id': 1, 'active_pilot_name': 'Alex Rivera'}).encode()
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                if self.path == '/api/rigs/ingest':
                    if received['fail_ingest_once']:
                        received['fail_ingest_once'] = False
                        self.send_response(503)
                        self.end_headers()
                        return
                    received['ingest'].append(body)
                    if not received['accept_ingest']:
                        payload = json.dumps({'accepted': False, 'reason': 'no_active_member_session'}).encode()
                    else:
                        payload = json.dumps({'accepted': True, 'session_id': session_uuid}).encode()
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                self.send_response(404)
                self.end_headers()

            def do_PUT(self):
                length = int(self.headers.get('Content-Length') or 0)
                data = self.rfile.read(length) if length else b''
                received['user_agents'].append(self.headers.get('User-Agent'))
                received['uploads'][self.path] = {
                    'size': len(data),
                    'content_type': self.headers.get('Content-Type'),
                    'content_encoding': self.headers.get('Content-Encoding'),
                    'data': data,
                }
                payload = json.dumps({'ok': True}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        server = HTTPServer(('127.0.0.1', 0), MockHubHandler)
        srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
        srv_thread.start()

        try:
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                data_dir = base / 'sessions'
                data_dir.mkdir()
                cfg = ConnectConfig(base / 'connect.json', default_data=data_dir)
                cfg.set_hub(
                    enabled=True,
                    hub_url=f'http://127.0.0.1:{server.server_port}',
                    token=test_token,
                    delete_local_video=False,
                )
                self.assertEqual(cfg.hub_token(), test_token)

                sync = CenterHubSync(cfg, data_dir, lambda: {'connect': {'simConnected': True}, 'recording': False})

                hb = sync.send_heartbeat()
                self.assertEqual(hb['active_pilot_name'], 'Alex Rivera')
                self.assertEqual(sync.state()['activePilotName'], 'Alex Rivera')

                # 1. Transient 503 keeps session in queue; next cycle succeeds and uploads all 3 media types
                meta = self._write_sample_session(data_dir, 'stint_member_01', with_video=True)
                self.assertTrue(sync.enqueue_session(meta))
                received['fail_ingest_once'] = True
                self.assertFalse(sync.process_pending_once())
                self.assertEqual(sync.state()['queueDepth'], 1)

                # Clear backoff for immediate retry
                sync._queue[0]['next_retry_at'] = 0.0
                with patch('center_hub.shutil.which', return_value=None):
                    self.assertTrue(sync.process_pending_once())

                self.assertEqual(sync.state()['queueDepth'], 0)
                self.assertEqual(len(received['ingest']), 1)
                self.assertEqual(received['ingest'][0]['official_race']['finish_position'], 1)
                self.assertGreaterEqual(len(received['ingest'][0]['laps']), 1)
                vmeta = received['ingest'][0]['vertex_meta']
                self.assertEqual(vmeta['version'], 2)
                self.assertEqual(vmeta['syncState'], 'estimated')
                self.assertEqual(vmeta['syncSegments'], [{'tStart': 0.0, 'tEnd': 125.0, 'videoStart': 0.0, 'uncertainty': 0.0}])
                self.assertEqual(vmeta['shiftLights']['redlineRpm'], 7000.0)
                self.assertEqual(len(vmeta['sectors']), 2)
                self.assertIn(f'/api/rigs/ingest/{session_uuid}/media/telemetry', received['uploads'])
                tel_up = received['uploads'][f'/api/rigs/ingest/{session_uuid}/media/telemetry']
                self.assertEqual(tel_up['content_encoding'], 'gzip')
                import gzip as _gzip
                self.assertIn(b'"t": 0.0', _gzip.decompress(tel_up['data']))
                self.assertIn(f'/api/rigs/ingest/{session_uuid}/media/archive', received['uploads'])
                self.assertIn(f'/api/rigs/ingest/{session_uuid}/media/video', received['uploads'])
                self.assertTrue((data_dir / 'stint_member_01.mp4').exists())

                # 2. Walk-in session rejected cleanly -> quarantined (not dropped), active queue empty
                received['accept_ingest'] = False
                meta_walkin = self._write_sample_session(data_dir, 'stint_walkin_02', with_video=False)
                sync.enqueue_session(meta_walkin)
                self.assertTrue(sync.process_pending_once())
                self.assertEqual(sync.state()['queueDepth'], 0)
                self.assertEqual(sync.state()['quarantinedCount'], 1)

                self.assertGreaterEqual(len(received['user_agents']), 5)
                for ua in received['user_agents']:
                    self.assertIsNotNone(ua)
                    self.assertTrue(ua.startswith('VertexConnect-Center/'), f'Unexpected User-Agent: {ua}')
                    self.assertFalse(ua.startswith('Python-urllib'))
        finally:
            server.shutdown()
            server.server_close()

    def test_personal_edition_keeps_center_hub_hidden_and_disabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data_dir = base / 'sessions'
            data_dir.mkdir()
            cfg = ConnectConfig(base / 'connect.json', default_data=data_dir)
            with patch.dict(os.environ, {'VERTEX_EDITION': PERSONAL}):
                runtime = ConnectRuntime(cfg)
                try:
                    st = runtime.status()['connect']
                    self.assertEqual(st['edition'], PERSONAL)
                    self.assertNotIn('hub', st)
                    with self.assertRaises(ValueError):
                        runtime.execute('connect/hub', {'hubUrl': 'https://hub.example.com', 'token': 'x' * 30})
                finally:
                    runtime.close()

    def test_center_edition_exposes_hub_command_and_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            data_dir = base / 'sessions'
            data_dir.mkdir()
            cfg = ConnectConfig(base / 'connect.json', default_data=data_dir)
            with patch.dict(os.environ, {'VERTEX_EDITION': CENTER}):
                runtime = ConnectRuntime(cfg)
                try:
                    res = runtime.execute('connect/hub', {
                        'enabled': False,
                        'hubUrl': 'https://hub.lcpceracing.com/',
                        'token': 'lcpc_rig_' + 'b' * 48,
                        'deleteLocalVideoAfterUpload': True,
                    })
                    self.assertTrue(res['ok'])
                    st = runtime.status()['connect']
                    self.assertEqual(st['edition'], CENTER)
                    self.assertIn('hub', st)
                    self.assertEqual(st['hub']['hubUrl'], 'https://hub.lcpceracing.com')
                    self.assertTrue(st['hub']['tokenSaved'])
                    self.assertTrue(st['hub']['deleteLocalVideoAfterUpload'])
                    self.assertEqual(cfg.hub_token(), 'lcpc_rig_' + 'b' * 48)
                finally:
                    runtime.close()

    def test_large_video_uses_multipart_upload_with_part_retry(self):
        import urllib.parse

        test_token = 'lcpc_rig_' + 'c' * 48
        session_uuid = '00000000-0000-4000-8000-000000009002'
        sample_upload_id = 'mpu/slash+plus=eq'
        state = {
            'multipart': {'telemetry': {}, 'archive': {}, 'video': {}},
            'completed': {},
            'part2_failed_once': False,
            'user_agents': [],
        }

        class MultipartMockHandler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get('Content-Length') or 0)
                body = json.loads(self.rfile.read(length).decode('utf-8')) if length else {}
                state['user_agents'].append(self.headers.get('User-Agent'))
                if self.path == '/api/rigs/ingest':
                    payload = json.dumps({'accepted': True, 'session_id': session_uuid}).encode()
                else:
                    parts = self.path.strip('/').split('/')
                    # api/rigs/ingest/<sid>/media/<kind>/multipart/(start|complete)
                    if (
                        len(parts) == 8
                        and parts[:4] == ['api', 'rigs', 'ingest', session_uuid]
                        and parts[4] == 'media'
                        and parts[5] in state['multipart']
                        and parts[6] == 'multipart'
                    ):
                        kind, action = parts[5], parts[7]
                        if action == 'start':
                            part_size = 1024 if kind == 'video' else 512 * 1024
                            payload = json.dumps({'uploadId': f'{kind}:{sample_upload_id}', 'partSize': part_size}).encode()
                        elif action == 'complete':
                            ordered = sorted(body['parts'], key=lambda p: p['partNumber'])
                            chunks = []
                            for item in ordered:
                                num = item['partNumber']
                                saved = state['multipart'][kind][num]
                                assert saved['etag'] == item['etag']
                                chunks.append(saved['bytes'])
                            state['completed'][kind] = b''.join(chunks)
                            payload = json.dumps({'ok': True, 'r2_key': f'{kind}/sim-1/{session_uuid}'}).encode()
                        else:
                            self.send_response(404)
                            self.end_headers()
                            return
                    else:
                        self.send_response(404)
                        self.end_headers()
                        return
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_PUT(self):
                length = int(self.headers.get('Content-Length') or 0)
                data = self.rfile.read(length) if length else b''
                state['user_agents'].append(self.headers.get('User-Agent'))
                parsed = urllib.parse.urlparse(self.path)
                parts = parsed.path.strip('/').split('/')
                if (
                    len(parts) == 9
                    and parts[:4] == ['api', 'rigs', 'ingest', session_uuid]
                    and parts[4] == 'media'
                    and parts[5] in state['multipart']
                    and parts[6:8] == ['multipart', 'part']
                ):
                    kind = parts[5]
                    part_num = int(parts[8])
                    qs = urllib.parse.parse_qs(parsed.query)
                    if qs.get('uploadId') != [f'{kind}:{sample_upload_id}']:
                        self.send_response(400)
                        self.end_headers()
                        return
                    if kind == 'video' and part_num == 2 and not state['part2_failed_once']:
                        state['part2_failed_once'] = True
                        self.send_response(503)
                        self.end_headers()
                        return
                    etag = f'"etag-{kind}-{part_num}"'
                    state['multipart'][kind][part_num] = {'etag': etag, 'bytes': data}
                    payload = json.dumps({'partNumber': part_num, 'etag': etag}).encode()
                else:
                    payload = json.dumps({'ok': True}).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        server = HTTPServer(('127.0.0.1', 0), MultipartMockHandler)
        srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
        srv_thread.start()

        try:
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                data_dir = base / 'sessions'
                data_dir.mkdir()
                cfg = ConnectConfig(base / 'connect.json', default_data=data_dir)
                cfg.set_hub(
                    enabled=True,
                    hub_url=f'http://127.0.0.1:{server.server_port}',
                    token=test_token,
                    delete_local_video=False,
                )
                sync = CenterHubSync(cfg, data_dir, lambda: {'connect': {'simConnected': True}, 'recording': False})
                sync.multipart_threshold_bytes = 1024
                sync.min_multipart_part_bytes = 256

                meta = self._write_sample_session(data_dir, 'stint_big_video', with_video=False)
                video_bytes = bytes((i % 251) for i in range(3250))
                mp4_path = data_dir / 'stint_big_video.mp4'
                mp4_path.write_bytes(video_bytes)
                meta['videoPath'] = str(mp4_path)
                (data_dir / 'stint_big_video.json').write_text(json.dumps(meta), encoding='utf-8')

                self.assertTrue(sync.enqueue_session(meta))
                with patch('center_hub.shutil.which', return_value=None), patch('center_hub.time.sleep'):
                    self.assertTrue(sync.process_pending_once(), f"Unexpected error: {sync.state()['lastError']}")

                self.assertEqual(sync.state()['queueDepth'], 0)
                self.assertTrue(state['part2_failed_once'])
                self.assertEqual(len(state['multipart']['video']), 4)
                self.assertEqual(state['completed']['video'], video_bytes)
                self.assertTrue(all(ua and ua.startswith('VertexConnect-Center/') for ua in state['user_agents']))
        finally:
            server.shutdown()
            server.server_close()

    def test_heartbeat_clears_transient_dns_error_without_erasing_sync_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = ConnectConfig(root / 'connect.json', root / 'sessions')
            cfg.save(hubEnabled=True, hubUrl='https://hub.example.test')
            cfg.hub_token = lambda: 'lcpc_rig_' + '0' * 40
            hub = CenterHubSync(cfg, root / 'sessions', status_provider=lambda: {})

            def fake_req(method, url, token, payload=None, timeout=20.0):
                if getattr(fake_req, 'fail_hb', False):
                    raise OSError('<urlopen error [Errno 11001] getaddrinfo failed>')
                return {'ok': True, 'active_pilot_name': 'Luis'}

            hub._request_json = fake_req
            fake_req.fail_hb = True
            self.assertIsNone(hub.send_heartbeat())
            self.assertIn('11001', hub.state()['lastError'])

            # Recovering heartbeat clears transient DNS error when there is no sync error.
            fake_req.fail_hb = False
            self.assertIsNotNone(hub.send_heartbeat())
            self.assertIsNone(hub.state()['lastError'])

            # Sync error remains visible even after heartbeats succeed.
            hub._sync_error = 'HTTP 413: too large'
            self.assertIsNotNone(hub.send_heartbeat())
            self.assertEqual(hub.state()['lastError'], 'HTTP 413: too large')


class CenterMemberGateTests(unittest.TestCase):
    def _make_runtime(self, tmpdir):
        try:
            from test_racelab import FakeOBS
        except ImportError:
            from tests.test_racelab import FakeOBS
        base = Path(tmpdir)
        data_dir = base / 'sessions'
        cfg = ConnectConfig(base / 'settings' / 'connect.json', default_data=data_dir)
        cfg.save(
            complete=True,
            auto=True,
            telemetryOnly=True,
            hubEnabled=True,
            hubUrl='https://hub.example.test',
        )
        cfg.hub_token = lambda: 'lcpc_rig_' + '1' * 40
        obs = FakeOBS()
        obs.enabled = False
        with patch.dict(os.environ, {'VERTEX_EDITION': CENTER}):
            runtime = ConnectRuntime(cfg, obs)
        runtime.recorder.auto = True
        return runtime, obs, data_dir

    def _iracing_row(self, wall_ts=10.0):
        return {
            'sim': 'iracing',
            'active': True,
            'timestamp': int(wall_ts * 1000),
            'speed': 42.0,
            'x': 10.0,
            'z': 20.0,
            'lap': 1,
            'trackName': 'Lime Rock Park',
            'trackConfig': 'Grand Prix',
            'carName': 'BMW M2 Racing (G87)',
            'sessionType': 'Practice',
        }

    def _authorize(self, runtime, reservation):
        hub = runtime.hub_sync
        hub._request_json = lambda *a, **kw: {
            'ok': True, 'active_reservation_id': reservation, 'is_member_session': reservation is not None,
        }
        return hub.send_heartbeat()

    def test_auth_errors_revoke_immediately_and_old_replies_cannot_override_guest(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime, _, _ = self._make_runtime(tmp)
            try:
                hub = runtime.hub_sync
                for code in (401, 403):
                    self._authorize(runtime, 'A')
                    before = hub.capture_authorization()
                    self._authorize(runtime, 'A')
                    self.assertEqual(hub.capture_authorization(), before)
                    with patch.object(hub, '_request_json', side_effect=_AuthHttpError(f'HTTP {code}')):
                        self.assertIsNone(hub.send_heartbeat())
                    self.assertIsNone(hub.capture_authorization())
                    self._authorize(runtime, 'A')
                    self.assertNotEqual(hub.capture_authorization(), before)

                for reconfigure in (False, True):
                    def late_response(*args, **kwargs):
                        if reconfigure:
                            hub.reset_authorization()
                        self._authorize(runtime, None)
                        return {'is_member_session': True, 'active_reservation_id': 'A'}
                    hub._request_json = late_response
                    self.assertIsNone(hub.send_heartbeat())
                    self.assertIsNone(hub.capture_authorization())

                with patch('center_hub.time') as clock:
                    clock.monotonic.side_effect = [100.0, 116.0]
                    self.assertIsNone(self._authorize(runtime, 'stale'))
                self.assertFalse(hub.allows_auto_recording())
            finally:
                runtime.close()

    def test_backlog_drops_old_packets_disconnects_and_guest_samples_before_new_pilot(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime, _, data_dir = self._make_runtime(tmp)
            try:
                with runtime.lock:
                    self._authorize(runtime, 'A')
                    runtime.recorder.feed(dict(self._iracing_row(), lap=1), 10.0)
                    runtime.ingest_row(dict(self._iracing_row(), lap=2), 11.0)
                    self._authorize(runtime, None)
                    runtime.ingest_row(dict(self._iracing_row(), lap=3), 12.0)
                    self._authorize(runtime, 'B')
                    runtime.ingest_row(dict(self._iracing_row(), lap=4), 13.0)
                    runtime.ingest_disconnect('iracing', 14.0)
                    runtime.hub_sync.reset_authorization()
                    self._authorize(runtime, 'B')
                    runtime.ingest_row(dict(self._iracing_row(), lap=5), 15.0)
                runtime.pending.join()
                with runtime.lock:
                    self.assertIsNotNone(runtime.recorder.meta, runtime.recorder.error)
                    self.assertEqual(runtime.recorder.meta['reservationId'], 'B')
                    path = data_dir / (runtime.recorder.meta['id'] + '.jsonl')
                    self.assertEqual([json.loads(line)['lap'] for line in path.read_text().splitlines()], [5])
                    self.assertEqual(len(list(data_dir.glob('*.jsonl'))), 2)
            finally:
                runtime.close()

    def test_first_row_uses_receipt_time_even_if_queue_delays_begin(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime, _, _ = self._make_runtime(tmp)
            try:
                self._authorize(runtime, 'A')
                with runtime.lock:
                    authorization, now = runtime._capture_context()
                    runtime.ingest_row(self._iracing_row(), 10.0, capture=(authorization, now - 3.0))
                runtime.pending.join()
                self.assertEqual(runtime.recorder.meta['created'], now - 3.0)
            finally:
                runtime.close()

    def test_terminal_pause_uses_confirmed_capture_end_and_resume_clears_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime, _, _ = self._make_runtime(tmp)
            try:
                with runtime.lock:
                    self._authorize(runtime, 'A')
                    recorder = runtime.recorder
                    recorder.feed(self._iracing_row(), 10.0)
                    recorder.pause()
                    paused = recorder.meta['capturePausedAt']
                    self.assertEqual(_clean_vertex_meta(dict(recorder.meta, ended=paused + 15))['ended'], paused)
                    recorder.feed(self._iracing_row(), 11.0)
                    self.assertNotIn('capturePausedAt', recorder.meta)
                    self.assertEqual(_clean_vertex_meta(dict(recorder.meta, ended=paused + 15))['ended'], paused + 15)
            finally:
                runtime.close()

    def test_guest_session_blocks_auto_recording_and_triggers_throttled_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime, obs, data_dir = self._make_runtime(tmp)
            try:
                runtime.hub_sync._request_json = lambda *a, **kw: {
                    'ok': True,
                    'active_reservation_id': 'res-guest-1',
                    'active_pilot_name': 'Invitado 18',
                    'is_member_session': False,
                }
                res = runtime.hub_sync.send_heartbeat()
                self.assertFalse(res['is_member_session'])
                self.assertFalse(runtime.hub_sync.allows_auto_recording())

                # Simulate driving packets under guest session -> OBS & recorder must stay idle
                runtime.hub_sync._hb_wakeup.clear()
                with runtime.lock:
                    runtime.recorder.feed(self._iracing_row(10.0), wall=10.0)
                    self.assertIsNone(runtime.recorder.meta)
                    self.assertFalse(obs.owned)
                    self.assertEqual(len(list(data_dir.glob('*.jsonl'))), 0)
                    # Immediate on-demand refresh wakeup should have been signaled once
                    self.assertTrue(runtime.hub_sync._hb_wakeup.is_set())

                    # Second rapid packet within throttle window does not re-trigger
                    runtime.hub_sync._hb_wakeup.clear()
                    self.assertFalse(runtime.hub_sync.trigger_refresh_if_needed(min_interval=3.0))
                    self.assertFalse(runtime.hub_sync._hb_wakeup.is_set())
            finally:
                runtime.close()

    def test_member_session_records_and_stops_when_ended_or_switched_or_survives_network_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            runtime, obs, data_dir = self._make_runtime(tmp)
            try:
                state = {
                    'resp': {
                        'ok': True,
                        'active_reservation_id': 'res-member-1',
                        'active_pilot_name': 'Sebas',
                        'is_member_session': True,
                    },
                    'fail': False,
                }

                def fake_hb(*_a, **_kw):
                    if state['fail']:
                        raise OSError('temporary network glitch')
                    return dict(state['resp'])

                runtime.hub_sync._request_json = fake_hb
                runtime.hub_sync.send_heartbeat()
                self.assertTrue(runtime.hub_sync.allows_auto_recording())

                # Start member driving -> recorder opens session and tracks reservation id
                with runtime.lock:
                    runtime.recorder.feed(self._iracing_row(1.0), wall=1.0)
                    self.assertIsNotNone(runtime.recorder.meta)
                    sid = runtime.recorder.meta['id']
                    self.assertEqual(runtime._recording_reservation_id, 'res-member-1')

                # Transient network error on heartbeat MUST NOT stop active member recording
                state['fail'] = True
                self.assertIsNone(runtime.hub_sync.send_heartbeat())
                self.assertTrue(runtime.hub_sync.allows_auto_recording())
                self.assertTrue(runtime.pending.empty())

                # Recover network with same member -> stays recording
                state['fail'] = False
                runtime.hub_sync.send_heartbeat()
                self.assertTrue(runtime.pending.empty())

                # Member session closes in Boxes (is_member_session=False) -> queues finish_recording
                state['resp'] = {
                    'ok': True,
                    'active_reservation_id': None,
                    'active_pilot_name': None,
                    'is_member_session': False,
                }
                runtime.hub_sync.send_heartbeat()
                task = runtime.pending.get_nowait()
                self.assertEqual(task, ('finish_recording', 'hub-session-ended', sid, 'res-member-1'))
                # Process the queued task just as Runtime.run() does
                with runtime.lock:
                    runtime._drain_pending_finish()
                self.assertIsNone(runtime.recorder.meta)
                self.assertIsNone(runtime._recording_reservation_id)
                self.assertTrue((data_dir / f'{sid}.json').is_file())

                # Start second session for reservation A, then switch directly to reservation B -> finishes A
                state['resp'] = {
                    'ok': True,
                    'active_reservation_id': 'res-member-A',
                    'active_pilot_name': 'Piloto A',
                    'is_member_session': True,
                }
                runtime.hub_sync.send_heartbeat()
                with runtime.lock:
                    runtime.recorder.feed(self._iracing_row(20.0), wall=20.0)
                    sid_a = runtime.recorder.meta['id']
                    self.assertEqual(runtime._recording_reservation_id, 'res-member-A')

                state['resp'] = {
                    'ok': True,
                    'active_reservation_id': 'res-member-B',
                    'active_pilot_name': 'Piloto B',
                    'is_member_session': True,
                }
                runtime.hub_sync.send_heartbeat()
                switch_task = runtime.pending.get_nowait()
                self.assertEqual(switch_task, ('finish_recording', 'hub-session-ended', sid_a, 'res-member-A'))
            finally:
                runtime.close()


if __name__ == '__main__':
    unittest.main()
