"""Small OBS WebSocket v5 client; only controls recordings started by VertexLab."""
import base64
import hashlib
import json
import logging
import math
import os
import socket
import time
import uuid

from sims.schema import SIM_FH6, SIM_IRACING
from win_autostart import _pick_h264_encoder, read_obs_websocket_config, write_obs_center_bitrate_preset

CAPTURE_INPUT_KINDS = frozenset({
    'game_capture',
    'window_capture',
    'monitor_capture',
    'dxgicap',
    'screen_capture',
    'display_capture',
    'xcomposite_input',
})

SIM_CAPTURE_PRESETS = {
    SIM_IRACING: {
        'sceneName': 'VertexLab · iRacing',
        'videoName': 'iRacing · Juego',
        'audioName': 'iRacing · Audio',
        'window': 'iRacing.com Simulator:SimWinClass:iRacingSim64DX11.exe',
        'hints': ('iracingsim64', 'iracing'),
    },
    SIM_FH6: {
        'sceneName': 'VertexLab · Forza',
        'videoName': 'Forza Horizon 6 · Juego',
        'audioName': 'Forza Horizon 6 · Audio',
        'window': 'Forza Horizon 6:App:forzahorizon6.exe',
        'hints': ('forzahorizon6', 'forzahorizon', 'forza'),
    },
}


def _encoder_label(raw):
    text = str(raw or '').strip()
    low = text.lower()
    if not low or low == 'none':
        return 'Igual que transmisión'
    if 'nvenc' in low:
        if 'av1' in low:
            return 'NVENC AV1'
        if 'hevc' in low or 'h265' in low:
            return 'NVENC HEVC (H.265)'
        return 'NVENC H.264'
    if 'amd' in low or 'amf' in low:
        if 'av1' in low:
            return 'AMD AV1'
        if 'hevc' in low or 'h265' in low:
            return 'AMD HEVC (H.265)'
        return 'AMD H.264'
    if 'qsv' in low:
        if 'av1' in low:
            return 'QuickSync AV1'
        if 'hevc' in low or 'h265' in low:
            return 'QuickSync HEVC (H.265)'
        return 'QuickSync H.264'
    if 'x264' in low:
        return 'x264 (H.264)'
    if 'av1' in low:
        return f'{text} (AV1)'
    if 'hevc' in low or 'h265' in low:
        return f'{text} (HEVC)'
    return text


def _is_non_h264(raw):
    low = str(raw or '').strip().lower()
    return any(tok in low for tok in ('hevc', 'h265', 'av1'))


def _format_label(fmt):
    low = str(fmt or '').strip().lower()
    labels = {
        'hybrid_mp4': 'Hybrid MP4 (.mp4)',
        'mp4': 'MP4 clásico (.mp4)',
        'fragmented_mp4': 'Fragmented MP4 (.mp4)',
        'mkv': 'MKV (.mkv)',
        'flv': 'FLV (.flv)',
        'mov': 'MOV (.mov)',
        'mpegts': 'MPEG-TS (.ts)',
        'ts': 'TS (.ts)',
    }
    return labels.get(low, low.upper() if low else 'Desconocido')


def _match_sim_text(text):
    low = str(text or '').lower()
    if not low:
        return None
    for sim_id, preset in SIM_CAPTURE_PRESETS.items():
        if any(hint in low for hint in preset['hints']):
            return sim_id
    return None


def _unique_input_name(base, existing_names):
    if base not in existing_names:
        return base
    index = 2
    while f'{base} {index}' in existing_names:
        index += 1
    return f'{base} {index}'


def _ws_url(host, port):
    bracketed = f'[{host}]' if ':' in host and not host.startswith('[') else host
    return f'ws://{bracketed}:{port}'


def _local_obs_hosts(preferred=None):
    candidates = []
    if preferred:
        candidates.append(str(preferred).strip())
    candidates.extend(('127.0.0.1', '::1'))
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(('8.8.8.8', 80))
            ip = probe.getsockname()[0]
            if ip and not ip.startswith('169.254.'):
                candidates.append(ip)
    except OSError:
        pass
    try:
        for entry in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = entry[4][0]
            if ip and not ip.startswith('169.254.'):
                candidates.append(ip)
    except OSError:
        pass
    unique = []
    for host in candidates:
        if host and host not in unique:
            unique.append(host)
    return unique[:4]


class _OBSRejected(ValueError):
    """An explicit negative reply, as distinct from an unconfirmed command."""


