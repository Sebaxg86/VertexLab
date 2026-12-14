import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import win_autostart
from connect_config import ConnectConfig
from connect_service import ConnectRuntime
from edition import CENTER, PERSONAL
from test_racelab import FakeOBS


class AutostartObsOBS(FakeOBS):
    def __init__(self, fail_connect=False):
        super().__init__()
        self.enabled = False
        self.ws = None
        self.fail_connect = fail_connect
        self.connect_attempts = 0
        self.apply_calls = 0

    def connect(self, port=4455, password=''):
        self.connect_attempts += 1
        if self.fail_connect:
            raise ValueError('OBS offline')
        self.port = port
        self.enabled = True
        self.ws = object()

    def disconnect(self):
        self.ws = None

    def inspect_setup(self, streaming_preset=False):
        return dict(allOk=True, hasErrors=False, checks=[])

    def apply_recommended_output(self, target_720p30=False):
        self.apply_calls += 1
        return dict(allOk=True, hasErrors=False, checks=[])


class WinAutostartTests(unittest.TestCase):
    def test_startup_registry_names_and_minimized_command(self):
        self.assertEqual(win_autostart.startup_registry_name(CENTER), 'VertexConnectCenter')
        self.assertEqual(win_autostart.startup_registry_name(PERSONAL), 'VertexConnect')
        cmd = win_autostart.startup_command(exe_path=r'C:\Program Files\VertexConnect Center\VertexConnectCenter.exe')
        self.assertTrue(cmd.endswith('VertexConnectCenter.exe" --minimized'))

    def test_launch_obs_background_spawns_with_tray_flags_and_exe_cwd(self):
        with tempfile.TemporaryDirectory() as tmp:
            obs_exe = Path(tmp) / 'obs64.exe'
            obs_exe.write_text('stub', encoding='utf-8')
            with patch('win_autostart.is_obs_running', return_value=False), \
                 patch('win_autostart.find_obs_executable', return_value=obs_exe), \
                 patch('win_autostart.ensure_obs_first_run_ready') as prep_ini, \
                 patch('win_autostart.ensure_obs_websocket_enabled') as prep_ws, \
                 patch('win_autostart.subprocess.Popen') as popen:
                res = win_autostart.launch_obs_background(str(obs_exe))
                self.assertTrue(res['launched'])
                self.assertEqual(res['path'], str(obs_exe))
                prep_ini.assert_called_once()
                prep_ws.assert_called_once_with(port=4455)
                popen.assert_called_once()
                args = popen.call_args.args[0]
                self.assertEqual(args[0], str(obs_exe))
                self.assertIn('--minimize-to-tray', args)
                self.assertIn('--disable-shutdown-check', args)
                self.assertEqual(popen.call_args.kwargs['cwd'], str(obs_exe.parent))

    def test_launch_obs_background_skips_when_already_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            obs_exe = Path(tmp) / 'obs64.exe'
            obs_exe.write_text('stub', encoding='utf-8')
            with patch('win_autostart.is_obs_running', return_value=True), \
                 patch('win_autostart.find_obs_executable', return_value=obs_exe), \
                 patch('win_autostart.subprocess.Popen') as popen:
                res = win_autostart.launch_obs_background(str(obs_exe))
                self.assertFalse(res['launched'])
                self.assertTrue(res['alreadyRunning'])
                popen.assert_not_called()

    def test_connect_startup_command_and_restore_background_obs_launch(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = ConnectConfig(Path(tmp) / 'connect.json', Path(tmp) / 'sessions')
            cfg.save(complete=True, telemetryOnly=False, obsPort=4455, autoLaunchObs=True)
            obs = AutostartObsOBS(fail_connect=True)
            with patch('connect_service.current_edition', return_value=CENTER), \
                 patch('connect_service.is_startup_enabled', return_value=False), \
                 patch('connect_service.set_startup_enabled', return_value=True) as set_win, \
                 patch('connect_service.find_obs_executable', return_value=Path(r'C:\OBS\obs64.exe')), \
                 patch('connect_service.launch_obs_background', return_value=dict(launched=True, path=r'C:\OBS\obs64.exe')) as launch_obs, \
                 patch('connect_config.protect_password', return_value=''), \
                 patch('connect_service.ConnectRuntime.start_iracing'):
                runtime = ConnectRuntime(cfg, obs)
                try:
                    runtime.restore()
                    self.assertEqual(obs.connect_attempts, 1)
                    launch_obs.assert_called_once()

                    # Configure Windows startup via command
                    runtime.execute('connect/startup', {'launchWithWindows': True, 'autoLaunchObs': True})
                    set_win.assert_called_once_with(CENTER, True)
                    self.assertTrue(cfg.values['launchWithWindows'])
                    self.assertTrue(cfg.values['autoLaunchObs'])

                    # Once OBS opens, helper reconnects and arming updates automatically.
                    obs.fail_connect = False
                    self.assertTrue(runtime._connect_saved_obs(allow_launch=False))
                    self.assertIsNotNone(obs.ws)
                    self.assertEqual(obs.apply_calls, 1)
                finally:
                    runtime.close()

    def test_ensure_obs_websocket_enabled_creates_and_preserves_existing(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / 'obs-websocket' / 'config.json'
            created = win_autostart.ensure_obs_websocket_enabled(port=4455, config_path=cfg_path)
            self.assertTrue(created['updated'])
            self.assertTrue(created['enabled'])
            saved = json.loads(cfg_path.read_text(encoding='utf-8'))
            self.assertTrue(saved['server_enabled'])
            self.assertEqual(saved['server_port'], 4455)
            self.assertFalse(saved['auth_required'])
            self.assertFalse(saved['alerts_enabled'])

            # Custom enabled config stays untouched.
            saved['server_port'] = 4466
            saved['server_password'] = 'keepme'
            cfg_path.write_text(json.dumps(saved), encoding='utf-8')
            second = win_autostart.ensure_obs_websocket_enabled(port=4455, config_path=cfg_path)
            self.assertFalse(second['updated'])
            after = json.loads(cfg_path.read_text(encoding='utf-8'))
            self.assertEqual(after['server_port'], 4466)
            self.assertEqual(after['server_password'], 'keepme')

    def test_ensure_obs_websocket_enabled_clears_default_generated_password(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / 'obs-websocket' / 'config.json'
            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            cfg_path.write_text(json.dumps({
                'server_enabled': False,
                'server_port': 4455,
                'auth_required': True,
                'server_password': 'RandomObsDefaultPassword123',
            }), encoding='utf-8')
            res = win_autostart.ensure_obs_websocket_enabled(port=4455, config_path=cfg_path)
            self.assertTrue(res['updated'])
            saved = json.loads(cfg_path.read_text(encoding='utf-8'))
            self.assertTrue(saved['server_enabled'])
            self.assertFalse(saved['auth_required'])
            self.assertEqual(saved['server_password'], '')
            self.assertEqual(win_autostart.read_obs_websocket_config(config_path=cfg_path), (False, '', 4455))

    def test_ensure_obs_first_run_ready_seeds_user_and_global_ini_without_overwriting_existing(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            obs_dir = Path(tmp) / 'obs-studio'
            res = win_autostart.ensure_obs_first_run_ready(config_dir=obs_dir)
            self.assertTrue(res['updated'])
            self.assertEqual(len(res['paths']), 3)
            for name in ('user.ini', 'global.ini'):
                text = (obs_dir / name).read_text(encoding='utf-8')
                self.assertIn('[General]\nFirstRun=true', text)
                self.assertIn('[BasicWindow]\nSysTrayEnabled=true', text)
            basic_text = (obs_dir / 'basic' / 'profiles' / 'Untitled' / 'basic.ini').read_text(encoding='utf-8')
            self.assertIn('Mode=Advanced', basic_text)
            self.assertIn('RecFormat2=hybrid_mp4', basic_text)
            self.assertIn('RecEncoder=obs_x264', basic_text)
            self.assertIn('Track1Bitrate=128', basic_text)
            self.assertIn('OutputCX=1280', basic_text)
            self.assertIn('OutputCY=720', basic_text)
            self.assertIn('FPSCommon=30', basic_text)
            enc_json = json.loads((obs_dir / 'basic' / 'profiles' / 'Untitled' / 'recordEncoder.json').read_text(encoding='utf-8'))
            self.assertEqual(enc_json['rate_control'], 'CBR')
            self.assertEqual(enc_json['bitrate'], 3500)
            self.assertEqual(enc_json['keyint_sec'], 2)

            # Existing custom values and other sections stay untouched; missing keys are added cleanly.
            (obs_dir / 'user.ini').write_text(
                '[General]\nFirstRun=false\nCustomKey=KeepValue\n\n[BasicWindow]\nGeometry=AAAA\n',
                encoding='utf-8',
            )
            (obs_dir / 'global.ini').unlink()
            second = win_autostart.ensure_obs_first_run_ready(config_dir=obs_dir)
            self.assertTrue(second['updated'])
            user_text = (obs_dir / 'user.ini').read_text(encoding='utf-8')
            self.assertIn('FirstRun=false', user_text)
            self.assertNotIn('FirstRun=true', user_text)
            self.assertIn('CustomKey=KeepValue', user_text)
            self.assertIn('SysTrayEnabled=true', user_text)
            self.assertIn('Geometry=AAAA', user_text)

            # Third call is an idempotent no-op.
            third = win_autostart.ensure_obs_first_run_ready(config_dir=obs_dir)
            self.assertFalse(third['updated'])
            self.assertEqual(third['paths'], [])

    def test_center_brand_new_pc_auto_launches_obs_and_auto_completes_setup_without_wizard(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = ConnectConfig(Path(tmp) / 'connect.json', Path(tmp) / 'sessions')
            self.assertFalse(cfg.values['complete'])
            obs = AutostartObsOBS(fail_connect=True)
            with patch('connect_service.current_edition', return_value=CENTER), \
                 patch('connect_service.is_startup_enabled', return_value=True), \
                 patch('connect_service.find_obs_executable', return_value=Path(r'C:\OBS\obs64.exe')), \
                 patch('connect_service.launch_obs_background', return_value=dict(launched=True, path=r'C:\OBS\obs64.exe')) as launch_obs, \
                 patch('connect_config.protect_password', return_value=''), \
                 patch('connect_service.ConnectRuntime.start_iracing'):
                runtime = ConnectRuntime(cfg, obs)
                try:
                    runtime.restore()
                    launch_obs.assert_called_once()
                    self.assertIsNone(runtime.setup_error)
                    st = runtime.status()['connect']
                    self.assertTrue(st['obsLaunching'])
                    self.assertFalse(st['complete'])

                    # OBS finishes starting -> connects, configures 720p30 + scene, auto-completes and arms.
                    obs.fail_connect = False
                    self.assertTrue(runtime._connect_saved_obs(allow_launch=True))
                    runtime.recorder.auto = runtime.ready() and runtime.config.values['auto']
                    runtime.recorder.mode = 'armed' if runtime.recorder.auto else 'idle'

                    self.assertTrue(cfg.values['complete'])
                    self.assertTrue(cfg.values['auto'])
                    self.assertFalse(cfg.values['telemetryOnly'])
                    self.assertEqual(obs.apply_calls, 1)
                    self.assertTrue(runtime.ready())
                    self.assertEqual(runtime.recorder.mode, 'armed')
                    self.assertFalse(runtime.status()['connect']['obsLaunching'])
                finally:
                    runtime.close()

    def test_personal_edition_does_not_auto_launch_or_autocomplete_before_wizard(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = ConnectConfig(Path(tmp) / 'connect.json', Path(tmp) / 'sessions')
            obs = AutostartObsOBS(fail_connect=False)
            with patch('connect_service.current_edition', return_value=PERSONAL), \
                 patch('connect_service.is_startup_enabled', return_value=False), \
                 patch('connect_service.find_obs_executable', return_value=Path(r'C:\OBS\obs64.exe')), \
                 patch('connect_service.launch_obs_background') as launch_obs, \
                 patch('connect_service.ConnectRuntime.start_iracing'):
                runtime = ConnectRuntime(cfg, obs)
                try:
                    runtime.restore()
                    launch_obs.assert_not_called()
                    self.assertEqual(obs.connect_attempts, 0)
                    self.assertFalse(cfg.values['complete'])
                    self.assertFalse(runtime.ready())
                finally:
                    runtime.close()

    def test_write_obs_center_bitrate_preset_prefers_nvenc_and_falls_back_to_zerolatency_x264(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            obs_dir = Path(tmp) / 'obs-studio'
            prof = obs_dir / 'basic' / 'profiles' / 'Untitled'
            prof.mkdir(parents=True, exist_ok=True)
            (prof / 'basic.ini').write_text('[Output]\nMode=Advanced\n\n[AdvOut]\nRecEncoder=obs_x264\n', encoding='utf-8')

            res_nvenc = win_autostart.write_obs_center_bitrate_preset(
                config_dir=obs_dir,
                profile_dir_name='Untitled',
                nvenc_available=True,
            )
            self.assertEqual(res_nvenc['encoder'], 'jim_nvenc')
            self.assertIn('RecEncoder=jim_nvenc', (prof / 'basic.ini').read_text(encoding='utf-8'))
            enc_nvenc = json.loads((prof / 'recordEncoder.json').read_text(encoding='utf-8'))
            self.assertEqual(enc_nvenc['lookahead'], False)
            self.assertEqual(enc_nvenc['bf'], 0)
            self.assertEqual(enc_nvenc['keyint_sec'], 2)

            (prof / 'basic.ini').write_text('[Output]\nMode=Simple\n\n[AdvOut]\nRecEncoder=obs_x264\n', encoding='utf-8')
            res_x264 = win_autostart.write_obs_center_bitrate_preset(
                config_dir=obs_dir,
                profile_dir_name='Untitled',
                nvenc_available=False,
            )
            self.assertEqual(res_x264['encoder'], 'obs_x264')
            enc_x264 = json.loads((prof / 'recordEncoder.json').read_text(encoding='utf-8'))
            self.assertEqual(enc_x264['tune'], 'zerolatency')
            self.assertIn('bframes=0', enc_x264['x264opts'])


if __name__ == '__main__':
    unittest.main()
