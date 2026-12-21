"""Capture service used by the Windows companion, sharing the existing web app."""
import logging
import os
import socket
import threading
import time
from pathlib import Path

from connect_config import ConnectConfig, protect_password
from edition import CENTER, current_edition
from server import Runtime
from sims.iracing_ini import (
    default_iracing_app_ini,
    enable_all_iracing_auto_logs,
    enable_iracing_auto_log,
    inspect_iracing_app_ini,
)
from sims.schema import SIM_FH6, SIM_IRACING
from win_autostart import (
    find_obs_executable,
    has_nvidia_nvenc,
    is_startup_enabled,
    launch_obs_background,
    set_startup_enabled,
    stop_obs_gracefully,
    write_obs_center_bitrate_preset,
)

CENTER_OBS_STREAMING_PRESET = '720p30-nvenc-cbr3500-v4'


class ConnectRuntime(Runtime):
    def __init__(self, config, obs=None):
        self.config = config
        self.forza_confirmed = False
        self.iracing_confirmed = False
        self.udp_port = config.values['udpPort']
        self.udp_thread = None
        self.udp_stop = threading.Event()
        self.setup_error = None
        self.show_window = None
        self.monitor_stop = threading.Event()
        self.monitor_thread = None
        self._ini_cache = None
        self._last_obs_reconnect_at = 0.0
        self._last_obs_launch_at = 0.0
        self._obs_launching_until = 0.0
        self.edition = current_edition()
        iracing_config = dict(
            telemetryDir=config.values.get('iracingTelemetryDir') or None,
            replayDir=config.values.get('iracingReplayDir') or None,
            reconcileIbt=config.values.get('reconcileIbt', True),
            deferIbtReconcile=(self.edition == CENTER),
        )
        super().__init__(
            config.values['dataPath'],
            obs,
            ownership_path=config.path.parent/'obs-owned.json',
            sim_source=config.values.get('simSource', SIM_IRACING),
            iracing_config=iracing_config,
        )
        self.recorder.auto = False
        self.recorder.mode = 'idle'
        self._sync_obs_scenes()
        self._recording_reservation_id = None
        if self.edition == CENTER and 'autoLaunchObs' not in getattr(self.config, 'saved_keys', set()):
            self.config.values['autoLaunchObs'] = True
            if self.config.path.exists():
                self.config.save(autoLaunchObs=True)
        self.hub_sync = None
        if self.edition == CENTER:
            from center_hub import CenterHubSync
            self.hub_sync = CenterHubSync(
                config=self.config,
                data_dir=self.data,
                status_provider=self.status,
                on_heartbeat=self._on_hub_heartbeat,
            )
            self.recorder.auto_record_gate = self._center_auto_record_gate
            self.recorder.require_gate_for_manual = True
            self.recorder.authorization_provider = self.hub_sync.capture_authorization

    def start_iracing(self, backend=None, idle_poll=1.0, active_wait=0.02, disk_logging_gate=None):
        gate = disk_logging_gate
        if gate is None and self.edition == CENTER:
            gate = self.hub_sync.capture_authorization
        return super().start_iracing(
            backend=backend,
            idle_poll=idle_poll,
            active_wait=active_wait,
            disk_logging_gate=gate,
        )

    def _center_auto_record_gate(self, _row=None):
        if not self.hub_sync:
            return False
        authorization = self.hub_sync.capture_authorization()
        if authorization is not None:
            self._recording_reservation_id = authorization[0]
            return True
        self.hub_sync.trigger_refresh_if_needed(min_interval=3.0)
        return False

    def _on_hub_heartbeat(self, res):
        if not isinstance(res, dict):
            return
        reason = res.get('reason') or 'hub-session-ended'
        # Check current state even if another callback completed while waiting for the runtime.
        locked = self.lock.acquire(timeout=0.5)
        try:
            meta = self.recorder.meta
            if not meta:
                return
            target_sid = meta.get('id')
            target_res_id = meta.get('reservationId')
            authorization = self.hub_sync.capture_authorization()
            should_finish = (authorization is None or authorization[0] != target_res_id
                             or authorization != self.recorder.recording_authorization)
        finally:
            if locked:
                self.lock.release()
        if should_finish:
            self.request_finish(reason, expected_sid=target_sid, expected_reservation_id=target_res_id)
            try:
                self.pending.put_nowait(('finish_recording', reason, target_sid, target_res_id))
            except Exception:
                pass

    def _on_session_finished(self, meta):
        self._recording_reservation_id = None
        super()._on_session_finished(meta)
        if self.hub_sync:
            self.hub_sync.enqueue_session(meta)

    def _ensure_center_iracing_ini(self):
        if self.edition != CENTER:
            return
        try:
            tel_dir = self.config.values.get('iracingTelemetryDir') or None
            results = enable_all_iracing_auto_logs(telemetry_dir=tel_dir, auto_log=False)
            self._ini_cache = None
            updated_paths = [r.get('path') for r in results if r.get('updated')]
            if updated_paths:
                logging.info('Configured irsdkAutoLogDisk=0 (gated) in iRacing app.ini for Center rig: %s', updated_paths)
        except Exception as err:
            logging.warning('Could not configure gated iRacing disk telemetry: %r', err)

    def ingest_disconnect(self, sim_id, wall=None, capture=None):
        super().ingest_disconnect(sim_id, wall, capture)
        if sim_id == SIM_IRACING and self.edition == CENTER:
            timer = threading.Timer(2.0, self._ensure_center_iracing_ini)
            timer.daemon = True
            timer.start()

    def _sync_obs_scenes(self):
        obs = self.recorder.obs
        scenes = {}
        ir_scene = str(self.config.values.get('obsSceneIracing') or '').strip()
        fh_scene = str(self.config.values.get('obsSceneFh6') or '').strip()
        if ir_scene:
            scenes[SIM_IRACING] = ir_scene
        if fh_scene:
            scenes[SIM_FH6] = fh_scene
        if hasattr(obs, 'sim_scenes'):
            obs.sim_scenes = scenes

    def _refresh_obs_setup(self):
        obs = self.recorder.obs
        inspect = getattr(obs, 'inspect_setup', None)
        if inspect and obs.ws is not None and not getattr(obs, 'external_recording', False):
            try:
                if self.edition == CENTER:
                    try:
                        return inspect(streaming_preset=True)
                    except TypeError:
                        return inspect()
                return inspect()
            except Exception:
                return None
        return None

    def _maybe_apply_center_obs_preset(self):
        if self.edition != CENTER:
            return
        if self.config.values.get('obsStreamingPresetVersion') == CENTER_OBS_STREAMING_PRESET:
            return
        obs = self.recorder.obs
        if not (obs.enabled and obs.ws is not None):
            return
        if getattr(obs, 'owned', False) or getattr(obs, 'external_recording', False):
            return
        auto_cfg = getattr(obs, 'auto_configure_center', None)
        fix = getattr(obs, 'apply_recommended_output', None)
        if not auto_cfg and not fix:
            return
        try:
            prev_setup = self._refresh_obs_setup() or {}
            prev_mode = str(prev_setup.get('outputMode') or '')
            prev_enc = str(prev_setup.get('recEncoder') or '')
            changes = dict(obsStreamingPresetVersion=CENTER_OBS_STREAMING_PRESET)
            if auto_cfg:
                res = auto_cfg(SIM_IRACING)
                scene_name = (res or {}).get('sceneName')
                if scene_name and not self.config.values.get('obsSceneIracing'):
                    changes['obsSceneIracing'] = scene_name
            else:
                try:
                    fix(target_720p30=True)
                except TypeError:
                    fix()
            self.config.save(**changes)
            if 'obsSceneIracing' in changes:
                self._sync_obs_scenes()
            logging.info('Applied Center OBS zero-config 720p 30fps NVENC CBR 3.5M + scene center preset')
            needs_reload = bool(
                prev_mode
                and (
                    prev_mode.lower() != 'advanced'
                    or (has_nvidia_nvenc() and 'nvenc' not in prev_enc.lower())
                )
            )
            if (
                os.name == 'nt'
                and needs_reload
                and self.config.values.get('autoLaunchObs')
                and hasattr(obs, 'disconnect')
            ):
                obs.disconnect()
                if stop_obs_gracefully():
                    try:
                        write_obs_center_bitrate_preset(profile_dir_name=prev_setup.get('profile'))
                    except Exception:
                        pass
                    self._try_launch_obs_background(force=True)
        except Exception as err:
            logging.warning('Could not apply Center OBS preset: %r', err)

    def _iracing_ini_status(self, force=False):
        ini_path = default_iracing_app_ini(telemetry_dir=self.config.values.get('iracingTelemetryDir') or None)
        try:
            st = ini_path.stat()
            sig = (str(ini_path), st.st_mtime_ns, st.st_size)
        except OSError:
            sig = (str(ini_path), None, None)
        if not force and self._ini_cache and self._ini_cache[0] == sig:
            return dict(self._ini_cache[1])
        info = inspect_iracing_app_ini(ini_path, expected_auto_log=(self.edition != CENTER))
        self._ini_cache = (sig, dict(info))
        return info

    def ready(self):
        obs = self.recorder.obs
        if self.recorder._pending_obs_stop_sid:
            return False
        sim_source = self.config.values.get('simSource', SIM_IRACING)
        udp_ok = sim_source == SIM_IRACING or not self.live['udpError']
        return self.config.values['complete'] and udp_ok and (self.config.values['telemetryOnly'] or (obs.enabled and obs.ws is not None))

    def _try_launch_obs_background(self, force=False):
        if not self.config.values.get('autoLaunchObs') and self.edition != CENTER:
            return None
        now = time.monotonic()
        if not force and self._last_obs_launch_at and (now - self._last_obs_launch_at) < 45.0:
            return None
        self._last_obs_launch_at = now
        try:
            res = launch_obs_background(
                self.config.values.get('obsExecutablePath', ''),
                port=self.config.values.get('obsPort', 4455),
            )
            if res.get('launched'):
                self._obs_launching_until = time.monotonic() + 25.0
                logging.info('Launched OBS silently in background: %s', res.get('path'))
            return res
        except Exception as err:
            logging.warning('Could not launch OBS in background: %r', err)
            return None

    def _maybe_autocomplete_center(self):
        if self.edition != CENTER or self.config.values.get('complete'):
            return False
        obs = self.recorder.obs
        if not (obs.enabled and obs.ws is not None):
            return False
        sim_source = self.config.values.get('simSource') or SIM_IRACING
        self.config.save(
            complete=True,
            auto=True,
            telemetryOnly=False,
            simSource=sim_source,
            udpPort=self.udp_port,
            dataPath=str(self.data),
        )
        logging.info('Auto-completed initial Center setup after OBS auto-configuration')
        return True

    def _connect_saved_obs(self, allow_launch=False):
        obs = self.recorder.obs
        try:
            obs.connect(self.config.values['obsPort'], self.config.password())
            self._obs_launching_until = 0.0
            self.recorder.recover_obs_recording()
            if self.recorder._pending_obs_stop_sid:
                self.setup_error = self.recorder.error
                return False
            self._maybe_apply_center_obs_preset()
            self._refresh_obs_setup()
            self._maybe_autocomplete_center()
            self.setup_error = None
            return True
        except ValueError as error:
            launch_res = self._try_launch_obs_background() if allow_launch else None
            if (launch_res and launch_res.get('launched')) or time.monotonic() < self._obs_launching_until:
                self.setup_error = None
            else:
                self.setup_error = str(error)
            return False

    def restore(self):
        self._sync_obs_scenes()
        if (self.config.values['complete'] or self.edition == CENTER) and not self.config.values['telemetryOnly']:
            self._connect_saved_obs(allow_launch=True)
        self.recorder.auto = self.ready() and self.config.values['auto']
        self.recorder.mode = 'armed' if self.recorder.auto else 'idle'
        sim_source = self.config.values.get('simSource', SIM_IRACING)
        if sim_source in ('auto', SIM_FH6):
            self.bind_udp(self.udp_port)
        if sim_source in ('auto', SIM_IRACING):
            self.start_iracing()
        if self.monitor_thread is None:
            self.monitor_thread = threading.Thread(target=self.watch_obs, daemon=True)
            self.monitor_thread.start()
        if self.hub_sync:
            self.hub_sync.start()
        if self.edition == CENTER:
            self._ensure_center_iracing_ini()

    def _reconcile_obs(self):
        recorder = self.recorder
        recorder.reconcile_obs()
        if recorder._pending_obs_stop_sid or getattr(recorder.obs, 'stop_pending', False):
            recorder.auto = False
            return
        self.setup_error = None
        recorder.auto = self.ready() and self.config.values['auto']
        if recorder.meta is None:
            recorder.mode = 'armed' if recorder.auto else 'idle'
        elif recorder.obs.owned:
            recorder.error = None
            if recorder.mode == 'paused' and not (recorder.obs.last_record_status or {}).get('outputPaused'):
                recorder.obs_call('pause')

    def watch_obs(self):
        while not self.monitor_stop.wait(2):
            if not self.lock.acquire(blocking=False):
                continue
            try:
                obs = self.recorder.obs
                probe = getattr(obs, 'probe_connection', None)
                pending = self.recorder._pending_obs_stop_sid or getattr(obs, 'stop_pending', False)
                if obs.ws is not None and (pending or (obs.owned and self.recorder.meta is None)):
                    self._reconcile_obs()
                elif obs.ws is not None and probe:
                    was_owned = obs.owned
                    if not probe():
                        self.recorder.auto = False
                        if self.recorder.meta or obs.owned:
                            self.recorder.error = obs.error
                        else:
                            self.recorder.mode = 'idle'
                    elif was_owned and (not obs.owned or (
                            self.recorder.mode == 'paused' and getattr(obs, 'pause_interrupted', False))):
                        self._reconcile_obs()
                    elif not self.recorder.meta and not obs.owned:
                        refresh = getattr(obs, 'refresh_recording_state', None)
                        if refresh:
                            status = refresh()
                            if status is not None and not getattr(obs, 'external_recording', False):
                                if self.recorder.error and 'OBS ya graba' in self.recorder.error:
                                    self.recorder.error = None
                                    obs.error = None
                elif (
                    obs.ws is None
                    and obs.owned
                    and not self.config.values.get('telemetryOnly')
                ):
                    now = time.monotonic()
                    if not self._last_obs_reconnect_at or (now - self._last_obs_reconnect_at) >= 3.0:
                        self._last_obs_reconnect_at = now
                        reconnect_owned = getattr(obs, 'reconnect_owned', None)
                        if reconnect_owned:
                            try:
                                reconnect_owned(self.config.values['obsPort'], self.config.password())
                                self._reconcile_obs()
                            except ValueError as err:
                                self.recorder.error = str(err)
                elif (
                    obs.ws is None
                    and (self.config.values.get('complete') or self.edition == CENTER)
                    and not self.config.values.get('telemetryOnly')
                    and not self.recorder.meta
                    and not obs.owned
                ):
                    now = time.monotonic()
                    interval = 2.0 if now < self._obs_launching_until else 6.0
                    if not self._last_obs_reconnect_at or (now - self._last_obs_reconnect_at) >= interval:
                        self._last_obs_reconnect_at = now
                        if self._connect_saved_obs(allow_launch=True):
                            self.recorder.auto = self.ready() and self.config.values['auto']
                            self.recorder.mode = 'armed' if self.recorder.auto else 'idle'
            except (OSError, ValueError) as err:
                self.recorder.error = str(err)
            finally:
                self.lock.release()

    def status(self):
        result = super().status()
        forza_connected = bool(
            result.get('activeSim') in (None, SIM_FH6)
            and result['packetAge'] is not None
            and result['packetAge'] < 3
            and not result['udpError']
        )
        iracing_connected = bool(result.get('iracingConnected'))
        result['connect'] = dict(product='VertexConnect', version=1, complete=self.config.values['complete'],
                                 ready=self.ready(), forzaConfirmed=self.forza_confirmed,
                                 forzaConnected=forza_connected,
                                 iracingConfirmed=self.iracing_confirmed,
                                 iracingConnected=iracing_connected,
                                 simConnected=forza_connected or iracing_connected,
                                 simSource=self.config.values.get('simSource', SIM_IRACING),
                                 activeSim=result.get('activeSim'),
                                 reconcileIbt=bool(self.config.values.get('reconcileIbt', True)),
                                 iracingIni=self._iracing_ini_status(),
                                 obsSceneIracing=self.config.values.get('obsSceneIracing', ''),
                                 obsSceneFh6=self.config.values.get('obsSceneFh6', ''),
                                 udpHost='127.0.0.1', udpPort=self.udp_port,
                                 obsPort=self.config.values['obsPort'], telemetryOnly=self.config.values['telemetryOnly'],
                                 dataPath=str(self.data), auto=self.config.values['auto'], error=self.setup_error,
                                 edition=self.edition,
                                 launchWithWindows=is_startup_enabled(self.edition) or bool(self.config.values.get('launchWithWindows')),
                                 autoLaunchObs=bool(self.config.values.get('autoLaunchObs')),
                                 obsLaunching=bool(self.recorder.obs.ws is None and time.monotonic() < self._obs_launching_until),
                                 obsExecutablePath=str(find_obs_executable(self.config.values.get('obsExecutablePath', '')) or ''))
        if self.hub_sync:
            result['connect']['hub'] = self.hub_sync.state()
        return result

    def bind_udp(self, port):
        port = ConnectConfig.port(port)
        if self.sock and self.udp_port == port and self.udp_thread and self.udp_thread.is_alive():
            return
        candidate = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            if os.name == 'nt':
                candidate.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            candidate.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024*1024)
            candidate.bind(('127.0.0.1', port))
            candidate.settimeout(.2)
        except OSError as error:
            candidate.close()
            message = f'El puerto {port} no está disponible. Cierra la otra instancia de VertexLab o elige otro puerto.'
            if not self.sock:
                with self.live_lock:
                    self.live['udpError'] = message
            raise ValueError(message) from error
        self.stop_udp()
        self.sock, self.udp_port = candidate, port
        self.udp_stop = threading.Event()
        self.forza_confirmed = False
        with self.live_lock:
            self.last_packet_monotonic = None
            self.live.update(packet=None, udpError=None)
        self.udp_thread = threading.Thread(target=self.receive_udp, args=(candidate, self.udp_stop), daemon=True)
        self.udp_thread.start()
        self.recorder.auto = self.ready() and self.config.values['auto']
        self.recorder.mode = 'armed' if self.recorder.auto else 'idle'

    def receive_udp(self, sock, stopped):
        while not stopped.is_set() and not self.closed.is_set():
            try:
                raw, _ = sock.recvfrom(65535)
                self.ingest(raw)
            except socket.timeout:
                continue
            except OSError:
                break

    def stop_udp(self):
        self.udp_stop.set()
        if self.sock:
            self.sock.close()
        if self.udp_thread:
            self.udp_thread.join(timeout=1)
        self.sock = None

    def execute(self, name, body):
        r = self.recorder
        if name == 'connect/show':
            if self.show_window:
                self.show_window()
            return {'ok': True, 'nativeWindow': self.show_window is not None}
        if name.startswith('connect/'):
            if name == 'connect/hub':
                return self._configure_hub(body)
            if r.meta or r.obs.owned:
                raise ValueError('Finaliza la sesión antes de cambiar la configuración')
            if name == 'connect/hub-attach-video':
                if not self.hub_sync:
                    raise ValueError('Disponible solo en VertexConnect Center')
                return self.hub_sync.attach_video_and_enqueue(
                    body.get('externalSessionId'),
                    body.get('videoPath'),
                )
            if name == 'connect/udp':
                self.bind_udp(body.get('port', 5301))
                if self.config.values['complete']:
                    self.config.save(udpPort=self.udp_port)
            elif name == 'connect/forza':
                if not self.status()['connect']['forzaConnected']:
                    raise ValueError('Entra a Forza y conduce hasta recibir telemetría')
                self.forza_confirmed = True
            elif name == 'connect/sim':
                sim_source = body.get('simSource')
                changes = {}
                if sim_source is not None:
                    if sim_source not in ('auto', SIM_FH6, SIM_IRACING):
                        raise ValueError('Simulador inválido')
                    self.source_manager.mode = sim_source
                    changes['simSource'] = sim_source
                    if sim_source in ('auto', SIM_IRACING):
                        self.start_iracing()
                    else:
                        self.stop_iracing()
                    if sim_source == SIM_IRACING:
                        self.stop_udp()
                        with self.live_lock:
                            self.live['udpError'] = None
                    elif not self.sock:
                        try:
                            self.bind_udp(self.udp_port)
                        except ValueError:
                            pass
                if 'reconcileIbt' in body:
                    if not isinstance(body['reconcileIbt'], bool):
                        raise ValueError('Valor inválido para reconciliación .ibt')
                    changes['reconcileIbt'] = body['reconcileIbt']
                    self.adapters[SIM_IRACING].reconcile_ibt = body['reconcileIbt']
                    if self.iracing_source is not None:
                        self.iracing_source.auto_start_disk_telemetry = body['reconcileIbt']
                for key, attr in (('iracingTelemetryDir', 'telemetry_dir'), ('iracingReplayDir', 'replay_dir')):
                    if key in body:
                        raw_dir = str(body.get(key) or '').strip()
                        changes[key] = raw_dir
                        if key == 'iracingTelemetryDir':
                            self.adapters[SIM_IRACING]._custom_telemetry_dir = bool(raw_dir)
                        if raw_dir:
                            setattr(self.adapters[SIM_IRACING], attr, Path(raw_dir).expanduser())
                        self._ini_cache = None
                if body.get('confirmIracing') is True:
                    if not self.status()['connect']['iracingConnected']:
                        raise ValueError('Abre una sesión en iRacing para recibir telemetría')
                    self.iracing_confirmed = True
                if body.get('confirm') is True:
                    st = self.status()['connect']
                    mode = changes.get('simSource', self.config.values.get('simSource', 'auto'))
                    if mode == SIM_IRACING:
                        if not st['iracingConnected']:
                            raise ValueError('Abre una sesión en iRacing para recibir telemetría')
                        self.iracing_confirmed = True
                    elif mode == SIM_FH6:
                        if not st['forzaConnected']:
                            raise ValueError('Entra a Forza y conduce hasta recibir telemetría')
                        self.forza_confirmed = True
                    else:
                        if st['iracingConnected']:
                            self.iracing_confirmed = True
                        if st['forzaConnected']:
                            self.forza_confirmed = True
                        if not (st['iracingConnected'] or st['forzaConnected']):
                            raise ValueError('Entra a iRacing o Forza hasta recibir telemetría')
                if changes:
                    self.config.save(**changes)
                r.auto = self.ready() and self.config.values['auto']
                r.mode = 'armed' if r.auto else 'idle'
            elif name == 'connect/iracing-ini':
                info = enable_iracing_auto_log(
                    telemetry_dir=self.config.values.get('iracingTelemetryDir') or None,
                    auto_log=(self.edition != CENTER),
                )
                self._ini_cache = None
                return {'ok': True, 'iracingIni': info}
            elif name == 'connect/data':
                path = Path(str(body.get('path', ''))).expanduser()
                if not path.is_absolute():
                    raise ValueError('Elige una ruta completa para tus sesiones')
                path.mkdir(parents=True, exist_ok=True)
                import tempfile
                with tempfile.TemporaryFile(dir=path):
                    pass
                self.data = path.resolve()
                r.data = self.data
                r.error = None
                self.preview_cache.clear()
                self.config.save(dataPath=str(self.data))
            elif name == 'connect/obs':
                if not (self.forza_confirmed or self.iracing_confirmed or self.config.values['complete'] or self.edition == CENTER):
                    raise ValueError('Primero conecta tu simulador')
                port = ConnectConfig.port(body.get('port', 4455))
                self.config.save(obsPort=port)
                password = str(body.get('password') or self.config.password())
                # Protect before connecting; never persist plaintext credentials.
                secret = protect_password(password)
                try:
                    super().execute('obs', dict(port=port, password=password))
                except ValueError as err:
                    if not (self.config.values.get('autoLaunchObs') or self.edition == CENTER):
                        raise
                    res = self._try_launch_obs_background(force=True)
                    if not (res and res.get('launched')):
                        raise
                    last_err = err
                    for _ in range(12):
                        time.sleep(1.0)
                        try:
                            super().execute('obs', dict(port=port, password=password))
                            last_err = None
                            break
                        except ValueError as retry_err:
                            last_err = retry_err
                    if last_err is not None:
                        raise last_err
                self._obs_launching_until = 0.0
                effective_password = getattr(r.obs, 'password', None)
                if effective_password and effective_password != password:
                    secret = protect_password(effective_password)
                self.config.save(obsPort=port, obsSecret=secret)
                self._sync_obs_scenes()
                self._maybe_apply_center_obs_preset()
                setup = self._refresh_obs_setup()
                if setup and not self.config.values['complete']:
                    suggested = setup.get('suggestedScenes') or {}
                    scene_changes = {}
                    if not self.config.values.get('obsSceneIracing') and suggested.get(SIM_IRACING):
                        scene_changes['obsSceneIracing'] = suggested[SIM_IRACING]
                    if not self.config.values.get('obsSceneFh6') and suggested.get(SIM_FH6):
                        scene_changes['obsSceneFh6'] = suggested[SIM_FH6]
                    if scene_changes:
                        self.config.save(**scene_changes)
                        self._sync_obs_scenes()
                self._maybe_autocomplete_center()
                self.setup_error = None
                r.auto = self.ready() and self.config.values['auto']
                r.mode = 'armed' if r.auto else 'idle'
            elif name == 'connect/obs-check':
                if not (r.obs.enabled and r.obs.ws is not None):
                    raise ValueError('Conecta OBS primero')
                inspect = getattr(r.obs, 'inspect_setup', None)
                if not inspect:
                    raise ValueError('Diagnóstico de OBS no disponible')
                if self.edition == CENTER:
                    try:
                        setup = inspect(streaming_preset=True)
                    except TypeError:
                        setup = inspect()
                else:
                    setup = inspect()
                return {'ok': True, 'setup': setup}
            elif name == 'connect/obs-autoconfig':
                if not (r.obs.enabled and r.obs.ws is not None):
                    raise ValueError('Conecta OBS primero')
                target_sim = str(body.get('sim') or self.config.values.get('simSource', SIM_IRACING))
                if target_sim not in (SIM_IRACING, SIM_FH6):
                    target_sim = SIM_IRACING
                auto_cfg = getattr(r.obs, 'auto_configure_center', None)
                if auto_cfg:
                    res = auto_cfg(target_sim)
                    scene_name = res.get('sceneName')
                    changes = dict(obsStreamingPresetVersion=CENTER_OBS_STREAMING_PRESET)
                    if scene_name:
                        if target_sim == SIM_IRACING:
                            changes['obsSceneIracing'] = scene_name
                        else:
                            changes['obsSceneFh6'] = scene_name
                    self.config.save(**changes)
                    self._sync_obs_scenes()
                    return {
                        'ok': True,
                        'sceneName': scene_name,
                        'alignedCount': res.get('alignedCount', 0),
                        'setup': res.get('setup'),
                    }
                fix = getattr(r.obs, 'apply_recommended_output', None)
                setup = fix(target_720p30=(self.edition == CENTER)) if fix else None
                return {'ok': True, 'sceneName': None, 'alignedCount': 0, 'setup': setup}
            elif name == 'connect/obs-fix-output':
                if not (r.obs.enabled and r.obs.ws is not None):
                    raise ValueError('Conecta OBS primero')
                fix = getattr(r.obs, 'apply_recommended_output', None)
                if not fix:
                    raise ValueError('Ajuste automático de OBS no disponible')
                if self.edition == CENTER:
                    try:
                        setup = fix(target_720p30=True)
                    except TypeError:
                        setup = fix()
                    self.config.save(obsStreamingPresetVersion=CENTER_OBS_STREAMING_PRESET)
                else:
                    setup = fix()
                return {'ok': True, 'setup': setup}
            elif name == 'connect/obs-scene':
                if not (r.obs.enabled and r.obs.ws is not None):
                    raise ValueError('Conecta OBS primero')
                action = str(body.get('action') or 'bind')
                if action == 'create':
                    target_sim = str(body.get('sim') or self.config.values.get('simSource', 'auto'))
                    if target_sim == 'auto':
                        targets = [SIM_IRACING, SIM_FH6]
                    elif target_sim in (SIM_IRACING, SIM_FH6):
                        targets = [target_sim]
                    else:
                        raise ValueError('Simulador inválido para escena de OBS')
                    create = getattr(r.obs, 'create_sim_scene', None)
                    if not create:
                        raise ValueError('Creación de escena en OBS no disponible')
                    created = {}
                    changes = {}
                    for sim_id in targets:
                        res = create(sim_id)
                        created[sim_id] = res['sceneName']
                        if sim_id == SIM_IRACING:
                            changes['obsSceneIracing'] = res['sceneName']
                        elif sim_id == SIM_FH6:
                            changes['obsSceneFh6'] = res['sceneName']
                    if changes:
                        self.config.save(**changes)
                        self._sync_obs_scenes()
                    return {'ok': True, 'created': created, 'setup': getattr(r.obs, 'setup_info', None)}
                if action == 'activate':
                    setter = getattr(r.obs, 'set_current_scene', None)
                    if not setter:
                        raise ValueError('Cambio de escena en OBS no disponible')
                    setup = setter(body.get('sceneName', ''))
                    return {'ok': True, 'setup': setup}
                if action == 'bind':
                    changes = {}
                    if 'obsSceneIracing' in body:
                        changes['obsSceneIracing'] = str(body.get('obsSceneIracing') or '').strip()
                    if 'obsSceneFh6' in body:
                        changes['obsSceneFh6'] = str(body.get('obsSceneFh6') or '').strip()
                    if changes:
                        self.config.save(**changes)
                        self._sync_obs_scenes()
                    activate = str(body.get('activate') or '').strip()
                    if activate:
                        setter = getattr(r.obs, 'set_current_scene', None)
                        if setter and not getattr(r.obs, 'external_recording', False):
                            try:
                                setter(activate)
                            except Exception:
                                pass
                    return {'ok': True, 'setup': getattr(r.obs, 'setup_info', None)}
                raise ValueError('Acción de escena en OBS desconocida')
            elif name == 'connect/video':
                if not self.config.values['complete']:
                    raise ValueError('Completa la configuración inicial primero')
                only = body.get('telemetryOnly')
                if not isinstance(only, bool):
                    raise ValueError('Modo de video inválido')
                if only:
                    super().execute('obs-disable', {})
                self.config.save(telemetryOnly=only)
                self.setup_error = None
                r.auto = self.ready() and self.config.values['auto']
                r.mode = 'armed' if r.auto else 'idle'
            elif name == 'connect/startup':
                changes = {}
                if 'launchWithWindows' in body:
                    want_win = bool(body.get('launchWithWindows'))
                    set_startup_enabled(self.edition, want_win)
                    changes['launchWithWindows'] = want_win
                if 'autoLaunchObs' in body:
                    changes['autoLaunchObs'] = bool(body.get('autoLaunchObs'))
                if 'obsExecutablePath' in body:
                    changes['obsExecutablePath'] = str(body.get('obsExecutablePath') or '').strip()
                if changes:
                    self.config.save(**changes)
                if (
                    self.config.values.get('autoLaunchObs')
                    and not self.config.values.get('telemetryOnly')
                    and r.obs.ws is None
                ):
                    self._last_obs_launch_at = 0.0
                    self._try_launch_obs_background()
                return {'ok': True}
            elif name == 'connect/complete':
                if not (self.forza_confirmed or self.iracing_confirmed or self.config.values['complete']):
                    raise ValueError('Primero confirma la conexión con tu simulador')
                only = body.get('telemetryOnly') is True
                if not only and not (r.obs.enabled and r.obs.ws is not None):
                    raise ValueError('Conecta OBS o elige grabar solo telemetría')
                if only:
                    super().execute('obs-disable', {})
                self.config.save(complete=True, udpPort=self.udp_port, telemetryOnly=only,
                                 auto=body.get('auto', True) is True, dataPath=str(self.data))
                self.setup_error = None
                r.auto = self.config.values['auto']
                r.mode = 'armed' if r.auto else 'idle'
            else:
                raise ValueError('Operación de VertexConnect desconocida')
            return {'ok': True}
        if name == 'start' and not self.ready():
            raise ValueError('Completa la configuración de VertexConnect antes de grabar')
        if name == 'auto' and body.get('enabled') and not self.ready():
            raise ValueError('Conecta OBS o selecciona solo telemetría en VertexConnect')
        result = super().execute(name, body)
        if name == 'auto':
            self.config.save(auto=r.auto)
        elif name == 'obs':
            self.config.save(obsPort=r.obs.port, obsSecret=protect_password(r.obs.password), telemetryOnly=False)
            self.setup_error = None
            r.auto = self.config.values['complete'] and self.config.values['auto']
        elif name == 'obs-disable':
            self.config.save(telemetryOnly=True)
        return result

    def _configure_hub(self, body):
        """VertexConnect Center only: center Hub URL + simulator token (allowed while recording)."""
        if not self.hub_sync:
            raise ValueError('La conexión con centros está disponible solo en VertexConnect Center')
        hub_url = body.get('hubUrl')
        if hub_url is not None:
            cleaned = str(hub_url).strip().rstrip('/')
            if cleaned and not cleaned.startswith(('https://', 'http://')):
                raise ValueError('La URL del centro debe empezar con https://')
        token = body.get('token')
        if token is not None and str(token).strip() and len(str(token).strip()) < 20:
            raise ValueError('El token del simulador no es válido. Cópialo completo desde el panel del centro.')
        self.config.set_hub(
            enabled=body.get('enabled'),
            hub_url=hub_url,
            token=token if (token is None or str(token).strip()) else None,
            delete_local_video=body.get('deleteLocalVideoAfterUpload'),
        )
        if body.get('clearToken') is True:
            self.config.set_hub(token='')
        self.hub_sync.reset_authorization()
        if not self.hub_sync.is_configured():
            with self.lock:
                meta = self.recorder.meta
                if meta:
                    self.request_finish('hub-auth-lost', expected_sid=meta.get('id'), expected_reservation_id=meta.get('reservationId'))
        heartbeat = self.hub_sync.send_heartbeat() if self.hub_sync.is_configured() else None
        self.hub_sync.start()
        if self.hub_sync.is_configured():
            self.hub_sync.unblock_auth_queue()
        state = self.hub_sync.state()
        if state['configured'] and heartbeat is None:
            raise ValueError(f"No se pudo contactar al centro: {state.get('lastError') or 'sin respuesta'}")
        return {'ok': True, 'hub': state, 'online': heartbeat is not None}

    def close(self):
        if self.hub_sync:
            self.hub_sync.stop()
        self.monitor_stop.set()
        if self.monitor_thread:
            self.monitor_thread.join(timeout=1)
        self.stop_udp()
        super().close()
