"""Race lifecycle and a pause-free analysis clock, independent from transport/UI."""
import json
import re
import time
import uuid
from pathlib import Path

from sims import get_adapter
from sims.schema import SIM_FH6

CATALOG_PATH = Path(__file__).parent/'cars.json'
CARS = json.loads(CATALOG_PATH.read_text(encoding='utf-8')) if CATALOG_PATH.exists() else {}
SESSION_ID_RE = re.compile(r'^[0-9a-f]{32}$')


def session_json_files(data_dir):
    directory = Path(data_dir)
    if not directory.is_dir():
        return []
    return [p for p in directory.glob('*.json') if SESSION_ID_RE.match(p.stem)]


def car_name(ordinal):
    return CARS.get(str(ordinal), f'Vehículo #{ordinal}')


class Recorder:
    PAUSE_AFTER = .6
    END_CONFIRM = 1.5

    def __init__(
        self,
        data,
        obs,
        ownership_path=None,
        adapters=None,
        auto_record_gate=None,
        require_gate_for_manual=False,
        reservation_id_provider=None,
        auth_watchdog=None,
    ):
        self.data = Path(data)
        self.data.mkdir(exist_ok=True, parents=True)
        self.obs = obs
        self.ownership_path = Path(ownership_path) if ownership_path else None
        self.adapters = dict(adapters) if adapters else {}
        self.active_adapter = None
        self.on_session_finished = None
        self.auto_record_gate = auto_record_gate
        self.require_gate_for_manual = bool(require_gate_for_manual)
        self.reservation_id_provider = reservation_id_provider
        self.auth_watchdog = auth_watchdog
        self.authorization_provider = None
        self.recording_authorization = None
        self._pending_obs_stop_sid = None
        self.auto = True
        self.meta = None
        self.file = None
        self.mode = 'armed'
        self.last = None
        self.last_row = None
        self.t = 0
        self.negative_since = None
        self.inactive_since = None
        self.block_auto = False
        self.segment = None
        self.paused_video = None
        self._reconcile_state = None
        self.error = None
        self.last_saved = None
        self.revision = 0

    def _adapter(self, sim_id=None):
        key = sim_id or SIM_FH6
        adapter = self.adapters.get(key)
        if adapter is None:
            adapter = get_adapter(key)
            self.adapters[key] = adapter
        return adapter

    def _lease_path(self):
        return self.ownership_path if self.ownership_path is not None else self.data / '.obs-owned.json'

    def _write_obs_lease(self):
        """Called after the idle preflight, before OBS receives StartRecord."""
        self.meta['obsStartPending'] = True
        self.persist()
        path = self._lease_path()
        path.parent.mkdir(exist_ok=True, parents=True)
        payload = dict(
            sessionId=self.meta['id'],
            dataPath=str(self.data.resolve()),
            obsPort=getattr(self.obs, 'port', 4455),
            startedAt=time.time(),
        )
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        temporary.replace(path)
        self._check_recording_authorization()

    def _read_obs_lease(self):
        path = self._lease_path()
        try:
            if not path.is_file():
                return None
            data = json.loads(path.read_text(encoding='utf-8'))
            return data if isinstance(data, dict) and data.get('sessionId') else None
        except (OSError, ValueError):
            return None

    def _clear_obs_lease(self):
        try:
            self._lease_path().unlink(missing_ok=True)
        except OSError:
            pass

    @staticmethod
    def _expected_video_duration(meta):
        segments = meta.get('syncSegments') or []
        if not segments:
            return None
        last = segments[-1]
        vstart = last.get('videoStart')
        tstart = last.get('tStart')
        tend = last.get('tEnd')
        if not all(isinstance(v, (int, float)) for v in (vstart, tstart, tend)):
            return None
        return float(vstart) + max(0.0, float(tend) - float(tstart))

    def _quarantine_video(self, meta, reason):
        if self.require_gate_for_manual or self.authorization_provider or meta.get('reservationId'):
            meta['videoQuarantined'] = True
            meta.setdefault('videoQuarantineReason', reason)
            meta['syncState'] = 'error'
            meta['videoPath'] = None

    def _finalize_orphan_session(self, session_path, video_path=None):
        try:
            if not session_path.is_file():
                return
            meta = json.loads(session_path.read_text(encoding='utf-8'))
            if meta.get('id') != session_path.stem:
                return
            meta.pop('obsStartPending', None)
            self._quarantine_video(meta, 'obs-recovered-stop')
            if video_path and not meta.get('videoQuarantined') and not meta.get('videoPath'):
                meta['videoPath'] = video_path
            if meta.get('ended') is None:
                segments = meta.get('syncSegments') or []
                duration = meta.get('duration')
                if not isinstance(duration, (int, float)):
                    duration = float(segments[-1]['tEnd']) if segments and isinstance(segments[-1].get('tEnd'), (int, float)) else 0.0
                meta['ended'] = time.time()
                meta['duration'] = duration
                meta.setdefault('events', []).append(dict(type='end', t=duration, reason='recovered-after-restart'))
            temporary = session_path.with_suffix('.tmp')
            temporary.write_text(json.dumps(meta, ensure_ascii=False), encoding='utf-8')
            temporary.replace(session_path)
            return meta
        except (OSError, ValueError):
            return None

    def _find_legacy_orphan_session(self):
        if not self.data.is_dir():
            return None, None
        candidates = sorted(session_json_files(self.data), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in candidates[:10]:
            try:
                meta = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if meta.get('ended') is None and not meta.get('videoPath') and meta.get('syncSegments'):
                return path, meta
        return None, None

    def recover_obs_recording(self):
        """Recover an OBS recording left active/paused by a previous VertexLab instance."""
        if self.meta or self.obs.owned or not getattr(self.obs, 'enabled', False):
            return False
        lease = self._read_obs_lease()
        # In Center, a paused external recording is never proof of ownership.
        legacy_path, legacy_meta = (None, None) if lease or self.require_gate_for_manual else self._find_legacy_orphan_session()
        if not lease and not legacy_meta:
            return False
        if lease and (str(lease.get('obsPort', 4455)) != str(getattr(self.obs, 'port', 4455))
                      or not SESSION_ID_RE.fullmatch(str(lease['sessionId']))):
            return False
        status = getattr(self.obs, 'last_record_status', None)
        if status is None:
            request = getattr(self.obs, 'request', None)
            if not request or getattr(self.obs, 'ws', None) is None:
                return False
            try:
                status = request('GetRecordStatus')
            except Exception:
                return False
        if not isinstance(status, dict) or not isinstance(status.get('outputActive'), bool):
            return False
        target_path = None
        if lease:
            session_dir = Path(lease.get('dataPath') or self.data)
            target_path = session_dir / (lease['sessionId'] + '.json')
            try:
                meta = json.loads(target_path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                return False
            if not isinstance(meta, dict) or meta.get('id') != lease['sessionId']:
                return False
            self._pending_obs_stop_sid = lease['sessionId']
            if not status['outputActive']:
                restore = getattr(self.obs, 'restore_pending_start', None)
                started = lease.get('startedAt')
                if (meta.get('obsStartPending') and restore and isinstance(started, (int, float))
                        and restore(started)):
                    return False
                self.complete_recovered_obs_stop()
                return False
            # Only use confirmed footage as a lower bound. The analysis clock
            # may have advanced while OBS was paused or unavailable.
            segments = meta.get('syncSegments') or []
            baseline = segments[-1].get('videoStart') if segments else None
            actual = status.get('outputDuration')
            if (isinstance(baseline, (int, float)) and isinstance(actual, (int, float))
                    and actual + 500 < baseline * 1000):
                self.complete_recovered_obs_stop()
                return False
        elif legacy_meta and status['outputActive'] and status.get('outputPaused') is True:
            expected = self._expected_video_duration(legacy_meta)
            actual = status.get('outputDuration')
            if expected is not None and isinstance(actual, (int, float)) and abs(expected - actual / 1000.0) <= 5.0:
                target_path = legacy_path

        if target_path is None:
            return False

        self._pending_obs_stop_sid = target_path.stem
        self.obs.owned = True
        self.finish('obs-recovered-stop')
        return not self.obs.owned

    def status(self):
        return dict(mode=self.mode, auto=self.auto, recording=self.meta['id'] if self.meta else None,
                    recordingSim=self.meta.get('sim', SIM_FH6) if self.meta else None,
                    sessionName=self.meta['name'] if self.meta else None, elapsed=self.t,
                    error=self.error, lastSaved=self.last_saved, revision=self.revision,
                    obs=self.obs.status())

    def persist(self):
        if self.meta:
            self.data.mkdir(exist_ok=True, parents=True)
            path = self.data/(self.meta['id']+'.json')
            temporary = path.with_suffix('.tmp')
            temporary.write_text(json.dumps(self.meta, ensure_ascii=False), encoding='utf-8')
            temporary.replace(path)

    def obs_call(self, method):
        try:
            return getattr(self.obs, method)()
        except Exception as e:
            self.error = str(e)
            self.obs.error = self.error
            if self.meta:
                if method in ('pause', 'resume', 'stop'):
                    self._quarantine_video(self.meta, 'obs-' + method + '-unconfirmed')
                self.meta['syncState'] = 'error'
                self.meta['events'].append(dict(type='obs-error', t=self.t, message=self.error))
                self.persist()
            return None

    def _check_recording_authorization(self):
        if self.authorization_provider is not None:
            current = self.authorization_provider()
            if current is None or current != self.recording_authorization:
                raise ValueError('Cambió la autorización del centro durante el inicio de la grabación.')

    def begin(self, wall, row=None, name=None, manual=False, sim=None, authorization=None, received_at=None):
        if self.meta:
            raise ValueError('Ya hay una sesión abierta')
        if self.obs.owned or self._pending_obs_stop_sid:
            raise ValueError('OBS conserva una grabación pendiente. Reintenta finalizarla antes de grabar otra sesión.')
        if self.authorization_provider is not None:
            current = self.authorization_provider()
            if current is None or (authorization is not None and current != authorization):
                raise ValueError('No hay una sesión de miembro autorizada activa para grabar.')
            authorization = current
        if self.auto_record_gate is not None and (not manual or self.require_gate_for_manual):
            if not self.auto_record_gate(row):
                raise ValueError('No hay una sesión de miembro autorizada activa para grabar.')
        self.data.mkdir(exist_ok=True, parents=True)
        name = name.strip() if name else None
        if manual and not name:
            counter_path = self.data/'.manual-sequence'
            try:
                counter = int(counter_path.read_text())
            except (FileNotFoundError, ValueError):
                counter = 0
            for path in session_json_files(self.data):
                match = re.fullmatch(r'Sesión libre (\d+)', json.loads(path.read_text(encoding='utf-8')).get('name', ''))
                if match:
                    counter = max(counter, int(match[1]))
            counter += 1
            temporary = self.data/'.manual-sequence.tmp'
            temporary.write_text(str(counter))
            temporary.replace(counter_path)
            name = f'Sesión libre {counter:03d}'
        sim_id = (row or {}).get('sim') or sim or SIM_FH6
        adapter = self._adapter(sim_id)
        meta = dict(id=uuid.uuid4().hex, name='', created=time.time() if received_at is None else received_at,
                    offset=0, version=2, automatic=not manual, events=[],
                    syncSegments=[], syncState='none', ended=None, videoPath=None)
        if authorization is not None:
            meta['reservationId'] = authorization[0]
            meta['authorizationGeneration'] = authorization[1]
        elif callable(self.reservation_id_provider):
            res_id = self.reservation_id_provider()
            if res_id:
                meta['reservationId'] = str(res_id)
        meta.update(adapter.initial_metadata(row))
        meta['name'] = name or adapter.default_session_name(meta)
        handle = (self.data/(meta['id']+'.jsonl')).open('a', encoding='utf-8')
        try:
            self.recording_authorization = authorization
            self.meta = meta
            self.active_adapter = adapter
            self.file = handle
            self.mode = 'recording'
            self.t = 0
            self.last = wall
            self.last_row = None
            self.segment = None
            self.paused_video = None
            self._reconcile_state = None
            self.negative_since = None
            self.inactive_since = None
            self.error = None
            on_begin = getattr(adapter, 'on_session_begin', None)
            if on_begin:
                on_begin(meta)
            prep_scene = getattr(self.obs, 'prepare_scene_for_sim', None)
            if prep_scene and getattr(self.obs, 'enabled', False):
                try:
                    prep_scene(sim_id)
                except Exception:
                    pass
            self._check_recording_authorization()
            with_preflight = hasattr(self.obs, 'before_start')
            if with_preflight:
                self.obs.before_start = self._write_obs_lease
            try:
                anchor = self.obs_call('start')
            finally:
                if with_preflight:
                    self.obs.before_start = None
            if self.obs.owned and not with_preflight:
                self._write_obs_lease()
            if not getattr(self.obs, 'stop_pending', False):
                meta.pop('obsStartPending', None)
            if not self.obs.owned:
                self._clear_obs_lease()
            if self.error:
                self._quarantine_video(meta, 'obs-start-unconfirmed')
            self._check_recording_authorization()
            if anchor:
                self.set_segment(anchor, wall, baseline=0)
            self.persist()
            self.revision += 1
            return self.meta['id']
        except Exception:
            if self.obs.owned:
                self._quarantine_video(meta, 'obs-start-interrupted')
                self.finish('obs-start-interrupted')
                raise
            try:
                handle.close()
            except OSError:
                pass
            self.meta = None
            self.active_adapter = None
            self.file = None
            self.mode = 'armed' if self.auto else 'idle'
            self.segment = None
            self.paused_video = None
            self._reconcile_state = None
            self.negative_since = None
            raise

    def _finalize_pending_reconcile(self):
        st = getattr(self, '_reconcile_state', None)
        if not st:
            return
        seg = st['segment']
        diag = seg.setdefault('syncDiag', {})
        diag['resumePendingReconcile'] = False
        diag['reconcileTimedOut'] = True
        diag['syncQuality'] = 'uncertain'
        seg['syncUncertain'] = True
        self._reconcile_state = None

    def _maybe_reconcile_segment(self, wall):
        st = getattr(self, '_reconcile_state', None)
        if not st or self.segment is not st['segment']:
            return
        if wall - st['started_wall'] > st['max_window']:
            self._finalize_pending_reconcile()
            self.persist()
            return
        if wall - st['last_poll_wall'] < st['poll_interval']:
            return
        st['last_poll_wall'] = wall
        try:
            sample = self.obs.anchor()
        except Exception:
            return
        if not isinstance(sample, dict) or not sample.get('active') or sample.get('paused'):
            return
        baseline = st['baseline']
        vid = sample.get('video')
        swall = sample.get('wall')
        unc = sample.get('uncertainty') or 0.0
        if not (isinstance(vid, (int, float)) and isinstance(swall, (int, float))):
            return
        if baseline is not None and vid <= baseline + 1e-6:
            return
        # Guard against backwards clock jump on recovery sample
        prev_video = st['samples'][-1][1] if st['samples'] else (baseline or 0.0)
        if vid < prev_video - 1e-6:
            return
        est_t = self.t + max(0.0, float(swall) - float(wall))
        st['samples'].append((float(swall), float(vid), float(unc), est_t))
        off = float(vid) - float(swall) - float(unc)
        if st['best_offset'] is None or off - st['best_offset'] > 0.015:
            st['best_offset'] = off
            st['last_jump_wall'] = float(swall)
            st['steps_since_jump'] = 0
        elif float(vid) > prev_video + 1e-6:
            st['steps_since_jump'] += 1
        if st['steps_since_jump'] >= 3 and (float(swall) - st['last_jump_wall']) >= 0.25:
            seg = st['segment']
            old_vs = float(seg['videoStart'])
            best_swall, best_vid, best_unc, best_t = max(
                st['samples'], key=lambda item: item[1] - item[0] - item[2]
            )
            new_vs = best_vid - (best_t - seg['tStart'])
            prev_video_end = st['prev_video_end']
            clamped = False
            if prev_video_end is not None and new_vs < prev_video_end:
                new_vs = prev_video_end
                clamped = True
            new_vs = round(new_vs, 6)
            seg['videoStart'] = new_vs
            seg.pop('syncUncertain', None)
            diag = seg.setdefault('syncDiag', {})
            diag['resumePendingReconcile'] = False
            diag['resumeAdvanced'] = True
            diag['resumeStable'] = True
            diag['clamped'] = clamped
            diag['reconciledAt'] = round(self.t, 3)
            diag['reconcileDeltaMs'] = round(1000.0 * (new_vs - old_vs), 1)
            diag['syncQuality'] = 'reconciled'
            if prev_video_end is not None:
                diag['videoGapFromPrev'] = round(new_vs - prev_video_end, 6)
            self._reconcile_state = None
            self.persist()

    def set_segment(self, anchor, wall, baseline=None):
        # Only backdate coverage by footage actually confirmed since start or
        # the confirmed pause. Never subtract the entire cumulative OBS duration
        # on resume. Timestamped queued UDP packets remain on their receive clock.
        prev_video_end = None
        if self.meta.get('syncSegments'):
            prev = self.meta['syncSegments'][-1]
            prev_video_end = prev['videoStart'] + max(0.0, prev['tEnd'] - prev['tStart'])
        candidates = []
        for val in (baseline, anchor.get('resumeBaseline'), prev_video_end):
            if isinstance(val, (int, float)) and not isinstance(val, bool) and val >= 0:
                candidates.append(float(val))
        effective_baseline = max(candidates) if candidates else None
        pending_reconcile = bool(anchor.get('resumePendingReconcile')) or (anchor.get('resumeAdvanced') is False)
        clamped = False
        if anchor.get('resumeAdvanced') is False:
            # Frozen outputDuration: keep segment anchored at resume start (never shift tStart forward).
            coverage_start = self.t
            raw_video_start = effective_baseline if effective_baseline is not None else anchor['video']
            video_start = raw_video_start
            if prev_video_end is not None and anchor['video'] < prev_video_end:
                clamped = True
        else:
            anchor_t = self.t + max(0, anchor['wall']-wall)
            footage = max(0, anchor['video']-effective_baseline) if effective_baseline is not None else 0
            coverage_start = max(self.t, anchor_t-footage)
            raw_video_start = anchor['video']+coverage_start-anchor_t
            video_start = raw_video_start
            if prev_video_end is not None and video_start < prev_video_end:
                video_start = prev_video_end
                clamped = True
        self.segment = dict(tStart=coverage_start, tEnd=coverage_start,
                            videoStart=video_start,
                            uncertainty=anchor['uncertainty'], wallAnchor=anchor['wall'])
        if pending_reconcile:
            self.segment['syncUncertain'] = True
        if prev_video_end is not None or anchor.get('resumeBaseline') is not None or pending_reconcile:
            self.segment['syncDiag'] = dict(
                resumeBaseline=anchor.get('resumeBaseline'),
                resumeAdvanced=anchor.get('resumeAdvanced'),
                resumeStable=anchor.get('resumeStable'),
                resumeAdvanceWait=anchor.get('resumeAdvanceWait'),
                resumePendingReconcile=pending_reconcile,
                videoGapFromPrev=round(video_start - prev_video_end, 6) if prev_video_end is not None else None,
                clamped=clamped,
                anchorMethod=anchor.get('method'),
                syncQuality='uncertain' if pending_reconcile else 'verified',
            )
        if anchor.get('observations'):
            self.segment['anchorObservations'] = anchor['observations']
            self.segment['anchorMethod'] = anchor['method']
        self.meta['syncSegments'].append(self.segment)
        if self.meta['syncState'] != 'error':
            self.meta['syncState'] = 'estimated'
        if pending_reconcile:
            self._reconcile_state = dict(
                segment=self.segment,
                prev_video_end=prev_video_end,
                baseline=effective_baseline,
                started_wall=wall,
                last_poll_wall=wall,
                max_window=5.0,
                poll_interval=0.20,
                samples=[],
                last_jump_wall=None,
                best_offset=None,
                steps_since_jump=0,
            )
        else:
            self._reconcile_state = None

    def pause(self, reason='silence'):
        if self.mode != 'recording':
            return
        self._finalize_pending_reconcile()
        self.mode = 'paused'
        self.meta['events'].append(dict(type='pause', t=self.t, reason=reason))
        anchor = self.obs_call('pause')
        self.paused_video = anchor['video'] if anchor else None
        if self.authorization_provider is not None and (
                not self.obs.enabled or (anchor and anchor.get('active') and anchor.get('paused'))):
            # A confirmed garage pause can precede the Hub's notification of checkout.
            self.meta['capturePausedAt'] = time.time()
        self.persist()

    def heartbeat(self, wall):
        if self.meta and ((self.authorization_provider is not None
                           and self.authorization_provider() != self.recording_authorization)
                          or (callable(self.auth_watchdog) and not self.auth_watchdog())):
            self.finish('hub-auth-lost')
            return
        adapter_pause = getattr(self.active_adapter, 'pause_after', None)
        pause_after = self.PAUSE_AFTER if adapter_pause is None else adapter_pause
        if self.meta and self.last is not None and wall-self.last >= pause_after:
            self.pause()

    def complete_recovered_obs_stop(self, video_path=None):
        """Finalize only the session named by the pending stop, including after restart."""
        if self.meta or self.obs.owned:
            return False
        target_sid = self._pending_obs_stop_sid
        if not target_sid:
            return False
        lease = self._read_obs_lease()
        directory = self.data
        if lease and lease.get('sessionId') == target_sid:
            directory = Path(lease.get('dataPath') or self.data)
        meta = self._finalize_orphan_session(directory / (target_sid + '.json'), video_path)
        if meta is None:
            self.error = 'No se pudo recuperar la sesión pendiente de OBS.'
            return False
        if self.on_session_finished:
            try:
                self.on_session_finished(meta)
            except Exception as error:
                self.error = str(error)
                return False
        self._pending_obs_stop_sid = None
        self._clear_obs_lease()
        self.error = self.obs.error = None
        self.revision += 1
        return True

    def reconcile_obs(self):
        """Retry unresolved commands even when the WebSocket never disconnected."""
        if self.meta is None:
            self.finish('obs-recovered-stop')
            return
        if self.authorization_provider and self.authorization_provider() != self.recording_authorization:
            self._quarantine_video(self.meta, 'obs-authorization-changed')
            self.finish('hub-auth-lost')
            return
        if getattr(self.obs, 'pause_interrupted', False) and not self.meta.get('videoQuarantined'):
            self._quarantine_video(self.meta, 'obs-pause-interrupted')
            self.persist()
        if self.obs.owned and getattr(self.obs, 'stop_pending', False):
            self.obs_call('stop')
        if not self.obs.owned:
            self.meta.pop('obsStartPending', None)
            self._quarantine_video(self.meta, 'obs-output-lost')
            self._clear_obs_lease()
            self.persist()

    def finish(self, reason='manual'):
        if not self.meta:
            # Retry a failed stop without silently abandoning a recording we own.
            path = self.obs_call('stop') if self.obs.owned else None
            if not self.obs.owned:
                self.complete_recovered_obs_stop(path)
            return
        was_owned = self.obs.owned
        path = self.obs_call('stop')
        still_owned = bool(self.obs.owned)
        if was_owned and not path:
            self._quarantine_video(self.meta, 'obs-stop-unconfirmed')
        if getattr(self.obs, 'pause_interrupted', False):
            self._quarantine_video(self.meta, 'obs-pause-interrupted')
        if still_owned:
            self._pending_obs_stop_sid = self.meta['id']
            self._quarantine_video(self.meta, 'obs-stop-unconfirmed')
        if path and not self.meta.get('videoQuarantined'):
            self.meta['videoPath'] = path
        self._finalize_pending_reconcile()
        self.meta['ended'] = time.time()
        self.meta['duration'] = self.t
        self.meta['events'].append(dict(type='end', t=self.t, reason=reason))
        finished_meta = dict(self.meta)
        finished_adapter = self.active_adapter
        finished_data = self.data
        try:
            self.persist()
            self.last_saved = self.meta['id']
            if not still_owned:
                self._clear_obs_lease()
                self._pending_obs_stop_sid = None
        finally:
            if self.file:
                try:
                    self.file.close()
                except OSError:
                    pass
            self.meta = None
            self.active_adapter = None
            self.file = None
            self.mode = 'armed' if self.auto else 'idle'
            self.segment = None
            self.negative_since = None
            self.inactive_since = None
            self.revision += 1
            if reason == 'manual':
                self.block_auto = True

        on_finished = getattr(finished_adapter, 'on_session_finished', None)
        if on_finished:
            try:
                updated = on_finished(finished_data, finished_meta)
                if updated and updated != finished_meta:
                    finished_meta = updated
                    self.revision += 1
            except Exception:
                pass
        if not still_owned and self.on_session_finished:
            try:
                self.on_session_finished(finished_meta)
            except Exception:
                pass

    def on_sim_disconnect(self, sim_id, wall=None):
        if self.meta and self.meta.get('sim', SIM_FH6) == sim_id:
            adapter = self.active_adapter or self._adapter(sim_id)
            self.finish(getattr(adapter, 'end_reason', 'sim-disconnected'))
        self.block_auto = False

    def feed(self, row, wall, authorization=None, received_at=None):
        if self.authorization_provider is not None:
            current = self.authorization_provider()
            if self.meta and current != self.recording_authorization:
                self.finish('hub-auth-lost')
            if current is None:
                if self.auto_record_gate:
                    self.auto_record_gate(row)  # Request a throttled refresh.
                return
            if authorization is not None and current != authorization:
                return
            authorization = current
        sim_id = row.get('sim') or (self.meta.get('sim', SIM_FH6) if self.meta else SIM_FH6)
        if self.meta and self.meta.get('sim', SIM_FH6) != sim_id:
            return
        adapter = self.active_adapter if (self.meta and self.active_adapter) else self._adapter(sim_id)
        manual = self.meta is not None and not self.meta['automatic']
        in_event = adapter.is_in_event(row, manual=manual)
        if not in_event:
            self.block_auto = False
            if self.meta:
                end_while_inactive = getattr(adapter, 'should_end_while_inactive', None)
                if end_while_inactive:
                    end_reason = end_while_inactive(row, self.meta)
                    if end_reason:
                        self.finish(end_reason)
                        return
                debounce = getattr(adapter, 'pause_debounce_seconds', 0.0) or 0.0
                if debounce > 0:
                    if self.inactive_since is None:
                        self.inactive_since = wall
                    if wall - self.inactive_since >= debounce:
                        self.pause('inactive-event')
                else:
                    self.pause('inactive-event')
                confirm_window = getattr(adapter, 'end_confirm_seconds', self.END_CONFIRM)
                if sim_id == SIM_FH6:
                    confirm_window = self.END_CONFIRM
                if confirm_window is not None and adapter.should_confirm_end(row):
                    if self.negative_since is None:
                        self.negative_since = wall
                    elif wall-self.negative_since >= confirm_window:
                        self.finish(getattr(adapter, 'end_reason', 'returned-to-free-roam'))
                else:
                    self.negative_since = None
            return

        self.negative_since = None
        self.inactive_since = None
        if self.meta and self.last_row:
            if adapter.should_split(self.last_row, row, self.meta):
                self.finish('new-event')
        if not self.meta:
            if not self.auto or self.block_auto or self.obs.owned or self._pending_obs_stop_sid:
                return
            if self.auto_record_gate is not None and not self.auto_record_gate(row):
                return
            self.begin(wall, row, authorization=authorization, received_at=received_at)
            adapter = self.active_adapter or adapter

        resumed = self.mode == 'paused'
        if self.last is not None:
            # A resumed section advances by one sample, never by the pause length.
            self.t += 0 if resumed else max(0, wall-self.last)
        if resumed:
            self.meta.pop('capturePausedAt', None)
            self.mode = 'recording'
            self.meta['events'].append(dict(type='resume', t=self.t))
            self.segment = None
            anchor = self.obs_call('resume')
            if getattr(self.obs, 'pause_interrupted', False):
                self._quarantine_video(self.meta, 'obs-pause-interrupted')
            if anchor:
                self.set_segment(anchor, wall, baseline=self.paused_video)
        # A slow OBS start/resume may have spanned a pilot change.
        if self.authorization_provider is not None and self.authorization_provider() != authorization:
            self.finish('hub-auth-lost')
            return
        if not resumed and getattr(self, '_reconcile_state', None) is not None:
            self._maybe_reconcile_segment(wall)
        if adapter.update_metadata(self.meta, row):
            self.persist()
        row = dict(row, t=self.t, wall=wall, breakBefore=resumed,
                   videoTime=(self.segment['videoStart'] + self.t-self.segment['tStart'])
                   if self.segment and self.t >= self.segment['tStart'] else None)
        if self.segment:
            self.segment['tEnd'] = max(self.segment['tStart'], self.t)
        if self.file is None:
            self.data.mkdir(exist_ok=True, parents=True)
            self.file = (self.data/(self.meta['id']+'.jsonl')).open('a', encoding='utf-8')
        compact = getattr(adapter, 'compact_row', None)
        stored_row = compact(row) if compact else row
        self.file.write(json.dumps(stored_row)+'\n')
        self.file.flush()
        self.last = wall
        self.last_row = row