class OBS:
    STATE_TIMEOUT = 5.0
    START_TIMEOUT = 10.0
    STATE_POLL = .05
    ANCHOR_SAMPLES = 5
    ANCHOR_INTERVAL = .01
    PAUSE_DRAIN_TOLERANCE_MS = 1500
    PAUSE_SETTLE_POLL = .05
    PAUSE_SETTLE_ROUNDS = 8
    PAUSE_SETTLE_STABLE = 2
    RESUME_POLL = .025
    RESUME_FROZEN_TIMEOUT = .50
    RESUME_MIN_WINDOW = .45
    RESUME_STABLE_STEPS = 4
    RESUME_POST_JUMP_QUIET = .12
    RESUME_MAX_WAIT = .90
    RESUME_CLIMB_EPS = .015
    def __init__(self):
        self.ws = None
        self.owned = False
        self.stop_pending = False
        self.before_start = None
        self._paused_duration = None
        self.pause_interrupted = False
        self._start_deadline = 0.0
        self._owned_duration = 0
        self.enabled = False
        self.error = None
        self.port = 4455
        self.host = None
        self._last_tried_hosts = []
        self.password = os.environ.get('VERTEXLAB_OBS_PASSWORD', os.environ.get('RACELAB_OBS_PASSWORD', ''))
        self.external_recording = False
        self.external_paused = False
        self.last_record_status = None
        self.setup_info = None
        self.sim_scenes = {}

    def status(self):
        return dict(enabled=self.enabled, connected=self.ws is not None,
                    owned=self.owned, error=self.error, port=self.port,
                    externalRecording=self.external_recording,
                    externalPaused=self.external_paused,
                    setup=self.setup_info if self.ws is not None else None,
                    simScenes=dict(self.sim_scenes))

    def _update_record_state(self, status):
        if not isinstance(status, dict):
            return
        self.last_record_status = dict(status)
        active = bool(status.get('outputActive'))
        paused = bool(status.get('outputPaused'))
        self.external_recording = active and not self.owned
        self.external_paused = active and paused and not self.owned
        duration = status.get('outputDuration')
        if self.owned and active and isinstance(duration, (int, float)):
            self._owned_duration = max(self._owned_duration, duration)

    def _reconcile_owned(self, status):
        """Only an explicit idle status or a replaced output releases a pending stop."""
        if not isinstance(status, dict) or not isinstance(status.get('outputActive'), bool):
            raise ValueError('OBS no confirmó el estado de la grabación')
        active = status['outputActive']
        duration = status.get('outputDuration')
        if self._paused_duration is not None:
            if not active or status.get('outputPaused') is not True:
                # The end of a garage pause can be used as the last recorded instant
                # only when OBS remained paused.
                self.pause_interrupted = True
            elif isinstance(duration, (int, float)):
                # NVENC/AAC can flush a few queued frames right after reporting
                # outputPaused=True; only quarantine real unpauses or large jumps.
                delta = duration - self._paused_duration
                if delta < -250 or delta > self.PAUSE_DRAIN_TOLERANCE_MS:
                    self.pause_interrupted = True
        if active and isinstance(duration, (int, float)) and duration + 500 < self._owned_duration:
            # An output can be replaced even while the socket remains open.
            self.owned = False
        elif not active and time.monotonic() >= self._start_deadline:
            self.owned = False
        if not self.owned:
            self.stop_pending = False
            self._start_deadline = 0.0
            self._owned_duration = 0
        self._update_record_state(status)
        return active and self.owned

    def restore_pending_start(self, started_at):
        """Continue watching a queued StartRecord if Connect restarted mid-command."""
        remaining = self.START_TIMEOUT - max(0, time.time() - started_at)
        if remaining <= 0:
            return False
        self.owned = self.stop_pending = True
        self._start_deadline = time.monotonic() + remaining
        return True

    def _open_socket(self, port):
        import websocket
        hosts = _local_obs_hosts(self.host)
        self._last_tried_hosts = list(hosts)
        no_proxy = list(dict.fromkeys([*hosts, 'localhost']))
        first_refused = None
        last_error = None
        for host in hosts:
            try:
                ws = websocket.create_connection(
                    _ws_url(host, port),
                    timeout=2,
                    suppress_origin=True,
                    http_proxy_host=None,
                    http_no_proxy=no_proxy,
                )
                if hasattr(ws, 'settimeout'):
                    ws.settimeout(4)
                return ws, host
            except ConnectionRefusedError as exc:
                if first_refused is None:
                    first_refused = exc
                last_error = exc
            except OSError as exc:
                last_error = exc
        raise (first_refused or last_error)

    def _connect_once(self, port, password):
        state = {'stage': 'connect', 'auth_required': False}
        try:
            self.ws, connected_host = self._open_socket(port)
            state['stage'] = 'hello'
            hello = self._read()
            if not isinstance(hello, dict) or hello.get('op') != 0:
                raise ValueError('OBS no envió el saludo WebSocket v5')
            state['stage'] = 'identify'
            identify = dict(rpcVersion=1, eventSubscriptions=0)
            auth = (hello.get('d') or {}).get('authentication')
            state['auth_required'] = bool(auth)
            if auth:
                secret = base64.b64encode(
                    hashlib.sha256((password + auth['salt']).encode()).digest()
                ).decode()
                identify['authentication'] = base64.b64encode(
                    hashlib.sha256((secret + auth['challenge']).encode()).digest()
                ).decode()
            self.ws.send(json.dumps(dict(op=1, d=identify)))
            reply = self._read()
            if not isinstance(reply, dict) or reply.get('op') != 2:
                raise ValueError('OBS rechazó la autenticación')
            state['stage'] = 'status'
            status = self.request('GetRecordStatus')
            self._update_record_state(status)
            return connected_host
        except Exception as exc:
            exc._obs_stage = state['stage']
            exc._obs_auth_required = state['auth_required']
            raise

    @staticmethod
    def _format_connect_error(port, stage, auth_required, password, exc, tried_hosts=None):
        tried = f" ({', '.join(tried_hosts)})" if tried_hosts else ''
        if isinstance(exc, ModuleNotFoundError):
            return 'Falta el módulo WebSocket de OBS en esta instalación de VertexConnect.'
        if stage == 'connect':
            if isinstance(exc, ConnectionRefusedError):
                return (
                    f'OBS no responde en el puerto {port}{tried}. Abre OBS y verifica que '
                    '«Activar servidor WebSocket» esté activado y aplicado en ese puerto.'
                )
            if isinstance(exc, (TimeoutError, socket.timeout)):
                return (
                    f'Tiempo de espera agotado al conectar con OBS en el puerto {port}{tried}. '
                    'Revisa si un firewall bloquea la conexión local.'
                )
            if type(exc).__name__ == 'WebSocketBadStatusException' or 'Handshake status' in str(exc):
                return (
                    f'El puerto {port} respondió con HTTP y no es el servidor WebSocket de OBS. '
                    'Revisa si otra app usa ese puerto.'
                )
            return f'No se pudo abrir conexión con OBS en el puerto {port} ({type(exc).__name__}: {str(exc)[:100]}).'
        if stage == 'hello':
            return (
                f'El puerto {port} no envió el saludo WebSocket v5 de OBS. '
                'Verifica que uses OBS Studio 28 o superior con WebSocket v5.'
            )
        if stage == 'identify':
            if auth_required and not password:
                return (
                    'OBS requiere contraseña de WebSocket. Cópiala desde Mostrar información '
                    'de conexión o desactiva la autenticación en OBS.'
                )
            if auth_required:
                return (
                    'OBS rechazó la contraseña de WebSocket. Verifica la contraseña exacta en '
                    'Herramientas → Ajustes del servidor WebSocket → Mostrar información de conexión.'
                )
            return f'OBS rechazó el saludo Identify ({type(exc).__name__}: {str(exc)[:100]}).'
        if stage == 'status':
            return f'OBS conectó, pero falló GetRecordStatus ({str(exc)[:100]}).'
        return f'No se pudo conectar a OBS ({type(exc).__name__}: {str(exc)[:100]}). Revisa WebSocket, puerto y contraseña.'

    def connect(self, port=4455, password=''):
        if self.owned:
            raise ValueError('Termina la sesión antes de reconectar OBS')
        self.disconnect()
        self.port = int(port)
        if not 1 <= self.port <= 65535:
            raise ValueError('Puerto OBS inválido')
        candidate_password = password if password else self.password
        used_password = candidate_password
        connected_host = None
        try:
            try:
                connected_host = self._connect_once(self.port, candidate_password)
            except Exception as first_exc:
                stage = getattr(first_exc, '_obs_stage', 'connect')
                auth_required = getattr(first_exc, '_obs_auth_required', False)
                trimmed = candidate_password.strip()
                if stage == 'identify' and auth_required and trimmed != candidate_password:
                    self.disconnect()
                    connected_host = self._connect_once(self.port, trimmed)
                    used_password = trimmed
                elif stage == 'identify' and auth_required and not trimmed:
                    _, local_pwd, _ = read_obs_websocket_config()
                    if local_pwd:
                        self.disconnect()
                        connected_host = self._connect_once(self.port, local_pwd)
                        used_password = local_pwd
                    else:
                        raise
                else:
                    raise
            self.host = connected_host
            self.password = used_password
            self.enabled = True
            self.error = None
        except Exception as e:
            stage = getattr(e, '_obs_stage', 'connect')
            auth_required = getattr(e, '_obs_auth_required', False)
            self.disconnect()
            logging.warning('OBS connect failed (port=%s, hosts=%s, stage=%s, auth=%s): %r',
                            self.port, self._last_tried_hosts, stage, auth_required, e)
            self.error = self._format_connect_error(
                self.port, stage, auth_required, candidate_password, e, tried_hosts=self._last_tried_hosts
            )
            raise ValueError(self.error) from e

    def reconnect_owned(self, port=None, password=''):
        """Reconnect WebSocket to recover a recording owned by VertexLab without dropping self.owned."""
        if not self.owned:
            self.connect(port if port is not None else self.port, password)
            return dict(active=bool((self.last_record_status or {}).get('outputActive')), owned=False)
        if self.ws:
            try:
                self.ws.close()
            except Exception:
                pass
            self.ws = None
        target_port = int(self.port if port is None else port)
        if target_port != self.port:
            raise ValueError('La grabación pendiente pertenece a otro puerto de OBS')
        if not 1 <= target_port <= 65535:
            raise ValueError('Puerto OBS inválido')
        candidate_password = password if password else self.password
        used_password = candidate_password
        try:
            try:
                connected_host = self._connect_once(target_port, candidate_password)
            except Exception as first_exc:
                stage = getattr(first_exc, '_obs_stage', 'connect')
                auth_required = getattr(first_exc, '_obs_auth_required', False)
                trimmed = candidate_password.strip()
                if stage == 'identify' and auth_required and trimmed != candidate_password:
                    if self.ws:
                        try:
                            self.ws.close()
                        except Exception:
                            pass
                        self.ws = None
                    connected_host = self._connect_once(target_port, trimmed)
                    used_password = trimmed
                elif stage == 'identify' and auth_required and not trimmed:
                    _, local_pwd, _ = read_obs_websocket_config()
                    if local_pwd:
                        if self.ws:
                            try:
                                self.ws.close()
                            except Exception:
                                pass
                            self.ws = None
                        connected_host = self._connect_once(target_port, local_pwd)
                        used_password = local_pwd
                    else:
                        raise
                else:
                    raise
            self.port = target_port
            self.host = connected_host
            self.password = used_password
            self.enabled = True
            self.error = None
            status = self.last_record_status
            active = self._reconcile_owned(status)
            return dict(active=active, paused=bool(status.get('outputPaused')), owned=self.owned)
        except Exception as e:
            stage = getattr(e, '_obs_stage', 'connect')
            auth_required = getattr(e, '_obs_auth_required', False)
            if self.ws:
                try:
                    self.ws.close()
                except Exception:
                    pass
                self.ws = None
            self.error = self._format_connect_error(
                target_port, stage, auth_required, candidate_password, e, tried_hosts=self._last_tried_hosts
            )
            raise ValueError(self.error) from e

    def disconnect(self):
        if self.ws:
            try:
                self.ws.close()
            except Exception:
                pass
        self.ws = None
        self.external_recording = False
        self.external_paused = False
        self.last_record_status = None
        self.setup_info = None

    def _read(self):
        message = self.ws.recv()
        if not message:
            raise ConnectionError('OBS cerró la conexión')
        return json.loads(message)

    def request(self, name, data=None):
        if not self.ws:
            raise ValueError('OBS desconectado')
        rid = uuid.uuid4().hex
        try:
            payload = dict(requestType=name, requestId=rid)
            if data is not None:
                payload['requestData'] = data
            self.ws.send(json.dumps(dict(op=6, d=payload)))
            deadline = time.monotonic()+3
            while time.monotonic() < deadline:
                message = self._read()
                if message.get('op') != 7 or message['d'].get('requestId') != rid:
                    continue
                response = message['d']
                if not response['requestStatus']['result']:
                    raise _OBSRejected(f"OBS {name}: {response['requestStatus'].get('comment', 'solicitud rechazada')}")
                return response.get('responseData', {})
            raise TimeoutError('OBS no respondió')
        except _OBSRejected:
            raise
        except Exception as e:
            # websocket-client also raises WebSocketException subclasses that
            # are not OSError. A dead connection must enter the reconnect path.
            self.disconnect()
            raise ValueError('Se perdió la conexión con OBS') from e

    def _profile_param(self, category, name):
        try:
            resp = self.request('GetProfileParameter', dict(parameterCategory=category, parameterName=name))
        except Exception:
            return None
        val = resp.get('parameterValue')
        return val if val is not None else resp.get('defaultParameterValue')

    def inspect_setup(self, streaming_preset=False):
        """Read-only audit of OBS output format, pause compatibility, and scenes/capture sources."""
        if not self.ws:
            raise ValueError('OBS desconectado')
        version = {}
        try:
            version = self.request('GetVersion')
        except Exception:
            pass
        video = {}
        try:
            v = self.request('GetVideoSettings')
            num = v.get('fpsNumerator') or 0
            den = v.get('fpsDenominator') or 1
            fps = round(num / den) if num and den else None
            video = dict(
                width=v.get('outputWidth'),
                height=v.get('outputHeight'),
                baseWidth=v.get('baseWidth'),
                baseHeight=v.get('baseHeight'),
                fps=fps,
            )
        except Exception:
            pass
        profile = None
        try:
            profile = self.request('GetProfileList').get('currentProfileName')
        except Exception:
            pass

        output_mode = str(self._profile_param('Output', 'Mode') or 'Simple')
        is_advanced = output_mode.lower() == 'advanced'
        rec_type = str(self._profile_param('AdvOut', 'RecType') or 'Standard') if is_advanced else 'Standard'

        if is_advanced:
            rec_format = str(self._profile_param('AdvOut', 'RecFormat2') or self._profile_param('AdvOut', 'RecFormat') or '').lower()
            rec_encoder = str(self._profile_param('AdvOut', 'RecEncoder') or 'none')
            rec_quality = None
            same_as_stream = rec_type.lower() == 'standard' and rec_encoder.lower() in ('', 'none')
        else:
            rec_format = str(self._profile_param('SimpleOutput', 'RecFormat2') or self._profile_param('SimpleOutput', 'RecFormat') or '').lower()
            rec_quality = str(self._profile_param('SimpleOutput', 'RecQuality') or 'Stream')
            rec_encoder = str(self._profile_param('SimpleOutput', 'RecEncoder') or self._profile_param('SimpleOutput', 'StreamEncoder') or '')
            same_as_stream = rec_quality.lower() == 'stream'

        # 1. Recording format check
        if rec_type.lower() == 'ffmpeg':
            fmt_check = dict(
                id='format', status='warn', label='Salida FFmpeg personalizada',
                detail='Usa Tipo: Estándar con Hybrid MP4 (.mp4) para garantizar compatibilidad web y pausas.',
                fixable=False,
            )
        elif rec_format == 'hybrid_mp4':
            fmt_check = dict(
                id='format', status='ok', label=_format_label(rec_format),
                detail='Compatible con navegador y seguro si OBS se cierra.',
                fixable=False,
            )
        elif rec_format in ('mp4', 'fragmented_mp4'):
            fmt_check = dict(
                id='format', status='warn', label=_format_label(rec_format),
                detail='Compatible, pero Hybrid MP4 evita archivos dañados ante cortes.',
                fixable=True,
            )
        else:
            fmt_check = dict(
                id='format', status='error', label=f'Formato {_format_label(rec_format)}',
                detail='VertexLab requiere Hybrid MP4 (.mp4) para reproducir video en el visor.',
                fixable=True,
            )

        # 2. Encoder & pause compatibility check
        if same_as_stream:
            enc_check = dict(
                id='encoder', status='error', label='Sin pausas (igual que transmisión)',
                detail='OBS bloquea las pausas en garage/menú en este modo. ' + (
                    'Aplica la calidad recomendada de grabación.' if not is_advanced
                    else 'Ajustes → Salida → Grabación → elige tu codificador H.264 (NVENC/AMD/QSV/x264).'
                ),
                fixable=not is_advanced,
            )
        elif _is_non_h264(rec_encoder):
            enc_check = dict(
                id='encoder', status='warn', label=_encoder_label(rec_encoder),
                detail='Recomendado: H.264 (NVENC/AMD/QSV/x264) para máxima fluidez al adelantar en el navegador.',
                fixable=False,
            )
        else:
            enc_check = dict(
                id='encoder', status='ok', label=_encoder_label(rec_encoder),
                detail='Pausas automáticas y reproducción web compatibles.',
                fixable=False,
            )

        # 3. Scenes & capture sources inspection
        scene_list_resp = {}
        try:
            scene_list_resp = self.request('GetSceneList')
        except Exception:
            pass
        current_scene = scene_list_resp.get('currentProgramSceneName') or ''
        raw_scenes = scene_list_resp.get('scenes') or []
        scenes = []
        for entry in raw_scenes[:25]:
            sname = entry.get('sceneName')
            if not sname:
                continue
            items = []
            try:
                items = self.request('GetSceneItemList', dict(sceneName=sname)).get('sceneItems') or []
            except Exception:
                pass
            capture_kinds = []
            has_capture = False
            has_any_capture = False
            has_audio = False
            detected_sim = None
            for item in items:
                kind = str(item.get('inputKind') or '')
                enabled = bool(item.get('sceneItemEnabled', True))
                src_name = str(item.get('sourceName') or '')
                if kind in CAPTURE_INPUT_KINDS:
                    has_any_capture = True
                    if enabled:
                        has_capture = True
                        if kind not in capture_kinds:
                            capture_kinds.append(kind)
                    if detected_sim is None and kind in ('game_capture', 'window_capture'):
                        try:
                            settings = self.request('GetInputSettings', dict(inputName=src_name)).get('inputSettings') or {}
                            matched = _match_sim_text(settings.get('window'))
                            if matched:
                                detected_sim = matched
                            elif settings.get('capture_mode') == 'any_fullscreen' and enabled:
                                detected_sim = 'any'
                        except Exception:
                            pass
                    if detected_sim is None:
                        matched = _match_sim_text(src_name)
                        if matched:
                            detected_sim = matched
                if enabled and ('wasapi' in kind or 'audio' in kind):
                    has_audio = True
            if detected_sim is None and has_capture:
                detected_sim = _match_sim_text(sname)
            scenes.append(dict(
                name=sname,
                hasCapture=has_capture,
                hasAnyCapture=has_any_capture,
                hasAudio=has_audio,
                captureKinds=capture_kinds,
                detectedSim=detected_sim,
            ))

        suggested = {}
        for sim_id in (SIM_IRACING, SIM_FH6):
            match = next((s['name'] for s in scenes if s['hasCapture'] and s['detectedSim'] == sim_id), None)
            if match is None:
                preset_name = SIM_CAPTURE_PRESETS[sim_id]['sceneName']
                match = next((s['name'] for s in scenes if s['name'] == preset_name and s['hasCapture']), None)
            suggested[sim_id] = match

        active_info = next((s for s in scenes if s['name'] == current_scene), None)
        if active_info and active_info['hasCapture']:
            scene_check = dict(
                id='scene', status='ok', label=f'Escena "{current_scene}"',
                detail='Fuente de captura activa detectada.',
                fixable=False,
            )
        elif active_info and active_info['hasAnyCapture']:
            scene_check = dict(
                id='scene', status='warn', label=f'Captura oculta en "{current_scene}"',
                detail='Activa el icono del ojo en la fuente de captura de OBS para evitar pantalla negra.',
                fixable=False,
            )
        else:
            scene_check = dict(
                id='scene', status='error',
                label=f'Escena "{current_scene or "actual"}" sin captura',
                detail='Agrega una Captura de juego o crea una escena VertexLab con 1 clic.',
                fixable=True,
            )

        checks = [fmt_check, enc_check, scene_check]
        if streaming_preset:
            v_width = video.get('width') or 0
            v_height = video.get('height') or 0
            v_fps = video.get('fps') or 0
            if v_height and v_height <= 720 and v_fps and v_fps <= 30:
                video_check = dict(
                    id='video',
                    status='ok',
                    label=f'{v_width}×{v_height} @ {v_fps} fps',
                    detail='Optimizado para streaming fluido en LCPC Hub.',
                    fixable=False,
                )
            else:
                video_check = dict(
                    id='video',
                    status='warn',
                    label=f'{v_width or "?"}×{v_height or "?"} @ {v_fps or "?"} fps',
                    detail='Recomendado 1280×720 @ 30 fps para carga y streaming rápido.',
                    fixable=True,
                )
            checks.append(video_check)
        can_quick_fix_output = bool(
            (fmt_check['fixable'] and rec_type.lower() != 'ffmpeg')
            or (enc_check['fixable'] and not is_advanced)
            or any(c['id'] == 'video' and c['fixable'] for c in checks)
        )
        self.setup_info = dict(
            obsVersion=version.get('obsVersion'),
            profile=profile,
            outputMode=output_mode,
            recType=rec_type,
            recFormat=rec_format,
            recEncoder=rec_encoder,
            recEncoderLabel=_encoder_label(rec_encoder),
            recQuality=rec_quality,
            video=video,
            currentScene=current_scene,
            scenes=scenes,
            suggestedScenes=suggested,
            checks=checks,
            canQuickFixOutput=can_quick_fix_output,
            allOk=all(c['status'] == 'ok' for c in checks),
            hasErrors=any(c['status'] == 'error' for c in checks),
        )
        return self.setup_info

    def _ensure_not_recording(self):
        if self.owned:
            raise ValueError('Finaliza la sesión antes de cambiar ajustes de OBS')
        status = self.request('GetRecordStatus')
        self._update_record_state(status)
        if status.get('outputActive'):
            raise ValueError('Detén la grabación activa en OBS antes de cambiar su configuración')

    def apply_recommended_output(self, target_720p30=False):
        """Configure Hybrid MP4 (and controlled 720p 30fps 3.5 Mbps CBR H.264 output when target_720p30)."""
        if not self.ws:
            raise ValueError('OBS desconectado')
        self._ensure_not_recording()
        output_mode = str(self._profile_param('Output', 'Mode') or 'Simple')
        if target_720p30:
            if output_mode.lower() != 'advanced':
                try:
                    self.request('SetProfileParameter', dict(
                        parameterCategory='Output', parameterName='Mode', parameterValue='Advanced',
                    ))
                except Exception:
                    pass
            cur_enc = str(self._profile_param('AdvOut', 'RecEncoder') or '')
            simple_enc = str(self._profile_param('SimpleOutput', 'RecEncoder') or self._profile_param('SimpleOutput', 'StreamEncoder') or '')
            target_enc = _pick_h264_encoder(cur_enc, simple_enc=simple_enc)
            profile_name = None
            try:
                profile_name = self.request('GetProfileList').get('currentProfileName')
            except Exception:
                pass
            try:
                preset_res = write_obs_center_bitrate_preset(profile_dir_name=profile_name)
                if preset_res.get('encoder'):
                    target_enc = preset_res['encoder']
            except Exception:
                pass
            for pname, pval in (
                ('RecType', 'Standard'),
                ('RecFormat2', 'hybrid_mp4'),
                ('RecEncoder', target_enc),
                ('RecAudioEncoder', 'ffmpeg_aac'),
                ('RecTracks', '1'),
                ('RecRescale', 'false'),
                ('Track1Bitrate', '128'),
            ):
                try:
                    self.request('SetProfileParameter', dict(
                        parameterCategory='AdvOut', parameterName=pname, parameterValue=pval,
                    ))
                except Exception:
                    pass
        elif output_mode.lower() == 'advanced':
            rec_type = str(self._profile_param('AdvOut', 'RecType') or 'Standard')
            if rec_type.lower() == 'ffmpeg':
                raise ValueError('Cambia Tipo de grabación a Estándar en OBS (Ajustes → Salida → Grabación).')
            self.request('SetProfileParameter', dict(
                parameterCategory='AdvOut', parameterName='RecFormat2', parameterValue='hybrid_mp4',
            ))
        else:
            self.request('SetProfileParameter', dict(
                parameterCategory='SimpleOutput', parameterName='RecFormat2', parameterValue='hybrid_mp4',
            ))
            rec_quality = str(self._profile_param('SimpleOutput', 'RecQuality') or 'Stream')
            if rec_quality.lower() == 'stream':
                self.request('SetProfileParameter', dict(
                    parameterCategory='SimpleOutput', parameterName='RecQuality', parameterValue='Small',
                ))
        if target_720p30:
            cur_video = {}
            try:
                cur_video = self.request('GetVideoSettings')
            except Exception:
                pass
            raw_base_w = int(cur_video.get('baseWidth') or cur_video.get('outputWidth') or 0)
            raw_base_h = int(cur_video.get('baseHeight') or cur_video.get('outputHeight') or 0)
            # Collapse triple-screen / ultrawide canvases (e.g. 5760x1080) to 16:9 1920x1080 so the center monitor fills 720p.
            if not raw_base_w or not raw_base_h or raw_base_w > raw_base_h * 2.2:
                base_w, base_h = 1920, 1080
            else:
                base_w, base_h = raw_base_w, raw_base_h
            self.request('SetVideoSettings', dict(
                baseWidth=base_w,
                baseHeight=base_h,
                outputWidth=1280,
                outputHeight=720,
                fpsNumerator=30,
                fpsDenominator=1,
            ))
        return self.inspect_setup(streaming_preset=target_720p30)

    def align_scene_capture(self, scene_name=None):
        """Center capture sources vertically/horizontally to crop triple-screen setups to the middle 16:9 display."""
        if not self.ws:
            raise ValueError('OBS desconectado')
        target_scene = str(scene_name or '').strip()
        if not target_scene:
            target_scene = str(self.request('GetCurrentProgramScene').get('currentProgramSceneName') or '').strip()
        if not target_scene:
            return 0
        cur_video = {}
        try:
            cur_video = self.request('GetVideoSettings')
        except Exception:
            pass
        base_w = int(cur_video.get('baseWidth') or cur_video.get('outputWidth') or 1920)
        base_h = int(cur_video.get('baseHeight') or cur_video.get('outputHeight') or 1080)
        if base_w <= 0 or base_h <= 0 or base_w > base_h * 2.2:
            base_w, base_h = 1920, 1080

        items = self.request('GetSceneItemList', dict(sceneName=target_scene)).get('sceneItems') or []
        aligned = 0
        for item in items:
            if str(item.get('inputKind') or '') not in CAPTURE_INPUT_KINDS:
                continue
            item_id = item.get('sceneItemId')
            if item_id is None:
                continue
            self.request('SetSceneItemTransform', dict(
                sceneName=target_scene,
                sceneItemId=int(item_id),
                sceneItemTransform=dict(
                    alignment=5,
                    positionX=0.0,
                    positionY=0.0,
                    boundsType='OBS_BOUNDS_SCALE_OUTER',
                    boundsAlignment=0,
                    boundsWidth=float(base_w),
                    boundsHeight=float(base_h),
                    rotation=0.0,
                    cropLeft=0,
                    cropRight=0,
                    cropTop=0,
                    cropBottom=0,
                ),
            ))
            aligned += 1
        return aligned

    def create_sim_scene(self, sim_id):
        """Explicit user action: non-destructively create/complete a VertexLab game-capture scene."""
        if not self.ws:
            raise ValueError('OBS desconectado')
        if sim_id not in SIM_CAPTURE_PRESETS:
            raise ValueError('Simulador inválido para escena de OBS')
        self._ensure_not_recording()
        preset = SIM_CAPTURE_PRESETS[sim_id]
        scene_name = preset['sceneName']

        existing_scenes = {
            s.get('sceneName') for s in (self.request('GetSceneList').get('scenes') or []) if s.get('sceneName')
        }
        if scene_name not in existing_scenes:
            self.request('CreateScene', dict(sceneName=scene_name))

        existing_inputs = set()
        try:
            for inp in self.request('GetInputList').get('inputs') or []:
                if inp.get('inputName'):
                    existing_inputs.add(inp['inputName'])
        except Exception:
            pass

        items = []
        try:
            items = self.request('GetSceneItemList', dict(sceneName=scene_name)).get('sceneItems') or []
        except Exception:
            pass
        has_capture = any(
            str(it.get('inputKind') or '') in CAPTURE_INPUT_KINDS and bool(it.get('sceneItemEnabled', True))
            for it in items
        )
        has_audio = any(
            ('wasapi' in str(it.get('inputKind') or '') or 'audio' in str(it.get('inputKind') or ''))
            and bool(it.get('sceneItemEnabled', True))
            for it in items
        )

        if not has_capture:
            video_name = _unique_input_name(preset['videoName'], existing_inputs)
            existing_inputs.add(video_name)
            self.request('CreateInput', dict(
                sceneName=scene_name,
                inputName=video_name,
                inputKind='game_capture',
                inputSettings=dict(
                    capture_mode='window',
                    window=preset['window'],
                    priority=2,
                    capture_cursor=False,
                    anti_cheat_hook=True,
                ),
                sceneItemEnabled=True,
            ))

        if not has_audio:
            try:
                kinds = set(self.request('GetInputKindList').get('inputKinds') or [])
                if 'wasapi_process_output_capture' in kinds:
                    audio_name = _unique_input_name(preset['audioName'], existing_inputs)
                    self.request('CreateInput', dict(
                        sceneName=scene_name,
                        inputName=audio_name,
                        inputKind='wasapi_process_output_capture',
                        inputSettings=dict(window=preset['window'], priority=2),
                        sceneItemEnabled=True,
                    ))
            except Exception:
                pass

        self.request('SetCurrentProgramScene', dict(sceneName=scene_name))
        try:
            self.align_scene_capture(scene_name)
        except Exception:
            pass
        setup = self.inspect_setup()
        return dict(sceneName=scene_name, setup=setup)

    def auto_configure_center(self, sim_id=SIM_IRACING):
        """One-step zero-config OBS setup for LCPC rigs: 720p30 + Hybrid MP4 + capture scene + triple-screen center."""
        if not self.ws:
            raise ValueError('OBS desconectado')
        if sim_id not in SIM_CAPTURE_PRESETS:
            sim_id = SIM_IRACING
        self._ensure_not_recording()
        setup = self.apply_recommended_output(target_720p30=True)
        suggested = (setup.get('suggestedScenes') or {}).get(sim_id)
        if suggested:
            scene_name = suggested
            self.request('SetCurrentProgramScene', dict(sceneName=scene_name))
            aligned = self.align_scene_capture(scene_name)
            setup = self.inspect_setup(streaming_preset=True)
        else:
            created = self.create_sim_scene(sim_id)
            scene_name = created['sceneName']
            aligned = self.align_scene_capture(scene_name)
            setup = self.inspect_setup(streaming_preset=True)
        return dict(sceneName=scene_name, alignedCount=aligned, setup=setup)

    def set_current_scene(self, scene_name):
        if not self.ws:
            raise ValueError('OBS desconectado')
        clean = str(scene_name or '').strip()
        if not clean:
            raise ValueError('Nombre de escena inválido')
        self._ensure_not_recording()
        self.request('SetCurrentProgramScene', dict(sceneName=clean))
        return self.inspect_setup()

    def prepare_scene_for_sim(self, sim_id):
        """Switch OBS to the user's configured scene for sim_id right before recording starts."""
        target = self.sim_scenes.get(sim_id)
        if not target or not self.ws or self.owned:
            return False
        current = None
        try:
            current = self.request('GetCurrentProgramScene').get('currentProgramSceneName')
        except Exception:
            pass
        if current == target:
            return False
        self.request('SetCurrentProgramScene', dict(sceneName=target))
        if isinstance(self.setup_info, dict):
            self.setup_info['currentScene'] = target
        return True

    def probe_connection(self):
        """Bounded read-only health check; callers serialize it with capture commands."""
        ws = self.ws
        if not ws:
            return False
        timeout = ws.gettimeout()
        try:
            ws.settimeout(.25)
            if self.owned:
                self._reconcile_owned(self.request('GetRecordStatus'))
            else:
                self.request('GetVersion')
            return True
        except Exception:
            try:
                self.disconnect()
            except Exception:
                self.ws = None
            self.error = 'Se perdió la conexión con OBS. Abre OBS y vuelve a conectarlo.'
            return False
        finally:
            if self.ws is ws:
                ws.settimeout(timeout)

    def refresh_recording_state(self):
        """Bounded read-only recording status check when idle; never modifies OBS."""
        ws = self.ws
        if not ws:
            return None
        timeout = ws.gettimeout()
        try:
            ws.settimeout(.25)
            status = self.request('GetRecordStatus')
            self._update_record_state(status)
            return status
        except Exception:
            return None
        finally:
            if self.ws is ws:
                ws.settimeout(timeout)

    def anchor(self):
        before = time.monotonic()
        status = self.request('GetRecordStatus')
        after = time.monotonic()
        self._update_record_state(status)
        return dict(wall=(before+after)/2, video=status['outputDuration']/1000,
                    uncertainty=(after-before)/2, paused=status['outputPaused'],
                    active=status['outputActive'])

    def wait_state(self, active, paused=None, message='OBS no confirmó el cambio', timeout=None):
        # WebSocket acknowledges the request before the OBS frontend applies it.
        # Read fresh status until the actual output reaches the requested state.
        limit = self.STATE_TIMEOUT if timeout is None else (timeout if self.STATE_TIMEOUT >= 1.0 else self.STATE_TIMEOUT)
        deadline = time.monotonic() + limit
        while True:
            anchor = self.anchor()
            if anchor['active'] == active and (paused is None or anchor['paused'] == paused):
                self.error = None
                return anchor
            if time.monotonic() >= deadline:
                raise ValueError(message)
            time.sleep(self.STATE_POLL)

    def settled_anchor(self, anchor, min_video=None, wait_advance=False):
        # outputDuration is an encoded-frame counter, not a continuously running
        # clock. Sample across several frame ticks; prefer the freshest lower
        # bound rather than an arbitrary point on its staircase. Keep the
        # observations for diagnosis; this cannot measure game capture latency.
        if not wait_advance:
            samples = [anchor]
            for _ in range(self.ANCHOR_SAMPLES - 1):
                time.sleep(self.ANCHOR_INTERVAL)
                sample = self.anchor()
                if not sample['active'] or sample['paused']:
                    raise ValueError('OBS cambió de estado durante la sincronización')
                if sample['video'] < samples[-1]['video']:
                    raise ValueError('El reloj de grabación de OBS retrocedió')
                samples.append(sample)
            best = max(samples, key=lambda a: a['video']-a['wall']-a['uncertainty'])
            return dict(best, observations=samples, method='encoded-frame-samples-v1')

        fast = self.STATE_TIMEOUT < 1.0
        first_unpaused = anchor
        start_wall = anchor['wall']
        baseline = float(min_video) if (min_video is not None and math.isfinite(float(min_video))) else None
        poll = min(self.STATE_POLL, self.RESUME_POLL) if fast else self.RESUME_POLL
        frozen_timeout = min(self.STATE_TIMEOUT, self.RESUME_FROZEN_TIMEOUT) if fast else self.RESUME_FROZEN_TIMEOUT
        min_window = min(self.STATE_TIMEOUT, self.RESUME_MIN_WINDOW) if fast else self.RESUME_MIN_WINDOW
        post_jump_quiet = min(self.STATE_TIMEOUT * 0.25, self.RESUME_POST_JUMP_QUIET) if fast else self.RESUME_POST_JUMP_QUIET
        max_wait = min(self.STATE_TIMEOUT, self.RESUME_MAX_WAIT) if fast else self.RESUME_MAX_WAIT
        stable_steps = 2 if fast else self.RESUME_STABLE_STEPS

        all_samples = [first_unpaused]
        post_samples = []
        last_sample = first_unpaused
        advanced = baseline is None or first_unpaused['video'] > baseline + 1e-6
        wait_sec = 0.0
        best_post_offset = None
        last_jump_wall = None
        steps_since_jump = 0
        stable = False

        if advanced:
            post_samples.append(first_unpaused)
            best_post_offset = first_unpaused['video'] - first_unpaused['wall'] - first_unpaused['uncertainty']
            last_jump_wall = first_unpaused['wall']

        deadline_wall = start_wall + max_wait
        while True:
            now_elapsed = max(0.0, last_sample['wall'] - start_wall)
            if not advanced and (now_elapsed >= frozen_timeout or (fast and len(all_samples) >= self.ANCHOR_SAMPLES)):
                break
            if advanced and now_elapsed >= min_window and steps_since_jump >= stable_steps and (last_sample['wall'] - last_jump_wall) >= post_jump_quiet:
                stable = True
                break
            if last_sample['wall'] >= deadline_wall or (fast and len(all_samples) >= self.ANCHOR_SAMPLES * 2):
                break
            time.sleep(poll)
            sample = self.anchor()
            if not sample['active'] or sample['paused']:
                raise ValueError('OBS cambió de estado durante la sincronización')
            if sample['video'] < last_sample['video']:
                raise ValueError('El reloj de grabación de OBS retrocedió')
            prev_video = last_sample['video']
            last_sample = sample
            all_samples.append(sample)
            if not advanced:
                if sample['video'] > baseline + 1e-6:
                    advanced = True
                    wait_sec = max(0.0, sample['wall'] - start_wall)
                    post_samples.append(sample)
                    best_post_offset = sample['video'] - sample['wall'] - sample['uncertainty']
                    last_jump_wall = sample['wall']
                    steps_since_jump = 0
                continue
            post_samples.append(sample)
            sample_offset = sample['video'] - sample['wall'] - sample['uncertainty']
            if best_post_offset is None or sample_offset - best_post_offset > self.RESUME_CLIMB_EPS:
                best_post_offset = sample_offset
                last_jump_wall = sample['wall']
                steps_since_jump = 0
            elif sample['video'] > prev_video + 1e-6:
                steps_since_jump += 1

        if not advanced:
            elapsed = max(0.0, last_sample['wall'] - start_wall)
            return dict(
                first_unpaused,
                observations=all_samples,
                method='resume-frozen-fallback-v2',
                resumeBaseline=baseline,
                resumeAdvanced=False,
                resumeStable=False,
                resumePendingReconcile=True,
                resumeAdvanceWait=round(elapsed, 4),
                anchorSpread=0.0,
            )

        settled_pool = [a for a in post_samples if last_jump_wall is None or a['wall'] >= last_jump_wall] or post_samples
        offsets = [a['video'] - a['wall'] - a['uncertainty'] for a in settled_pool]
        best = max(post_samples, key=lambda a: a['video'] - a['wall'] - a['uncertainty'])
        return dict(
            best,
            observations=post_samples,
            method='resume-frame-settle-v2',
            resumeBaseline=baseline,
            resumeAdvanced=True,
            resumeStable=stable,
            resumePendingReconcile=(not stable),
            resumeAdvanceWait=round(wait_sec, 4),
            anchorSpread=round(max(offsets) - min(offsets), 4),
        )

    def start(self):
        if not self.enabled:
            return None
        if self.owned:
            raise ValueError('OBS conserva una grabación pendiente')
        status = self.request('GetRecordStatus')
        self._update_record_state(status)
        if status.get('outputActive') is not False:
            raise ValueError('OBS ya graba por tu cuenta; VertexLab no modificará esa grabación')
        # Persist the session identity before sending. A lost reply can mean that
        # OBS is already recording, even though the caller never saw an ACK.
        if self.before_start:
            self.before_start()
        self.owned = True
        self.stop_pending = True
        self._paused_duration = None
        self.pause_interrupted = False
        self._owned_duration = 0
        self._start_deadline = time.monotonic() + self.START_TIMEOUT
        self.external_recording = False
        self.external_paused = False
        try:
            try:
                self.request('StartRecord')
            except _OBSRejected:
                self.owned = self.stop_pending = False
                self._start_deadline = 0.0
                raise
            anchor = self.wait_state(True, False, 'OBS no confirmó el inicio de la grabación', timeout=self.START_TIMEOUT)
            self._start_deadline = 0.0
            result = self.settled_anchor(anchor)
            self.stop_pending = False
            return result
        except Exception:
            if self.owned:
                try:
                    self.stop()
                except Exception:
                    # A reconnect or the live-socket monitor will retry.
                    pass
            raise

    def pause(self):
        if not self.owned or self.stop_pending:
            return
        status = self.request('GetRecordStatus')
        if not self._reconcile_owned(status):
            raise ValueError('OBS cambió de grabación antes de la pausa')
        if not status.get('outputPaused'):
            self.request('PauseRecord')
        anchor = self.wait_state(True, True, 'OBS no confirmó la pausa; revisa el modo de salida')
        if self.ANCHOR_SAMPLES > 1:
            poll = min(self.STATE_POLL, self.PAUSE_SETTLE_POLL) if self.STATE_TIMEOUT < 1.0 else self.PAUSE_SETTLE_POLL
            stable = 0
            for _ in range(self.PAUSE_SETTLE_ROUNDS):
                time.sleep(poll)
                sample = self.anchor()
                if not sample['active'] or not sample['paused']:
                    break
                if sample['video'] == anchor['video']:
                    anchor = sample
                    stable += 1
                    if stable >= self.PAUSE_SETTLE_STABLE:
                        break
                else:
                    anchor = sample
                    stable = 0
        self._paused_duration = self.last_record_status['outputDuration']
        return anchor

    def resume(self):
        if not self.owned or self.stop_pending:
            return None
        status = self.request('GetRecordStatus')
        if not self._reconcile_owned(status):
            raise ValueError('OBS cambió de grabación antes de reanudar')
        status_dur_ms = status.get('outputDuration')
        candidates_ms = []
        if isinstance(status_dur_ms, (int, float)) and not isinstance(status_dur_ms, bool) and math.isfinite(status_dur_ms) and status_dur_ms >= 0:
            candidates_ms.append(float(status_dur_ms))
        if isinstance(self._paused_duration, (int, float)) and not isinstance(self._paused_duration, bool) and math.isfinite(self._paused_duration) and self._paused_duration >= 0:
            candidates_ms.append(float(self._paused_duration))
        pre_resume_video = round(max(candidates_ms) / 1000.0, 6) if candidates_ms else None
        self._paused_duration = None
        if status.get('outputPaused'):
            self.request('ResumeRecord')
        return self.settled_anchor(
            self.wait_state(True, False, 'OBS no confirmó la reanudación'),
            min_video=pre_resume_video,
            wait_advance=True,
        )

    def stop(self):
        if not self.owned:
            return None
        # Always check ownership immediately before STOP, also on a healthy socket.
        self.stop_pending = True
        if not self._reconcile_owned(self.request('GetRecordStatus')):
            # StartRecord may be queued in the OBS frontend. Until its normal
            # transition timeout expires, keep polling even after an idle reply.
            return None
        self._start_deadline = 0.0
        response = self.request('StopRecord')
        self.wait_state(False, message='OBS no confirmó la finalización del archivo', timeout=15.0)
        self.owned = False
        self.stop_pending = False
        self._paused_duration = None
        self._owned_duration = 0
        self.external_recording = False
        self.external_paused = False
        return response.get('outputPath')
