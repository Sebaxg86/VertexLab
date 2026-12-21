import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from obs_control import OBS
from recorder import Recorder
from sims.schema import SIM_FH6, SIM_IRACING


class MockObsV5Socket:
    """In-memory OBS WebSocket v5 responder supporting profile params, scenes, and inputs."""

    def __init__(self, profile_params=None, scenes=None, scene_items=None, input_settings=None, current_scene='Escena', active=False):
        self.responses = [dict(op=0, d=dict(obsWebSocketVersion='5.6.3', rpcVersion=1))]
        self.sent = []
        self.profile_params = dict(profile_params or {})
        self.scenes = list(scenes if scenes is not None else [current_scene])
        self.scene_items = {k: list(v) for k, v in (scene_items or {}).items()}
        self.input_settings = dict(input_settings or {})
        self.item_transforms = {}
        self.current_scene = current_scene
        self.active = active
        self.paused = False
        self.input_kinds = ['game_capture', 'window_capture', 'wasapi_process_output_capture']
        self.video_settings = dict(
            baseWidth=1920,
            baseHeight=1080,
            outputWidth=1920,
            outputHeight=1080,
            fpsNumerator=60,
            fpsDenominator=1,
        )

    def send(self, raw):
        msg = json.loads(raw)
        self.sent.append(msg)
        if msg['op'] == 1:
            self.responses.append(dict(op=2, d=dict(negotiatedRpcVersion=1)))
            return
        if msg['op'] != 6:
            return
        req = msg['d']
        rtype = req['requestType']
        rdata = req.get('requestData') or {}
        resp = {}
        ok = True
        comment = ''

        if rtype == 'GetRecordStatus':
            resp = dict(outputActive=self.active, outputPaused=self.paused, outputDuration=1200, outputPath='rec.mp4')
        elif rtype == 'StartRecord':
            self.active = True
            self.paused = False
        elif rtype == 'StopRecord':
            self.active = False
            resp = dict(outputPath='rec.mp4')
        elif rtype == 'GetVersion':
            resp = dict(obsVersion='32.0.2', obsWebSocketVersion='5.6.3')
        elif rtype == 'GetVideoSettings':
            resp = dict(self.video_settings)
        elif rtype == 'SetVideoSettings':
            for key in ('baseWidth', 'baseHeight', 'outputWidth', 'outputHeight', 'fpsNumerator', 'fpsDenominator'):
                if key in rdata and rdata[key] is not None:
                    self.video_settings[key] = rdata[key]
            resp = {}
        elif rtype == 'GetProfileList':
            resp = dict(currentProfileName='Default', profiles=['Default'])
        elif rtype == 'GetProfileParameter':
            key = (rdata.get('parameterCategory'), rdata.get('parameterName'))
            val = self.profile_params.get(key)
            resp = dict(parameterValue=val, defaultParameterValue=None)
        elif rtype == 'SetProfileParameter':
            key = (rdata.get('parameterCategory'), rdata.get('parameterName'))
            self.profile_params[key] = rdata.get('parameterValue')
        elif rtype == 'GetSceneList':
            resp = dict(
                currentProgramSceneName=self.current_scene,
                scenes=[dict(sceneName=name, sceneIndex=idx) for idx, name in enumerate(self.scenes)],
            )
        elif rtype == 'GetCurrentProgramScene':
            resp = dict(currentProgramSceneName=self.current_scene)
        elif rtype == 'SetCurrentProgramScene':
            target = rdata.get('sceneName')
            if target not in self.scenes:
                ok = False
                comment = 'Scene not found'
            else:
                self.current_scene = target
        elif rtype == 'CreateScene':
            target = rdata.get('sceneName')
            if target and target not in self.scenes:
                self.scenes.append(target)
                self.scene_items.setdefault(target, [])
        elif rtype == 'GetSceneItemList':
            resp = dict(sceneItems=list(self.scene_items.get(rdata.get('sceneName'), [])))
        elif rtype == 'GetInputList':
            inputs = []
            seen = set()
            for items in self.scene_items.values():
                for it in items:
                    if it['sourceName'] not in seen:
                        seen.add(it['sourceName'])
                        inputs.append(dict(inputName=it['sourceName'], inputKind=it['inputKind']))
            resp = dict(inputs=inputs)
        elif rtype == 'GetInputKindList':
            resp = dict(inputKinds=list(self.input_kinds))
        elif rtype == 'GetInputSettings':
            name = rdata.get('inputName')
            resp = dict(inputSettings=dict(self.input_settings.get(name, {})))
        elif rtype == 'CreateInput':
            sname = rdata['sceneName']
            iname = rdata['inputName']
            ikind = rdata['inputKind']
            isettings = dict(rdata.get('inputSettings') or {})
            enabled = bool(rdata.get('sceneItemEnabled', True))
            item_id = len(self.scene_items.setdefault(sname, [])) + 1
            self.scene_items[sname].append(
                dict(sceneItemId=item_id, sourceName=iname, inputKind=ikind, sceneItemEnabled=enabled)
            )
            self.input_settings[iname] = isettings
            resp = dict(sceneItemId=item_id)
        elif rtype == 'SetSceneItemTransform':
            key = (rdata.get('sceneName'), int(rdata.get('sceneItemId', 0)))
            self.item_transforms[key] = dict(rdata.get('sceneItemTransform') or {})
            resp = {}
        else:
            ok = False
            comment = f'Unhandled {rtype}'

        self.responses.append(dict(
            op=7,
            d=dict(
                requestId=req['requestId'],
                requestStatus=dict(result=ok, comment=comment),
                responseData=resp,
            ),
        ))

    def recv(self):
        return json.dumps(self.responses.pop(0))

    def close(self):
        pass


