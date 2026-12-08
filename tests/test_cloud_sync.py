import gzip
import json
import tempfile
import unittest
import urllib.parse
from pathlib import Path

from cloud_sync import CloudError, CloudSyncService


class FakeCloudTransport:
    """In-memory mock for Supabase REST/Edge Functions and Google Drive API v3."""

    def __init__(self):
        self.files = {}
        self.uploads = {}
        self.rows = {}
        self.profile = {
            'id': 'user-123',
            'email': 'driver@example.com',
            'drive_connected': True,
            'drive_email': 'driver@gmail.com',
            'drive_root_folder_id': 'root_folder_1234',
            'drive_root_folder_name': 'VertexLab',
        }
        self.next_id = 1
        self.deleted_drive_ids = []

    def _new_id(self, prefix='drv'):
        self.next_id += 1
        return f'{prefix}_{self.next_id:08d}'

    def __call__(self, url, method='GET', headers=None, data=None, timeout=30):
        headers = headers or {}
        if '/functions/v1/drive-auth' in url:
            body = json.loads(data.decode('utf-8'))
            action = body.get('action')
            if action == 'token':
                return 200, {}, json.dumps({
                    'connected': True,
                    'accessToken': 'ya29.fake-drive-token',
                    'expiresIn': 3600,
                    'driveEmail': self.profile['drive_email'],
                    'driveRootFolderId': self.profile['drive_root_folder_id'],
                    'driveRootFolderName': self.profile['drive_root_folder_name'],
                }).encode('utf-8')
            if action == 'folder':
                self.profile['drive_root_folder_id'] = body['folderId']
                self.profile['drive_root_folder_name'] = body['folderName']
                return 200, {}, json.dumps({
                    'ok': True,
                    'driveRootFolderId': body['folderId'],
                    'driveRootFolderName': body['folderName'],
                }).encode('utf-8')
            if action == 'disconnect':
                self.profile['drive_connected'] = False
                return 200, {}, json.dumps({'connected': False}).encode('utf-8')

        if '/upload/drive/v3/files' in url and method == 'POST':
            meta = json.loads(data.decode('utf-8'))
            session_url = f'https://upload.fake/{self._new_id("up")}'
            self.uploads[session_url] = {'meta': meta, 'chunks': bytearray()}
            return 200, {'Location': session_url}, b''

        if url.startswith('https://upload.fake/') and method == 'PUT':
            slot = self.uploads[url]
            slot['chunks'].extend(data or b'')
            content_range = headers.get('Content-Range', '')
            if content_range:
                _, span = content_range.split(' ')
                bounds, total = span.split('/')
                _, end = bounds.split('-')
                if int(end) + 1 < int(total):
                    return 308, {}, b''
            fid = self._new_id('file')
            self.files[fid] = {'meta': slot['meta'], 'bytes': bytes(slot['chunks'])}
            return 200, {}, json.dumps({'id': fid, 'name': slot['meta']['name'], 'size': len(slot['chunks'])}).encode('utf-8')

        if '/drive/v3/files' in url and method == 'POST':
            meta = json.loads(data.decode('utf-8'))
            fid = self._new_id('dir')
            self.files[fid] = {'meta': meta, 'bytes': b''}
            return 200, {}, json.dumps({'id': fid, 'name': meta['name']}).encode('utf-8')

        if '/drive/v3/files/' in url and 'alt=media' in url and method == 'GET':
            fid = url.split('/drive/v3/files/')[1].split('?')[0]
            payload = self.files[fid]['bytes']
            if 'Range' in headers:
                start_s, end_s = headers['Range'].replace('bytes=', '').split('-')
                start, end = int(start_s), int(end_s)
                return 206, {'Content-Range': f'bytes {start}-{end}/{len(payload)}'}, payload[start:end + 1]
            return 200, {}, payload

        if '/drive/v3/files/' in url and method == 'DELETE':
            fid = url.split('/drive/v3/files/')[1].split('?')[0]
            self.deleted_drive_ids.append(fid)
            self.files.pop(fid, None)
            return 204, {}, b''

        if '/rest/v1/cloud_sessions' in url:
            if method == 'POST':
                row = json.loads(data.decode('utf-8'))
                self.rows[row['id']] = row
                return 201, {}, json.dumps([row]).encode('utf-8')
            if method == 'GET':
                return 200, {}, json.dumps(list(self.rows.values())).encode('utf-8')
            if method == 'PATCH':
                sid = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)['id'][0].removeprefix('eq.')
                self.rows[sid].update(json.loads(data.decode('utf-8')))
                return 200, {}, json.dumps([self.rows[sid]]).encode('utf-8')
            if method == 'DELETE':
                sid = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)['id'][0].removeprefix('eq.')
                self.rows.pop(sid, None)
                return 204, {}, b''

        return 404, {}, b'{}'


