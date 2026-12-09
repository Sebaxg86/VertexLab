import base64
import hashlib
import json
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch
from obs_control import OBS


class _LoopbackObsSocket:
    def __init__(self, *, auth_password=None):
        self.auth_password = auth_password
        self.salt = 'salt-1'
        self.challenge = 'challenge-1'
        self.inbox = [
            json.dumps({
                'op': 0,
                'd': {
                    'obsWebSocketVersion': '5.5.0',
                    **({'authentication': {'salt': self.salt, 'challenge': self.challenge}} if auth_password is not None else {}),
                },
            })
        ]
        self.closed = False

    def send(self, raw):
        msg = json.loads(raw)
        op = msg.get('op')
        if op == 1:
            if self.auth_password is not None:
                secret = base64.b64encode(hashlib.sha256((self.auth_password + self.salt).encode()).digest()).decode()
                expected = base64.b64encode(hashlib.sha256((secret + self.challenge).encode()).digest()).decode()
                if (msg.get('d') or {}).get('authentication') != expected:
                    self.inbox.append('')
                    return
            self.inbox.append(json.dumps({'op': 2, 'd': {'negotiatedRpcVersion': 1}}))
        elif op == 6:
            rid = (msg.get('d') or {}).get('requestId')
            self.inbox.append(json.dumps({
                'op': 7,
                'd': {
                    'requestId': rid,
                    'requestStatus': {'result': True},
                    'responseData': {'outputActive': False, 'outputPaused': False},
                },
            }))

    def recv(self):
        return self.inbox.pop(0) if self.inbox else ''

    def close(self):
        self.closed = True


class OBSConnectionPresenceTests(unittest.TestCase):
    def test_read_only_probe_restores_the_capture_timeout(self):
        obs = OBS()
        socket = Mock()
        socket.gettimeout.return_value = 2
        obs.ws = socket
        obs.request = Mock(return_value={})
        self.assertTrue(obs.probe_connection())
        obs.request.assert_called_once_with('GetVersion')
        self.assertEqual(socket.settimeout.call_args_list, [call(.25), call(2)])
        self.assertIs(obs.ws, socket)

    def test_closed_obs_cannot_keep_a_green_connection_status(self):
        obs = OBS()
        socket = Mock()
        obs.ws = socket
        obs.request = Mock(side_effect=ValueError('closed'))
        self.assertFalse(obs.probe_connection())
        self.assertFalse(obs.status()['connected'])
        socket.close.assert_called_once()
        self.assertIn('OBS', obs.error)

    def test_connect_falls_back_to_ipv6_loopback_when_ipv4_is_refused(self):
        obs = OBS()
        seen_urls = []
        fake_sock = _LoopbackObsSocket()

        def fake_create_connection(url, **_kwargs):
            seen_urls.append(url)
            if url == 'ws://127.0.0.1:4455':
                raise ConnectionRefusedError('refused ipv4')
            return fake_sock

        with patch.dict(sys.modules, {'websocket': SimpleNamespace(create_connection=fake_create_connection)}):
            obs.connect(4455, '')

        self.assertEqual(seen_urls, ['ws://127.0.0.1:4455', 'ws://[::1]:4455'])
        self.assertTrue(obs.status()['connected'])
        self.assertIsNone(obs.error)

    def test_connect_refused_reports_port_and_keeps_existing_password(self):
        obs = OBS()
        obs.password = 'saved-secret'

        def always_refused(_url, **_kwargs):
            raise ConnectionRefusedError('refused')

        with patch.dict(sys.modules, {'websocket': SimpleNamespace(create_connection=always_refused)}):
            with self.assertRaises(ValueError) as ctx:
                obs.connect(4455, 'attempted-secret')

        self.assertIn('OBS', str(ctx.exception))
        self.assertIn('no responde en el puerto 4455', str(ctx.exception))
        self.assertEqual(obs.password, 'saved-secret')
        self.assertFalse(obs.status()['connected'])

    def test_connect_auth_rejection_and_whitespace_trim_retry(self):
        obs = OBS()

        def create_auth_socket(_url, **_kwargs):
            return _LoopbackObsSocket(auth_password='secret123')

        with patch.dict(sys.modules, {'websocket': SimpleNamespace(create_connection=create_auth_socket)}):
            with self.assertRaises(ValueError) as bad_ctx:
                obs.connect(4455, 'wrong-password')
            self.assertIn('OBS', str(bad_ctx.exception))
            self.assertIn('rechazó la contraseña', str(bad_ctx.exception))
            self.assertEqual(obs.password, '')

            obs.connect(4455, ' secret123 \n')

        self.assertTrue(obs.status()['connected'])
        self.assertEqual(obs.password, 'secret123')

    def test_connect_requires_password_when_obs_demands_auth(self):
        obs = OBS()

        def create_auth_socket(_url, **_kwargs):
            return _LoopbackObsSocket(auth_password='secret123')

        with patch.dict(sys.modules, {'websocket': SimpleNamespace(create_connection=create_auth_socket)}):
            with self.assertRaises(ValueError) as ctx:
                obs.connect(4455, '')

        self.assertIn('OBS', str(ctx.exception))
        self.assertIn('requiere contraseña', str(ctx.exception))

    def test_connect_falls_back_to_detected_lan_ip(self):
        obs = OBS()
        seen_urls = []
        seen_no_proxy = []
        fake_sock = _LoopbackObsSocket()

        def fake_create_connection(url, **kwargs):
            seen_urls.append(url)
            seen_no_proxy.append(kwargs.get('http_no_proxy'))
            if url in ('ws://127.0.0.1:4455', 'ws://[::1]:4455'):
                raise ConnectionRefusedError('loopback refused')
            return fake_sock

        with patch('obs_control._local_obs_hosts', return_value=['127.0.0.1', '::1', '192.168.1.213']):
            with patch.dict(sys.modules, {'websocket': SimpleNamespace(create_connection=fake_create_connection)}):
                obs.connect(4455, '')

        self.assertEqual(seen_urls, ['ws://127.0.0.1:4455', 'ws://[::1]:4455', 'ws://192.168.1.213:4455'])
        self.assertEqual(obs.host, '192.168.1.213')
        self.assertIn('192.168.1.213', seen_no_proxy[-1])
        self.assertTrue(obs.status()['connected'])