class ObsSetupTests(unittest.TestCase):
    def _connect(self, fake):
        obs = OBS()
        obs.STATE_TIMEOUT = .05
        obs.STATE_POLL = .001
        obs.ANCHOR_INTERVAL = 0
        with patch('websocket.create_connection', return_value=fake):
            obs.connect(4455, '')
        return obs

    def test_detects_healthy_advanced_setup_and_dual_sim_scenes(self):
        fake = MockObsV5Socket(
            profile_params={
                ('Output', 'Mode'): 'Advanced',
                ('AdvOut', 'RecType'): 'Standard',
                ('AdvOut', 'RecFormat2'): 'hybrid_mp4',
                ('AdvOut', 'RecEncoder'): 'obs_nvenc_h264_tex',
            },
            scenes=['iRacing', 'Forza'],
            current_scene='iRacing',
            scene_items={
                'iRacing': [
                    dict(sourceName='iRacingCap', inputKind='game_capture', sceneItemEnabled=True),
                    dict(sourceName='iRacingAud', inputKind='wasapi_process_output_capture', sceneItemEnabled=True),
                ],
                'Forza': [
                    dict(sourceName='ForzaCap', inputKind='game_capture', sceneItemEnabled=True),
                ],
            },
            input_settings={
                'iRacingCap': {'capture_mode': 'window', 'window': 'iRacing.com Simulator:SimWinClass:iRacingSim64DX11.exe'},
                'ForzaCap': {'capture_mode': 'window', 'window': 'Forza Horizon 6:App:forzahorizon6.exe'},
            },
        )
        obs = self._connect(fake)
        setup = obs.inspect_setup()
        self.assertTrue(setup['allOk'])
        self.assertFalse(setup['hasErrors'])
        self.assertFalse(setup['canQuickFixOutput'])
        self.assertEqual(setup['suggestedScenes'], {SIM_IRACING: 'iRacing', SIM_FH6: 'Forza'})
        self.assertEqual(setup['recEncoderLabel'], 'NVENC H.264')
        self.assertEqual(obs.status()['setup']['currentScene'], 'iRacing')

    def test_flags_mkv_and_same_as_stream_then_fixes_and_creates_scene(self):
        fake = MockObsV5Socket(
            profile_params={
                ('Output', 'Mode'): 'Simple',
                ('SimpleOutput', 'RecFormat2'): 'mkv',
                ('SimpleOutput', 'RecQuality'): 'Stream',
                ('SimpleOutput', 'RecEncoder'): 'nvenc',
            },
            scenes=['Escena'],
            current_scene='Escena',
            scene_items={'Escena': []},
        )
        obs = self._connect(fake)
        setup = obs.inspect_setup()
        self.assertTrue(setup['hasErrors'])
        self.assertTrue(setup['canQuickFixOutput'])
        by_id = {c['id']: c for c in setup['checks']}
        self.assertEqual(by_id['format']['status'], 'error')
        self.assertEqual(by_id['encoder']['status'], 'error')
        self.assertEqual(by_id['scene']['status'], 'error')

        fixed = obs.apply_recommended_output()
        by_id_fixed = {c['id']: c for c in fixed['checks']}
        self.assertEqual(by_id_fixed['format']['status'], 'ok')
        self.assertEqual(by_id_fixed['encoder']['status'], 'ok')
        self.assertEqual(fake.profile_params[('SimpleOutput', 'RecFormat2')], 'hybrid_mp4')
        self.assertEqual(fake.profile_params[('SimpleOutput', 'RecQuality')], 'Small')

        created = obs.create_sim_scene(SIM_IRACING)
        self.assertEqual(created['sceneName'], 'VertexLab · iRacing')
        # Original scene is preserved, new scene is active with capture + audio.
        self.assertIn('Escena', fake.scenes)
        self.assertEqual(fake.current_scene, 'VertexLab · iRacing')
        self.assertTrue(created['setup']['allOk'])
        items = fake.scene_items['VertexLab · iRacing']
        kinds = [it['inputKind'] for it in items]
        self.assertIn('game_capture', kinds)
        self.assertIn('wasapi_process_output_capture', kinds)
        self.assertIn('iRacingSim64DX11.exe', fake.input_settings[items[0]['sourceName']]['window'])

    def test_recorder_auto_switches_obs_scene_for_simulator_before_recording(self):
        fake = MockObsV5Socket(
            scenes=['iRacing', 'Forza'],
            current_scene='iRacing',
        )
        obs = self._connect(fake)
        obs.sim_scenes = {SIM_IRACING: 'iRacing', SIM_FH6: 'Forza'}
        with tempfile.TemporaryDirectory() as tmp:
            rec = Recorder(Path(tmp), obs)
            rec.begin(wall=10.0, manual=True, sim=SIM_FH6)
            self.assertEqual(fake.current_scene, 'Forza')
            self.assertTrue(obs.owned)
            rec.finish('manual')
            self.assertFalse(obs.owned)

    def test_center_streaming_preset_applies_720p30_preserving_canvas_and_simple_nvenc(self):
        fake = MockObsV5Socket(
            profile_params={
                ('Output', 'Mode'): 'Simple',
                ('SimpleOutput', 'RecFormat2'): 'hybrid_mp4',
                ('SimpleOutput', 'RecQuality'): 'Large',
                ('SimpleOutput', 'RecEncoder'): 'nvenc',
            },
            scenes=['VertexLab · iRacing'],
            current_scene='VertexLab · iRacing',
            scene_items={
                'VertexLab · iRacing': [
                    dict(sourceName='iRacingCap', inputKind='game_capture', sceneItemEnabled=True),
                ],
            },
            input_settings={
                'iRacingCap': {'capture_mode': 'window', 'window': 'iRacing.com Simulator:SimWinClass:iRacingSim64DX11.exe'},
            },
        )
        obs = self._connect(fake)
        before = obs.inspect_setup(streaming_preset=True)
        by_id_before = {c['id']: c for c in before['checks']}
        self.assertEqual(by_id_before['video']['status'], 'warn')
        self.assertTrue(by_id_before['video']['fixable'])
        self.assertTrue(before['canQuickFixOutput'])

        with patch('obs_control.write_obs_center_bitrate_preset', return_value={}), \
             patch('win_autostart.has_nvidia_nvenc', return_value=False):
            after = obs.apply_recommended_output(target_720p30=True)
        by_id_after = {c['id']: c for c in after['checks']}
        self.assertEqual(by_id_after['video']['status'], 'ok')
        self.assertFalse(by_id_after['video']['fixable'])
        self.assertEqual(after['video']['width'], 1280)
        self.assertEqual(after['video']['height'], 720)
        self.assertEqual(after['video']['baseWidth'], 1920)
        self.assertEqual(after['video']['baseHeight'], 1080)
        self.assertEqual(after['video']['fps'], 30)
        self.assertEqual(fake.profile_params[('Output', 'Mode')], 'Advanced')
        self.assertEqual(fake.profile_params[('AdvOut', 'RecFormat2')], 'hybrid_mp4')
        self.assertEqual(fake.profile_params[('AdvOut', 'RecEncoder')], 'jim_nvenc')

    def test_center_preset_falls_back_to_x264_without_configured_or_detected_encoder(self):
        fake = MockObsV5Socket(profile_params={('Output', 'Mode'): 'Simple'})
        obs = self._connect(fake)
        with patch('obs_control.write_obs_center_bitrate_preset', return_value={}), \
             patch('win_autostart.has_nvidia_nvenc', return_value=False):
            obs.apply_recommended_output(target_720p30=True)
        self.assertEqual(fake.profile_params[('AdvOut', 'RecEncoder')], 'obs_x264')

    def test_center_runtime_auto_applies_720p30_preset_once(self):
        from unittest.mock import MagicMock
        from connect_config import ConnectConfig
        from connect_service import CENTER_OBS_STREAMING_PRESET, ConnectRuntime
        from edition import CENTER

        class FakeRuntimeOBS:
            def __init__(self):
                self.enabled = False
                self.ws = None
                self.owned = False
                self.external_recording = False
                self.error = None
                self.sim_scenes = {}
                self.apply_calls = []
                self.inspect_calls = []

            def connect(self, port=4455, password=''):
                self.enabled = True
                self.ws = object()

            def disconnect(self):
                self.ws = None

            def inspect_setup(self, streaming_preset=False):
                self.inspect_calls.append(streaming_preset)
                return dict(allOk=True, hasErrors=False, checks=[])

            def apply_recommended_output(self, target_720p30=False):
                self.apply_calls.append(target_720p30)
                return dict(allOk=True, hasErrors=False, checks=[])

        with tempfile.TemporaryDirectory() as tmp:
            cfg = ConnectConfig(Path(tmp) / 'connect.json', Path(tmp) / 'sessions')
            fake_obs = FakeRuntimeOBS()
            with patch('connect_service.current_edition', return_value=CENTER), \
                 patch('connect_service.protect_password', return_value='enc'), \
                 patch('connect_config.protect_password', return_value=''):
                runtime = ConnectRuntime(cfg, fake_obs)
                try:
                    runtime.command('connect/sim', {'simSource': 'iracing'})
                    runtime.forza_confirmed = True
                    runtime.iracing_confirmed = True
                    runtime.command('connect/obs', {'port': 4455, 'password': 'pw'})
                    self.assertEqual(fake_obs.apply_calls, [True])
                    self.assertEqual(cfg.values['obsStreamingPresetVersion'], CENTER_OBS_STREAMING_PRESET)
                    self.assertIn(True, fake_obs.inspect_calls)

                    # Second connect skips re-applying once version flag is saved.
                    runtime.command('connect/obs', {'port': 4455, 'password': 'pw'})
                    self.assertEqual(fake_obs.apply_calls, [True])
                finally:
                    runtime.hub_sync = MagicMock() if runtime.hub_sync is None else runtime.hub_sync
                    runtime.close()

    def test_auto_configure_center_fixes_triple_screen_canvas_creates_scene_and_centers_capture(self):
        fake = MockObsV5Socket(
            profile_params={
                ('Output', 'Mode'): 'Simple',
                ('SimpleOutput', 'RecFormat2'): 'mkv',
                ('SimpleOutput', 'RecQuality'): 'Stream',
                ('SimpleOutput', 'RecEncoder'): 'nvenc',
            },
            scenes=['Escena'],
            current_scene='Escena',
            scene_items={'Escena': []},
        )
        # Triple-screen iRacing canvas (5760x1080)
        fake.video_settings = dict(
            baseWidth=5760,
            baseHeight=1080,
            outputWidth=5760,
            outputHeight=1080,
            fpsNumerator=60,
            fpsDenominator=1,
        )
        obs = self._connect(fake)
        res = obs.auto_configure_center(SIM_IRACING)
        self.assertEqual(res['sceneName'], 'VertexLab · iRacing')
        self.assertEqual(res['alignedCount'], 1)
        self.assertEqual(fake.video_settings['baseWidth'], 1920)
        self.assertEqual(fake.video_settings['baseHeight'], 1080)
        self.assertEqual(fake.video_settings['outputWidth'], 1280)
        self.assertEqual(fake.video_settings['outputHeight'], 720)
        self.assertEqual(fake.video_settings['fpsNumerator'], 30)
        self.assertTrue(res['setup']['allOk'])
        self.assertIn(('VertexLab · iRacing', 1), fake.item_transforms)
        tx = fake.item_transforms[('VertexLab · iRacing', 1)]
        self.assertEqual(tx['alignment'], 5)
        self.assertEqual(tx['boundsType'], 'OBS_BOUNDS_SCALE_OUTER')
        self.assertEqual(tx['boundsAlignment'], 0)
        self.assertEqual(tx['boundsWidth'], 1920.0)
        self.assertEqual(tx['boundsHeight'], 1080.0)
        self.assertEqual(tx['positionX'], 0.0)
        self.assertEqual(tx['positionY'], 0.0)

    def test_obs_start_resets_owned_if_wait_state_times_out(self):
        fake = MockObsV5Socket(
            profile_params={('Output', 'Mode'): 'Simple', ('SimpleOutput', 'RecFormat2'): 'hybrid_mp4'},
            scenes=['Escena'],
            current_scene='Escena',
            active=False,
        )
        obs = self._connect(fake)
        real_wait = obs.wait_state

        def fail_start_only(active, *args, **kwargs):
            if active:
                raise ValueError('OBS no confirmó el inicio de la grabación')
            return real_wait(active, *args, **kwargs)

        with patch.object(obs, 'wait_state', side_effect=fail_start_only):
            with self.assertRaises(ValueError):
                obs.start()
        self.assertFalse(obs.owned)
        self.assertFalse(fake.active)

        # P0-04: if StopRecord confirmation also fails, keep owned=True for recovery
        fake2 = MockObsV5Socket(
            profile_params={('Output', 'Mode'): 'Simple', ('SimpleOutput', 'RecFormat2'): 'hybrid_mp4'},
            scenes=['Escena'],
            current_scene='Escena',
            active=False,
        )
        obs2 = self._connect(fake2)
        with patch.object(obs2, 'wait_state', side_effect=ValueError('OBS timeout')):
            with self.assertRaises(ValueError):
                obs2.start()
        self.assertTrue(obs2.owned)

    def test_obs_connect_falls_back_to_local_obs_websocket_password(self):
        obs = OBS()
        seen_passwords = []

        def fake_connect_once(port, password):
            seen_passwords.append(password)
            if not password:
                err = ValueError('OBS rechazó la autenticación')
                err._obs_stage = 'identify'
                err._obs_auth_required = True
                raise err
            obs.ws = object()
            return '127.0.0.1'

        with patch.object(obs, '_connect_once', side_effect=fake_connect_once), \
             patch('obs_control.read_obs_websocket_config', return_value=(True, 'LocalSecret99', 4455)):
            obs.connect(port=4455, password='')
        self.assertEqual(seen_passwords, ['', 'LocalSecret99'])
        self.assertEqual(obs.password, 'LocalSecret99')
        self.assertTrue(obs.enabled)


if __name__ == '__main__':
    unittest.main()