class CloudSyncTests(unittest.TestCase):
    def _make_session(self, directory, sid='0123456789abcdef0123456789abcdef', with_video=True):
        directory = Path(directory)
        video_path = None
        if with_video:
            video_path = directory / 'obs-capture.mp4'
            video_path.write_bytes(b'FAKE-MP4-HEADER-' + bytes(range(256)) * 2048)
        meta = {
            'id': sid,
            'name': 'Monza Test',
            'created': 1700000000.0,
            'ended': 1700000120.0,
            'duration': 120.0,
            'offset': 0.15,
            'version': 2,
            'carOrdinal': 123,
            'carClass': 4,
            'carPI': 800,
            'automatic': True,
            'featured': True,
            'syncSegments': [{'tStart': 0.0, 'tEnd': 10.0, 'videoStart': 0.0}],
            'videoPath': str(video_path) if video_path else None,
        }
        rows = [
            {'t': 0.0, 'timestamp': 1000, 'lap': 0, 'x': 0.0, 'z': 0.0, 'speed': 10.0},
            {'t': 1.0, 'timestamp': 2000, 'lap': 0, 'x': 15.0, 'z': 5.0, 'speed': 30.0},
            {'t': 2.0, 'timestamp': 3000, 'lap': 1, 'x': 30.0, 'z': 15.0, 'speed': 40.0},
        ]
        (directory / f'{sid}.json').write_text(json.dumps(meta), encoding='utf-8')
        (directory / f'{sid}.jsonl').write_text('\n'.join(json.dumps(r) for r in rows) + '\n', encoding='utf-8')
        return sid, video_path

    def test_sync_uploads_components_and_downloads_without_duplicating(self):
        transport = FakeCloudTransport()
        service = CloudSyncService('https://demo.supabase.co', 'anon-key', http=transport)
        service.set_session('user-jwt', {'id': 'user-123', 'email': 'driver@example.com'}, dict(transport.profile))

        with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as dst_dir:
            sid, video_path = self._make_session(src_dir)
            row = service.sync_session(src_dir, sid)

            self.assertEqual(row['id'], sid)
            self.assertEqual(row['telemetry_encoding'], 'gzip')
            self.assertEqual(row['video_size'], video_path.stat().st_size)
            self.assertIn(row['drive_meta_file_id'], transport.files)
            self.assertIn(row['drive_telemetry_file_id'], transport.files)
            self.assertIn(row['drive_video_file_id'], transport.files)

            # Telemetry uploaded gzip-compressed
            decompressed = gzip.decompress(transport.files[row['drive_telemetry_file_id']]['bytes']).decode('utf-8')
            self.assertEqual(len(decompressed.strip().splitlines()), 3)

            # Download to a second device
            dl = service.download_session(dst_dir, row)
            self.assertFalse(dl['alreadyLocal'])
            self.assertTrue(dl['hasVideo'])
            self.assertTrue((Path(dst_dir) / f'{sid}.json').is_file())
            self.assertTrue((Path(dst_dir) / f'{sid}.jsonl').is_file())
            self.assertTrue((Path(dst_dir) / f'{sid}.mp4').is_file())
            self.assertEqual((Path(dst_dir) / f'{sid}.mp4').read_bytes(), video_path.read_bytes())

            # Second download does not duplicate files
            dl2 = service.download_session(dst_dir, row)
            self.assertTrue(dl2['alreadyLocal'])

            # Delete from cloud removes Drive folder and Supabase row
            service.delete_cloud_session(sid, row['drive_folder_id'])
            self.assertIn(row['drive_folder_id'], transport.deleted_drive_ids)
            self.assertEqual(service.list_cloud_sessions(), [])

    def test_sync_rejects_active_unended_v2_session(self):
        transport = FakeCloudTransport()
        service = CloudSyncService('https://demo.supabase.co', 'anon-key', http=transport)
        service.set_session('user-jwt', {'id': 'user-123'}, dict(transport.profile))

        with tempfile.TemporaryDirectory() as src_dir:
            sid, _ = self._make_session(src_dir, with_video=False)
            meta_path = Path(src_dir) / f'{sid}.json'
            meta = json.loads(meta_path.read_text(encoding='utf-8'))
            meta['ended'] = None
            meta_path.write_text(json.dumps(meta), encoding='utf-8')
            with self.assertRaises(CloudError):
                service.sync_session(src_dir, sid)


class DownloadRangeTests(unittest.TestCase):
    def test_invalid_range_leaves_existing_file_untouched(self):
        from cloud_sync import DriveClient
        for response in [(200, {}, b'abcdefgh'),
                         (206, {'Content-Range': 'bytes 0-3/8'}, b'ab'),
                         (206, {'Content-Range': 'bytes 4-7/8'}, b'abcd')]:
            with tempfile.TemporaryDirectory() as directory:
                target = Path(directory) / 'video.mp4'
                target.write_bytes(b'original')
                client = DriveClient('test-token', http=lambda *a, **kw: response)
                with self.assertRaises(CloudError):
                    client.download_file('abcdefghijk', target, total_size=8, chunk_size=4)
                self.assertEqual(target.read_bytes(), b'original')
                self.assertEqual(list(Path(directory).iterdir()), [target])


class DesktopCloudStreamingTests(unittest.TestCase):
    def test_desktop_server_reads_and_streams_cloud_only_session_with_range_and_metadata_sync(self):
        import threading
        import urllib.request
        from server import Runtime, ThreadingHTTPServer, handler_for

        transport = FakeCloudTransport()
        token_calls = []
        original_call = transport.__call__

        def transport_with_401(url, method='GET', headers=None, data=None, timeout=30):
            if '/functions/v1/drive-auth' in url:
                body = json.loads(data.decode('utf-8'))
                if body.get('action') == 'token':
                    token_calls.append(len(token_calls) + 1)
                    return 200, {}, json.dumps({
                        'connected': True,
                        'accessToken': f'ya29.token-{len(token_calls)}',
                        'expiresIn': 3600,
                        'driveEmail': transport.profile['drive_email'],
                        'driveRootFolderId': transport.profile['drive_root_folder_id'],
                        'driveRootFolderName': transport.profile['drive_root_folder_name'],
                    }).encode('utf-8')
            if '/drive/v3/files/' in url and 'alt=media' in url and (headers or {}).get('Authorization') == 'Bearer ya29.token-1':
                # Simulate an expired cached Drive token on the first attempt so 401 refresh retry is verified.
                if len(token_calls) == 1:
                    return 401, {}, json.dumps({'error': {'message': 'Invalid Credentials'}}).encode('utf-8')
            return original_call(url, method=method, headers=headers, data=data, timeout=timeout)

        uploader = CloudSyncService('https://demo.supabase.co', 'anon-key', http=transport)
        uploader.set_session('user-jwt', {'id': 'user-123', 'email': 'driver@example.com'}, dict(transport.profile))

        with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as desktop_dir:
            sid, video_path = CloudSyncTests()._make_session(src_dir)
            cloud_row = uploader.sync_session(src_dir, sid)
            expected_video = video_path.read_bytes()

            runtime = Runtime(desktop_dir)
            runtime.cloud = CloudSyncService('https://demo.supabase.co', 'anon-key', http=transport_with_401)
            runtime.cloud.set_session('user-jwt', {'id': 'user-123', 'email': 'driver@example.com'}, dict(transport.profile))
            runtime.cloud_sessions_cache[sid] = cloud_row

            httpd = ThreadingHTTPServer(('127.0.0.1', 0), handler_for(runtime))
            port = httpd.server_address[1]
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            base = f'http://127.0.0.1:{port}'
            try:
                # 1. Read cloud-only session in desktop mode (triggers 401 refresh retry cleanly)
                with urllib.request.urlopen(f'{base}/api/sessions/{sid}', timeout=5) as resp:
                    payload = json.loads(resp.read().decode('utf-8'))
                self.assertEqual(payload['meta']['id'], sid)
                self.assertEqual(payload['meta']['availability'], {'local': False, 'cloud': True})
                self.assertEqual(payload['meta']['videoPath'], 'streaming desde Google Drive')
                self.assertGreaterEqual(len(payload['laps']), 1)
                self.assertGreaterEqual(len(token_calls), 2)

                # 2. Stream cloud-only video with HTTP 206 Range request + HEAD support
                head_req = urllib.request.Request(f'{base}/api/video/{sid}', method='HEAD')
                with urllib.request.urlopen(head_req, timeout=5) as head_resp:
                    self.assertEqual(head_resp.status, 200)
                    self.assertEqual(head_resp.headers['Content-Length'], str(len(expected_video)))
                    self.assertEqual(head_resp.headers['Accept-Ranges'], 'bytes')

                range_req = urllib.request.Request(f'{base}/api/video/{sid}', headers={'Range': 'bytes=16-143'})
                with urllib.request.urlopen(range_req, timeout=5) as range_resp:
                    self.assertEqual(range_resp.status, 206)
                    self.assertEqual(range_resp.headers['Content-Range'], f'bytes 16-143/{len(expected_video)}')
                    self.assertEqual(range_resp.read(), expected_video[16:144])

                # 3. Feature + sync offset update Supabase cloud metadata for cloud-only session
                feat_req = urllib.request.Request(
                    f'{base}/api/feature/{sid}',
                    data=json.dumps({'featured': False}).encode('utf-8'),
                    headers={'Content-Type': 'application/json'},
                    method='POST',
                )
                with urllib.request.urlopen(feat_req, timeout=5) as feat_resp:
                    self.assertEqual(json.loads(feat_resp.read().decode('utf-8')), {'featured': False})
                self.assertFalse(transport.rows[sid]['featured'])

                sync_req = urllib.request.Request(
                    f'{base}/api/sync/{sid}',
                    data=json.dumps({'offset': 0.42}).encode('utf-8'),
                    headers={'Content-Type': 'application/json'},
                    method='POST',
                )
                with urllib.request.urlopen(sync_req, timeout=5) as sync_resp:
                    self.assertAlmostEqual(json.loads(sync_resp.read().decode('utf-8'))['offset'], 0.42)
                self.assertAlmostEqual(transport.rows[sid]['sync_offset'], 0.42)

                # 4. localOnly disconnect clears desktop state without calling drive-auth again
                disc_req = urllib.request.Request(
                    f'{base}/api/cloud/drive/disconnect',
                    data=json.dumps({'localOnly': True}).encode('utf-8'),
                    headers={'Content-Type': 'application/json'},
                    method='POST',
                )
                with urllib.request.urlopen(disc_req, timeout=5) as disc_resp:
                    self.assertEqual(json.loads(disc_resp.read().decode('utf-8')), {'connected': False})
                self.assertEqual(runtime.cloud_sessions_cache, {})
                self.assertTrue(transport.profile['drive_connected'])
            finally:
                httpd.shutdown()
                runtime.close()
                httpd.server_close()

    def test_iracing_cloud_sync_preserves_sim_car_track_brand_and_sanitizes_replays(self):
        from server import BRANDS, Runtime, car_name, resolve_brand

        transport = FakeCloudTransport()
        service = CloudSyncService('https://demo.supabase.co', 'anon-key', http=transport)
        service.set_session('user-jwt', {'id': 'user-123', 'email': 'driver@example.com'}, dict(transport.profile))

        sid = 'fedcba9876543210fedcba9876543210'
        with tempfile.TemporaryDirectory() as src_dir, tempfile.TemporaryDirectory() as dst_dir:
            src = Path(src_dir)
            meta = {
                'id': sid,
                'sim': 'iracing',
                'name': 'Offline Testing · Charlotte Motor Speedway · BMW M2 Racing (G87)',
                'created': 1700001000.0,
                'ended': 1700001180.0,
                'duration': 180.0,
                'offset': 0.0,
                'version': 2,
                'carOrdinal': 0,
                'carId': 216,
                'carName': 'BMW M2 Racing (G87)',
                'trackId': 554,
                'trackName': 'Charlotte Motor Speedway',
                'trackConfig': '2025 Roval',
                'sessionType': 'Offline Testing',
                'telemetrySource': 'ibt',
                'incidents': 2,
                'automatic': True,
                'featured': False,
                'syncSegments': [{'tStart': 0.0, 'tEnd': 10.0, 'videoStart': 0.0}],
                'replays': [{'name': 'charlotte.rpy', 'path': 'C:\\Users\\driver\\Documents\\iRacing\\replay\\charlotte.rpy', 'size': 4096}],
                'ibtPath': 'C:\\Users\\driver\\Documents\\iRacing\\telemetry\\secret.ibt',
                'videoPath': None,
            }
            rows = [
                {'t': 0.0, 'timestamp': 1000, 'lap': 0, 'x': 0.0, 'z': 0.0, 'speed': 20.0, 'sim': 'iracing', 'absActive': False},
                {'t': 1.0, 'timestamp': 2000, 'lap': 0, 'x': 25.0, 'z': 8.0, 'speed': 35.0, 'sim': 'iracing', 'absActive': True},
            ]
            (src / f'{sid}.json').write_text(json.dumps(meta), encoding='utf-8')
            (src / f'{sid}.jsonl').write_text('\n'.join(json.dumps(r) for r in rows) + '\n', encoding='utf-8')

            row = service.sync_session(
                src_dir, sid, car_name_fn=car_name, brands=BRANDS, brand_resolver=resolve_brand,
            )
            self.assertEqual(row['sim'], 'iracing')
            self.assertEqual(row['car_name'], 'BMW M2 Racing (G87)')
            self.assertEqual(row['car_id'], 216)
            self.assertEqual(row['brand'], 'BMW M')
            self.assertEqual(row['track_id'], 554)
            self.assertEqual(row['track_name'], 'Charlotte Motor Speedway')
            self.assertEqual(row['track_config'], '2025 Roval')
            self.assertEqual(row['session_type'], 'Offline Testing')
            self.assertEqual(row['telemetry_source'], 'ibt')
            self.assertEqual(row['incidents'], 2)

            # Uploaded Drive meta.json must sanitize local replay paths and omit ibtPath
            uploaded_meta = json.loads(transport.files[row['drive_meta_file_id']]['bytes'].decode('utf-8'))
            self.assertNotIn('ibtPath', uploaded_meta)
            self.assertEqual(uploaded_meta['replays'], [{'name': 'charlotte.rpy', 'size': 4096}])

            # Second device library lists cloud-only iRacing session with full structured metadata + brand emblem
            runtime = Runtime(dst_dir)
            try:
                runtime.cloud_sessions_cache[sid] = row
                lib = runtime.sessions(offset=0, limit=12, sim='iracing')
                self.assertEqual(lib['availableSims'], ['iracing'])
                self.assertEqual(len(lib['items']), 1)
                item = lib['items'][0]
                self.assertEqual(item['sim'], 'iracing')
                self.assertEqual(item['carName'], 'BMW M2 Racing (G87)')
                self.assertEqual(item['trackName'], 'Charlotte Motor Speedway')
                self.assertEqual(item['trackConfig'], '2025 Roval')
                self.assertEqual(item['sessionType'], 'Offline Testing')
                self.assertEqual(item['brand']['logo'], 'brand-bmw-m.png')
            finally:
                runtime.close()

    def test_refresh_cloud_index_backfills_stale_legacy_iracing_cloud_row(self):
        from server import Runtime

        transport = FakeCloudTransport()
        patch_calls = []
        original_call = transport.__call__

        def tracked(url, method='GET', headers=None, data=None, timeout=30):
            if '/rest/v1/cloud_sessions' in url and method == 'PATCH':
                patch_calls.append(json.loads(data.decode('utf-8')))
            return original_call(url, method=method, headers=headers, data=data, timeout=timeout)

        sid = '68bc23dfc1084d838de5cbfcdfef4c38'
        with tempfile.TemporaryDirectory() as data_dir, tempfile.TemporaryDirectory() as remote_dir:
            src = Path(data_dir)
            local_meta = {
                'id': sid,
                'sim': 'iracing',
                'name': 'Offline Testing · Charlotte Motor Speedway · BMW M2 Racing (G87)',
                'created': 1796759736.12,
                'ended': 1796760018.25,
                'duration': 272.51,
                'offset': 0.0,
                'version': 2,
                'carOrdinal': 0,
                'carId': 216,
                'carName': 'BMW M2 Racing (G87)',
                'trackId': 554,
                'trackName': 'Charlotte Motor Speedway',
                'trackConfig': '2025 Roval',
                'sessionType': 'Offline Testing',
                'telemetrySource': 'ibt',
                'incidents': 0,
                'automatic': True,
                'featured': False,
                'syncSegments': [{'tStart': 0.0, 'tEnd': 10.0, 'videoStart': 0.0}],
            }
            rows = [
                {'t': 0.0, 'timestamp': 1000, 'lap': 0, 'x': 0.0, 'z': 0.0, 'speed': 20.0, 'sim': 'iracing'},
                {'t': 1.0, 'timestamp': 2000, 'lap': 0, 'x': 25.0, 'z': 8.0, 'speed': 35.0, 'sim': 'iracing'},
            ]
            (src / f'{sid}.json').write_text(json.dumps(local_meta), encoding='utf-8')
            (src / f'{sid}.jsonl').write_text('\n'.join(json.dumps(r) for r in rows) + '\n', encoding='utf-8')

            # Simulate a pre-0.3.0 upload whose Drive meta.json has iRacing fields,
            # while the Supabase cloud_sessions row still has sim='fh6' & car_name='Vehículo #0'.
            meta_fid = transport._new_id('file')
            tel_fid = transport._new_id('file')
            transport.files[meta_fid] = {'meta': {'name': 'meta.json'}, 'bytes': json.dumps(local_meta).encode('utf-8')}
            transport.files[tel_fid] = {
                'meta': {'name': 'telemetry.jsonl.gz'},
                'bytes': gzip.compress(('\n'.join(json.dumps(r) for r in rows) + '\n').encode('utf-8')),
            }
            transport.rows[sid] = {
                'user_id': 'user-123',
                'id': sid,
                'sim': 'fh6',
                'name': local_meta['name'],
                'car_ordinal': 0,
                'car_id': None,
                'car_name': 'Vehículo #0',
                'brand': None,
                'track_id': None,
                'track_name': None,
                'track_config': None,
                'session_type': None,
                'telemetry_source': None,
                'incidents': None,
                'created_epoch': local_meta['created'],
                'drive_folder_id': 'dir_00000001',
                'drive_meta_file_id': meta_fid,
                'drive_telemetry_file_id': tel_fid,
                'telemetry_encoding': 'gzip',
            }

            # 1. On another PC without local copy, read_session ignores stale 'Vehículo #0'
            remote_rt = Runtime(remote_dir)
            try:
                remote_rt.cloud = CloudSyncService('https://demo.supabase.co', 'anon-key', http=tracked)
                remote_rt.cloud.set_session('user-jwt', {'id': 'user-123'}, dict(transport.profile))
                remote_rt.cloud_sessions_cache[sid] = dict(transport.rows[sid])
                opened = remote_rt.read_session(sid)
                self.assertEqual(opened['meta']['sim'], 'iracing')
                self.assertEqual(opened['meta']['carName'], 'BMW M2 Racing (G87)')
                self.assertEqual(opened['meta']['brand']['logo'], 'brand-bmw-m.png')
            finally:
                remote_rt.close()

            # 2. On the PC with the local copy, refresh_cloud_index heals Supabase in-place once
            runtime = Runtime(data_dir)
            try:
                runtime.cloud = CloudSyncService('https://demo.supabase.co', 'anon-key', http=tracked)
                runtime.cloud.set_session('user-jwt', {'id': 'user-123'}, dict(transport.profile))
                runtime.refresh_cloud_index()
                self.assertEqual(len(patch_calls), 1)
                healed = transport.rows[sid]
                self.assertEqual(healed['sim'], 'iracing')
                self.assertEqual(healed['car_name'], 'BMW M2 Racing (G87)')
                self.assertEqual(healed['car_id'], 216)
                self.assertEqual(healed['brand'], 'BMW M')
                self.assertEqual(healed['track_id'], 554)
                self.assertEqual(healed['track_name'], 'Charlotte Motor Speedway')
                self.assertEqual(healed['track_config'], '2025 Roval')
                self.assertEqual(healed['session_type'], 'Offline Testing')
                self.assertEqual(healed['telemetry_source'], 'ibt')
                self.assertEqual(healed['incidents'], 0)

                # Idempotent: second refresh triggers zero additional PATCH calls
                runtime.refresh_cloud_index()
                self.assertEqual(len(patch_calls), 1)
            finally:
                runtime.close()


if __name__ == '__main__':
    unittest.main()
