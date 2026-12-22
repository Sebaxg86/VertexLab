"""VertexConnect Center: background agent that pushes finished sessions to a simulation-center Hub."""
from datetime import datetime, timezone
import gzip
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import portable
from session_preview import second_lap_preview
import telemetry


def _atomic_write_json(path: Path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
    os.replace(tmp, path)


def _create_no_window_kwargs():
    if os.name == 'nt' and hasattr(subprocess, 'CREATE_NO_WINDOW'):
        return {'creationflags': subprocess.CREATE_NO_WINDOW}
    return {}


def _mp4_moov_before_mdat(path):
    """Return True if moov precedes mdat, False if mdat precedes moov, or None if not parseable as MP4."""
    try:
        size = Path(path).stat().st_size
        if size < 8:
            return None
        moov_off = None
        mdat_off = None
        saw_ftyp = False
        with Path(path).open('rb') as fh:
            pos = 0
            while pos + 8 <= size:
                fh.seek(pos)
                hdr = fh.read(8)
                if len(hdr) < 8:
                    break
                box_size = int.from_bytes(hdr[:4], 'big')
                box_type = hdr[4:8]
                if box_type == b'ftyp':
                    saw_ftyp = True
                elif box_type == b'moov' and moov_off is None:
                    moov_off = pos
                elif box_type == b'mdat' and mdat_off is None:
                    mdat_off = pos
                if box_size == 1:
                    if pos + 16 > size:
                        break
                    ext = fh.read(8)
                    if len(ext) < 8:
                        break
                    box_size = int.from_bytes(ext, 'big')
                elif box_size == 0:
                    break
                if box_size < 8:
                    break
                pos += box_size
        if not saw_ftyp and moov_off is None and mdat_off is None:
            return None
        if moov_off is None or mdat_off is None:
            return None
        return moov_off < mdat_off
    except OSError:
        return None


def remux_mp4_faststart(src_path, ffmpeg_bin=None, timeout=180):
    """Move MP4 moov atom to the front (-movflags +faststart) via ffmpeg copy; falls back to src_path."""
    src = Path(src_path)
    if not src.is_file() or src.suffix.lower() != '.mp4':
        return src
    exe = ffmpeg_bin if ffmpeg_bin is not None else shutil.which('ffmpeg')
    if not exe:
        logging.warning('ffmpeg not found; skipping faststart remux for %s', src)
        return src

    tmp_out = src.with_name(f'{src.stem}.faststart.tmp{src.suffix}')
    try:
        proc = subprocess.run(
            [
                str(exe),
                '-y',
                '-v',
                'error',
                '-i',
                str(src),
                '-c',
                'copy',
                '-movflags',
                '+faststart',
                str(tmp_out),
            ],
            capture_output=True,
            timeout=timeout,
            **_create_no_window_kwargs(),
        )
        if proc.returncode == 0 and tmp_out.is_file() and tmp_out.stat().st_size > 0:
            os.replace(tmp_out, src)
            moov_ok = _mp4_moov_before_mdat(src)
            if moov_ok is False:
                logging.warning('MP4 moov atom is still after mdat after faststart remux: %s', src)
            return src
        stderr_txt = (getattr(proc, 'stderr', b'') or b'').decode('utf-8', errors='replace')[:240]
        logging.warning('ffmpeg faststart remux failed (rc=%s) for %s: %s', proc.returncode, src, stderr_txt)
    except subprocess.TimeoutExpired:
        logging.warning('ffmpeg faststart remux timed out after %ss for %s', timeout, src)
    except (OSError, subprocess.SubprocessError) as err:
        logging.warning('ffmpeg faststart remux error for %s: %r', src, err)
    finally:
        if tmp_out.exists():
            try:
                tmp_out.unlink()
            except OSError:
                pass
    return src


def _iso_utc(epoch_seconds):
    if isinstance(epoch_seconds, (int, float)) and not isinstance(epoch_seconds, bool) and math.isfinite(epoch_seconds):
        return datetime.fromtimestamp(float(epoch_seconds), tz=timezone.utc).isoformat()
    return datetime.now(timezone.utc).isoformat()


def _round_ms(seconds):
    return int(math.floor(float(seconds) * 1000.0 + 0.5))


def _observed_lap_duration(lrows):
    total = 0.0
    prev_t = None
    for r in lrows or ():
        t = r.get('t')
        if not (isinstance(t, (int, float)) and not isinstance(t, bool) and math.isfinite(t)):
            prev_t = None
            continue
        if prev_t is not None and not r.get('gap') and not r.get('breakBefore'):
            dt = float(t) - prev_t
            if dt > 0.0:
                total += dt
        prev_t = float(t)
    return total


def _extract_laps(rows):
    if not rows:
        return []
    analyzed = telemetry.analyze(rows)
    laps = []
    for item in analyzed:
        official_sec = item.get('officialTime')
        if isinstance(official_sec, (int, float)) and not isinstance(official_sec, bool) and math.isfinite(official_sec) and official_sec > 0:
            ms = _round_ms(official_sec)
        else:
            dur_sec = _observed_lap_duration(item.get('rows') or [])
            ms = _round_ms(dur_sec) if dur_sec > 0 else 0
        if ms <= 0:
            continue
        num = item.get('number')
        if not isinstance(num, int) or isinstance(num, bool) or num < 0:
            continue
        laps.append({
            'number': num,
            'milliseconds': min(ms, 3_600_000),
            'outlap': bool(item.get('outlap')),
            'partial': bool(item.get('partial')),
            'invalid': bool(item.get('invalid')),
            'record_eligible': bool(item.get('recordEligible')),
            'invalid_reason': item.get('invalidReason') if isinstance(item.get('invalidReason'), str) else None,
            'timing_source': item.get('timingSource') if item.get('timingSource') in ('official', 'estimated', 'legacy') else 'estimated',
        })
    return laps


def _clean_vertex_meta(meta):
    keep = (
        'id', 'name', 'sim', 'version', 'offset', 'syncState',
        'carName', 'carId', 'carClass', 'carClassName',
        'trackName', 'trackShortName', 'trackConfig', 'trackId', 'trackLengthM',
        'sessionType', 'telemetrySource', 'iracingSessionId', 'iracingSubSessionId',
        'iracingSessionNum', 'incidents', 'officialRace', 'duration', 'created', 'ended',
        'shiftLights', 'sectors', 'originLatLon', 'events',
        'videoQuarantined', 'videoQuarantineReason', 'ibtDiag',
    )
    cleaned = {k: meta[k] for k in keep if k in meta and meta[k] is not None}
    if meta.get('capturePausedAt') and meta.get('ended'):
        # Only the terminal pause is retained. A resume clears it in Recorder.
        cleaned['ended'] = min(meta['ended'], meta['capturePausedAt'])
    segments = meta.get('syncSegments')
    has_sync_meta = False
    if isinstance(segments, list) and segments:
        compact_segs = []
        for seg in segments:
            if not isinstance(seg, dict):
                continue
            compact = {k: seg[k] for k in ('tStart', 'tEnd', 'videoStart', 'uncertainty') if k in seg and seg[k] is not None}
            if seg.get('syncUncertain') is True:
                compact['syncUncertain'] = True
                has_sync_meta = True
            if isinstance(seg.get('syncDiag'), dict) and seg['syncDiag']:
                compact['syncDiag'] = dict(seg['syncDiag'])
                has_sync_meta = True
            if 'tStart' in compact and 'tEnd' in compact and 'videoStart' in compact:
                compact_segs.append(compact)
        if compact_segs:
            cleaned['syncSegments'] = compact_segs
            from sync_calibration import diagnose_sync_segments
            diag = diagnose_sync_segments(cleaned)
            if not diag['healthy'] or has_sync_meta:
                cleaned['syncHealth'] = dict(
                    healthy=diag['healthy'],
                    issueCount=len(diag['issues']),
                    issues=diag['issues'],
                )
    return cleaned


class _PermanentHttpError(Exception):
    pass


class _AuthHttpError(Exception):
    pass


class _TransientSyncError(Exception):
    pass


class CenterHubSync:
    """Persistent queue + background uploader connecting VertexConnect Center to a center Hub."""

    multipart_threshold_bytes = 32 * 1024 * 1024
    multipart_part_bytes = 24 * 1024 * 1024
    min_multipart_part_bytes = 5 * 1024 * 1024
    part_max_retries = 3
    AUTH_WATCHDOG_SECONDS = 15.0
    MAX_CONSECUTIVE_HB_FAILURES = 3

    def __init__(
        self,
        config,
        data_dir,
        status_provider,
        agent_version='0.3.25',
        heartbeat_interval=5.0,
        http_opener=None,
        on_heartbeat=None,
    ):
        self.config = config
        self.data_dir = Path(data_dir)
        self.queue_path = self.data_dir / 'center_hub_queue.json'
        self.status_provider = status_provider
        self.agent_version = agent_version
        self.heartbeat_interval = max(2.0, float(heartbeat_interval))
        self.http_opener = http_opener or urllib.request.urlopen
        self._on_heartbeat = on_heartbeat

        self._lock = threading.RLock()
        self._wakeup = threading.Event()
        self._hb_wakeup = threading.Event()
        self._stop = threading.Event()
        self._hb_thread = None
        self._worker_thread = None

        self._last_heartbeat_at = None
        self._last_sync_at = None
        self._heartbeat_error = None
        self._sync_error = None
        self._active_pilot_name = None
        self._active_reservation_id = None
        self._is_member_session = False
        self._member_session_known = False
        self._last_auth_monotonic = 0.0
        self._consecutive_hb_failures = 0
        self._last_on_demand_hb = 0.0
        self._heartbeat_sequence = 0
        self._authorization_generation = 0
        self._authorized_config = None
        self._queue = self._load_queue()

    def _load_queue(self):
        if not self.queue_path.is_file():
            return []
        try:
            raw = json.loads(self.queue_path.read_text(encoding='utf-8'))
            if isinstance(raw, list):
                return [item for item in raw if isinstance(item, dict) and item.get('external_session_id')]
        except Exception:
            pass
        return []

    def _save_queue_locked(self):
        try:
            _atomic_write_json(self.queue_path, self._queue)
        except OSError:
            pass

    def is_configured(self):
        enabled = bool(self.config.values.get('hubEnabled'))
        hub_url = str(self.config.values.get('hubUrl') or '').strip().rstrip('/')
        token = str(self.config.hub_token() or '').strip()
        return bool(enabled and hub_url and len(token) >= 20)

    def _credentials(self):
        hub_url = str(self.config.values.get('hubUrl') or '').strip().rstrip('/')
        token = str(self.config.hub_token() or '').strip()
        return hub_url, token

    def start(self):
        with self._lock:
            self._stop.clear()
            if self._hb_thread is None or not self._hb_thread.is_alive():
                self._hb_thread = threading.Thread(target=self._heartbeat_loop, daemon=True)
                self._hb_thread.start()
            if self._worker_thread is None or not self._worker_thread.is_alive():
                self._worker_thread = threading.Thread(target=self._worker_loop, daemon=True)
                self._worker_thread.start()

    def stop(self):
        self._stop.set()
        self._wakeup.set()
        self._hb_wakeup.set()
        if self._hb_thread and self._hb_thread.is_alive():
            self._hb_thread.join(timeout=1.5)
        if self._worker_thread and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=1.5)

    def _config_identity(self):
        # Compare the saved token envelope without invoking Windows DPAPI per sample.
        return tuple(self.config.values.get(k) for k in ('hubEnabled', 'hubUrl', 'hubTokenSecret'))

    def _revoke_locked(self):
        self._authorization_generation += 1
        self._authorized_config = None
        self._is_member_session = False
        self._active_reservation_id = None
        self._active_pilot_name = None
        self._last_auth_monotonic = 0.0

    def reset_authorization(self):
        with self._lock:
            self._heartbeat_sequence += 1
            self._revoke_locked()
            self._consecutive_hb_failures = 0

    def _active_queue_count_locked(self):
        return sum(1 for row in self._queue if row.get('status') in (None, 'pending', 'retrying'))

    def capture_authorization(self):
        """Immutable identity for one uninterrupted member authorization (including reconnects)."""
        with self._lock:
            if (self._is_member_session is not True or not self._active_reservation_id
                    or self._consecutive_hb_failures >= self.MAX_CONSECUTIVE_HB_FAILURES
                    or self._last_auth_monotonic <= 0.0
                    or time.monotonic() - self._last_auth_monotonic > self.AUTH_WATCHDOG_SECONDS
                    or self._authorized_config != self._config_identity()):
                return None
            return self._active_reservation_id, self._authorization_generation

    def allows_auto_recording(self):
        return self.capture_authorization() is not None

    @property
    def active_reservation_id(self):
        with self._lock:
            return self._active_reservation_id

    def trigger_refresh_if_needed(self, min_interval=3.0):
        with self._lock:
            now = time.monotonic()
            if self._last_on_demand_hb and (now - self._last_on_demand_hb) < float(min_interval):
                return False
            if self.capture_authorization() or not self.is_configured():
                return False
            self._last_on_demand_hb = now
        self._hb_wakeup.set()
        return True

    @property
    def _last_error(self):
        return self._sync_error or self._heartbeat_error

    def state(self):
        with self._lock:
            hub_url = str(self.config.values.get('hubUrl') or '').strip().rstrip('/')
            quarantined_count = sum(1 for row in self._queue if row.get('status') == 'quarantined')
            auth_blocked_count = sum(1 for row in self._queue if row.get('status') == 'auth_blocked')
            return {
                'enabled': bool(self.config.values.get('hubEnabled')),
                'configured': self.is_configured(),
                'tokenSaved': bool(self.config.values.get('hubTokenSecret')),
                'hubUrl': hub_url,
                'deleteLocalVideoAfterUpload': bool(self.config.values.get('hubDeleteLocalVideoAfterUpload')),
                'queueDepth': self._active_queue_count_locked(),
                'quarantinedCount': quarantined_count,
                'authBlockedCount': auth_blocked_count,
                'lastHeartbeatAt': self._last_heartbeat_at,
                'lastSyncAt': self._last_sync_at,
                'lastError': self._last_error,
                'activePilotName': self._active_pilot_name,
                'activeReservationId': self._active_reservation_id,
                'isMemberSession': self.allows_auto_recording(),
            }

    def enqueue_session(self, meta):
        if not self.is_configured() or not isinstance(meta, dict):
            return False
        sid = str(meta.get('id') or '').strip()
        if len(sid) < 4:
            return False
        with self._lock:
            if any(item.get('external_session_id') == sid for item in self._queue):
                return False
            self._queue.append({
                'external_session_id': sid,
                'reservation_id': meta.get('reservationId') or None,
                'status': 'pending',
                'attempts': 0,
                'next_retry_at': 0.0,
                'queued_at': time.time(),
            })
            self._save_queue_locked()
        self._wakeup.set()
        return True

    def attach_video_and_enqueue(self, external_session_id, video_path):
        sid = str(external_session_id or '').strip()
        if not re.fullmatch(r'[0-9a-f]{32}', sid):
            raise ValueError('ID de sesión inválido')
        meta_path = self.data_dir / f'{sid}.json'
        jsonl_path = self.data_dir / f'{sid}.jsonl'
        if not meta_path.is_file() or not jsonl_path.is_file():
            raise ValueError(f'No se encontraron los archivos locales de la sesión {sid}')
        raw_video = str(video_path or '').strip()
        if not raw_video:
            raise ValueError('Indica la ruta del archivo MP4')
        resolved = Path(raw_video).expanduser().resolve()
        if not resolved.is_file() or resolved.suffix.lower() != '.mp4':
            raise ValueError(f'No se encontró el archivo MP4: {resolved}')
        meta = json.loads(meta_path.read_text(encoding='utf-8'))
        if not isinstance(meta, dict) or not meta.get('reservationId'):
            raise ValueError('La sesión no tiene reservationId asociado')
        meta['videoPath'] = str(resolved)
        meta.pop('videoQuarantined', None)
        meta.pop('videoQuarantineReason', None)
        if meta.get('syncState') == 'error' and meta.get('syncSegments'):
            meta['syncState'] = 'estimated'
        _atomic_write_json(meta_path, meta)
        with self._lock:
            self._queue = [row for row in self._queue if row.get('external_session_id') != sid]
            self._save_queue_locked()
        queued = self.enqueue_session(meta)
        return {
            'ok': True,
            'externalSessionId': sid,
            'videoPath': str(resolved),
            'queued': bool(queued),
        }

    def unblock_auth_queue(self):
        changed = False
        with self._lock:
            for row in self._queue:
                if row.get('status') == 'auth_blocked':
                    row['status'] = 'pending'
                    row['next_retry_at'] = 0.0
                    changed = True
            if changed:
                self._save_queue_locked()
        if changed:
            self._wakeup.set()
        return changed

    def _user_agent(self):
        return f'VertexConnect-Center/{self.agent_version}'

    def _request_json(self, method, url, token, payload=None, timeout=20.0):
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8') if payload is not None else None
        headers = {
            'Authorization': f'Bearer {token}',
            'Accept': 'application/json',
            'User-Agent': self._user_agent(),
        }
        if body is not None:
            headers['Content-Type'] = 'application/json'
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with self.http_opener(req, timeout=timeout) as resp:
                status = getattr(resp, 'status', 200)
                if status in (401, 403):
                    raise _AuthHttpError(f'HTTP {status}')
                raw = resp.read()
                data = json.loads(raw.decode('utf-8')) if raw else {}
                if 200 <= status < 300:
                    return data
                raise _TransientSyncError(f'HTTP {status}')
        except urllib.error.HTTPError as err:
            raw_err = b''
            try:
                raw_err = err.read()
            except Exception:
                pass
            detail = raw_err.decode('utf-8', errors='replace')[:180]
            if err.code in (401, 403):
                raise _AuthHttpError(f'HTTP {err.code}: {detail}') from err
            if err.code in (400, 404, 413):
                raise _PermanentHttpError(f'HTTP {err.code}: {detail}') from err
            raise _TransientSyncError(f'HTTP {err.code}: {detail}') from err
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            raise _TransientSyncError(str(err)) from err

    def _put_body(self, url, token, body, size: int, content_type: str, timeout=300.0, extra_headers=None):
        headers = {
            'Authorization': f'Bearer {token}',
            'Accept': 'application/json',
            'Content-Type': content_type,
            'Content-Length': str(size),
            'User-Agent': self._user_agent(),
        }
        if extra_headers:
            headers.update(extra_headers)
        req = urllib.request.Request(url, data=body, headers=headers, method='PUT')
        try:
            with self.http_opener(req, timeout=timeout) as resp:
                status = getattr(resp, 'status', 200)
                raw = resp.read()
                if 200 <= status < 300:
                    return json.loads(raw.decode('utf-8')) if raw else {'ok': True}
                raise _TransientSyncError(f'HTTP {status}')
        except urllib.error.HTTPError as err:
            raw_err = b''
            try:
                raw_err = err.read()
            except Exception:
                pass
            detail = raw_err.decode('utf-8', errors='replace')[:180]
            if err.code in (401, 403):
                raise _AuthHttpError(f'HTTP {err.code}: {detail}') from err
            if err.code in (400, 404, 413):
                raise _PermanentHttpError(f'HTTP {err.code}: {detail}') from err
            raise _TransientSyncError(f'HTTP {err.code}: {detail}') from err
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            raise _TransientSyncError(str(err)) from err

    def _upload_file_stream(self, url, token, file_path: Path, content_type: str, timeout=300.0, extra_headers=None):
        size = file_path.stat().st_size
        with file_path.open('rb') as stream:
            return self._put_body(url, token, stream, size, content_type, timeout=timeout, extra_headers=extra_headers)

    def _upload_bytes_chunk(self, url, token, chunk: bytes, content_type='application/octet-stream', timeout=180.0):
        return self._put_body(url, token, chunk, len(chunk), content_type, timeout=timeout)

    def _upload_file_multipart(self, base_media_url, token, file_path: Path, content_type: str, timeout=180.0, extra_start_payload=None):
        start_payload = dict(extra_start_payload) if isinstance(extra_start_payload, dict) else {}
        start_res = self._request_json('POST', f'{base_media_url}/multipart/start', token, payload=start_payload, timeout=30.0)
        upload_id = str((start_res or {}).get('uploadId') or '').strip()
        if not upload_id:
            raise _TransientSyncError('El Hub no devolvió uploadId para la carga por partes')

        raw_part_size = (start_res or {}).get('partSize')
        part_size = int(raw_part_size) if isinstance(raw_part_size, (int, float)) and raw_part_size > 0 else self.multipart_part_bytes
        part_size = max(self.min_multipart_part_bytes, min(part_size, 48 * 1024 * 1024))
        encoded_upload_id = urllib.parse.quote(upload_id, safe='')

        uploaded_parts = []
        try:
            with file_path.open('rb') as stream:
                part_number = 1
                while True:
                    chunk = stream.read(part_size)
                    if not chunk:
                        break
                    part_url = f'{base_media_url}/multipart/part/{part_number}?uploadId={encoded_upload_id}'
                    part_res = None
                    for attempt in range(1, max(1, int(self.part_max_retries)) + 1):
                        try:
                            part_res = self._upload_bytes_chunk(
                                part_url,
                                token,
                                chunk,
                                content_type='application/octet-stream',
                                timeout=timeout,
                            )
                            break
                        except _TransientSyncError:
                            if attempt >= max(1, int(self.part_max_retries)):
                                raise
                            time.sleep(min(2.0, float(attempt)))
                    etag = str((part_res or {}).get('etag') or '').strip()
                    if not etag:
                        raise _TransientSyncError(f'El Hub no devolvió etag para la parte {part_number}')
                    uploaded_parts.append({'partNumber': part_number, 'etag': etag})
                    part_number += 1

            if not uploaded_parts:
                return self._upload_file_stream(base_media_url, token, file_path, content_type, timeout=timeout)

            return self._request_json(
                'POST',
                f'{base_media_url}/multipart/complete',
                token,
                payload={'uploadId': upload_id, 'parts': uploaded_parts},
                timeout=60.0,
            )
        except Exception:
            try:
                self._request_json(
                    'POST',
                    f'{base_media_url}/multipart/abort',
                    token,
                    payload={'uploadId': upload_id},
                    timeout=15.0,
                )
            except Exception:
                pass
            raise

    def _upload_media(self, base_media_url, token, file_path: Path, content_type: str, timeout=300.0, extra_headers=None, extra_start_payload=None):
        size = file_path.stat().st_size
        if size > self.multipart_threshold_bytes:
            return self._upload_file_multipart(
                base_media_url,
                token,
                file_path,
                content_type,
                timeout=min(timeout, 180.0),
                extra_start_payload=extra_start_payload,
            )
        return self._upload_file_stream(base_media_url, token, file_path, content_type, timeout=timeout, extra_headers=extra_headers)

    def send_heartbeat(self):
        with self._lock:
            if not self.is_configured():
                return None
            self._heartbeat_sequence += 1
            sequence = self._heartbeat_sequence
            config_id = self._config_identity()
            hub_url, token = self._credentials()
        runtime_status = {}
        try:
            runtime_status = self.status_provider() or {}
        except Exception:
            runtime_status = {}
        connect_info = runtime_status.get('connect') if isinstance(runtime_status.get('connect'), dict) else {}
        with self._lock:
            queue_depth = self._active_queue_count_locked()
            last_error = self._sync_error or self._heartbeat_error

        payload = {
            'agent_version': self.agent_version,
            'host_name': socket.gethostname()[:120] or 'sim-pc',
            'sim_connected': bool(connect_info.get('simConnected')),
            'recording': bool(runtime_status.get('recording')),
            'queue_depth': queue_depth,
            'last_error': last_error[:240] if last_error else None,
        }
        started = time.monotonic()
        error = None
        try:
            res = self._request_json('POST', f'{hub_url}/api/rigs/heartbeat', token, payload=payload, timeout=10.0)
            if not isinstance(res, dict) or res.get('ok') is False:
                raise _AuthHttpError('Respuesta inválida del heartbeat del Hub')
        except Exception as err:
            error = err
            res = None

        notification = None
        with self._lock:
            # A reconfiguration or a newer request supersedes both successes and failures.
            if sequence != self._heartbeat_sequence or config_id != self._config_identity():
                return None
            if time.monotonic() - started > self.AUTH_WATCHDOG_SECONDS:
                error = _AuthHttpError('Respuesta de autorización caducada')
                res = None
            if error is not None:
                self._heartbeat_error = str(error)[:240]
                self._consecutive_hb_failures += 1
                if isinstance(error, _AuthHttpError) or not self.capture_authorization():
                    if self._is_member_session or self._active_reservation_id:
                        notification = {'is_member_session': False, 'active_reservation_id': None, 'reason': 'hub-auth-lost'}
                    self._revoke_locked()
            else:
                res_id = res.get('active_reservation_id')
                is_member = bool(res.get('is_member_session') is True and isinstance(res_id, str) and res_id.strip())
                if not is_member or self.capture_authorization() != (res_id, self._authorization_generation):
                    self._authorization_generation += 1
                self._authorized_config = config_id if is_member else None
                self._last_heartbeat_at = datetime.now(timezone.utc).isoformat()
                self._active_pilot_name = res.get('active_pilot_name')
                self._active_reservation_id = res_id
                self._is_member_session = is_member
                self._member_session_known = True
                self._last_auth_monotonic = started if is_member else 0.0
                self._consecutive_hb_failures = 0
                self._heartbeat_error = None
                notification = res

        # Runtime takes its own lock. Never hold the Hub lock across this call.
        if notification is not None and callable(self._on_heartbeat):
            try:
                self._on_heartbeat(notification)
            except Exception as cb_err:
                logging.warning('Hub heartbeat callback failed: %r', cb_err)
        return res

    def sync_one(self, item):
        if not self.is_configured():
            raise _TransientSyncError('La conexión con el centro no está configurada')
        hub_url, token = self._credentials()
        sid = item['external_session_id']
        meta_path = self.data_dir / f'{sid}.json'
        jsonl_path = self.data_dir / f'{sid}.jsonl'
        if not meta_path.is_file() or not jsonl_path.is_file():
            raise _PermanentHttpError(f'Faltan archivos locales de la sesión {sid}')

        meta = json.loads(meta_path.read_text(encoding='utf-8'))
        if not meta.get('reservationId'):
            raise _PermanentHttpError('reservation_required')
        if item.get('reservation_id') and item['reservation_id'] != meta['reservationId']:
            raise _PermanentHttpError('reservation_mismatch')
        rows = [
            json.loads(line)
            for line in jsonl_path.read_text(encoding='utf-8').splitlines()
            if line.strip()
        ]
        if meta.get('sim') == 'iracing' and not rows:
            raise _PermanentHttpError(f'La sesión {sid} no tiene muestras de telemetría')
        if (
            meta.get('sim') == 'iracing'
            and meta.get('telemetrySource') != 'ibt'
            and not meta.get('ibtScanComplete')
        ):
            ibt_paths = []
            rec_meta = rec_rows = None
            ibt_err = None
            reconcile_enabled = bool(self.config.values.get('reconcileIbt', True))
            try:
                from sims.iracing_ibt import find_center_ibts, reconcile_session_with_ibts
                from sims.iracing_replay import candidate_iracing_telemetry_dirs

                tel_dir = self.config.values.get('iracingTelemetryDir') or None
                search_dirs = [Path(tel_dir)] if tel_dir else candidate_iracing_telemetry_dirs()
                live_sts = [r['raceTime'] for r in rows if isinstance(r.get('raceTime'), (int, float))]
                live_range = (min(live_sts), max(live_sts)) if live_sts else None
                if reconcile_enabled:
                    ibt_paths = find_center_ibts(search_dirs, meta, live_range, self.capture_authorization)
                if ibt_paths:
                    rec_meta, rec_rows = reconcile_session_with_ibts(meta, rows, ibt_paths)
                    ended_ts = meta.get('ended')
                    if (
                        (not rec_meta or rec_meta.get('telemetrySource') != 'ibt')
                        and isinstance(ended_ts, (int, float))
                        and not isinstance(ended_ts, bool)
                        and time.time() < float(ended_ts) + 10.0
                    ):
                        wait_s = min(1.5, max(0.3, float(ended_ts) + 10.0 - time.time()))
                        time.sleep(wait_s)
                        ibt_paths = find_center_ibts(search_dirs, meta, live_range, self.capture_authorization)
                        if ibt_paths:
                            rec_meta, rec_rows = reconcile_session_with_ibts(meta, rows, ibt_paths)
            except Exception as err:
                ibt_err = err
                logging.warning('Pre-upload .ibt reconciliation skipped for %s: %r', sid, err)
            if rec_meta and rec_meta.get('telemetrySource') == 'ibt' and rec_rows:
                tmp_jsonl = jsonl_path.with_suffix('.jsonl.tmp')
                with tmp_jsonl.open('w', encoding='utf-8') as out:
                    for row in rec_rows:
                        out.write(json.dumps(row, ensure_ascii=False) + '\n')
                os.replace(tmp_jsonl, jsonl_path)
                meta, rows = rec_meta, rec_rows
                meta.pop('ibtDiag', None)
                logging.info('Pre-upload .ibt reconciliation upgraded session %s (%d rows)', sid, len(rows))
            else:
                if ibt_err is not None:
                    ibt_diag = f'error:{type(ibt_err).__name__}'
                elif not reconcile_enabled:
                    ibt_diag = 'disabled'
                elif not meta.get('ibtCandidates'):
                    ibt_diag = 'no-candidates'
                elif not ibt_paths:
                    ibt_diag = 'no-match'
                else:
                    ibt_diag = 'coverage-rejected'
                meta['ibtDiag'] = ibt_diag
                logging.warning(
                    'Pre-upload .ibt fallback to SHM for %s (%s, candidates=%d, matched=%d)',
                    sid,
                    ibt_diag,
                    len(meta.get('ibtCandidates') or []),
                    len(ibt_paths),
                )
            # Freeze SHM too. A failed video upload must never switch telemetry on retry.
            meta['ibtCandidates'] = [str(p) for p in ibt_paths]
            meta.pop('ibtDiscoverUntil', None)
            meta.pop('ibtCandidateIds', None)
            meta['ibtScanComplete'] = True
            _atomic_write_json(meta_path, meta)
        laps = _extract_laps(rows)

        preview_path = None
        try:
            preview = second_lap_preview(jsonl_path, manual=False)
            if isinstance(preview, dict) and isinstance(preview.get('path'), str):
                preview_path = preview['path'][:16000]
        except Exception:
            preview_path = None

        created = meta.get('created')
        ended = meta.get('ended')
        dur = meta.get('duration')
        if not isinstance(dur, (int, float)) or isinstance(dur, bool) or dur < 0:
            dur = (float(ended) - float(created)) if (isinstance(ended, (int, float)) and isinstance(created, (int, float))) else 0.0
        duration_seconds = max(0, int(round(dur)))

        official_race = meta.get('officialRace') if isinstance(meta.get('officialRace'), dict) else None
        payload = {
            'external_session_id': sid[:120],
            'reservation_id': item.get('reservation_id') or meta.get('reservationId') or None,
            'driven_at': _iso_utc(created),
            'sim': str(meta.get('sim') or 'iracing')[:40],
            'circuit': str(meta.get('trackName') or meta.get('track') or 'Circuito')[:100],
            'layout': str(meta.get('trackConfig') or meta.get('layout') or 'Estándar')[:100],
            'car': str(meta.get('carName') or meta.get('car') or 'Auto')[:100],
            'session_type': str(meta.get('sessionType'))[:80] if meta.get('sessionType') else None,
            'duration_seconds': duration_seconds,
            'track_preview_path': preview_path,
            'vertex_meta': _clean_vertex_meta(meta),
            'laps': laps,
            'official_race': official_race,
        }

        ingest_res = self._request_json('POST', f'{hub_url}/api/rigs/ingest', token, payload=payload, timeout=30.0)
        if not isinstance(ingest_res, dict) or not ingest_res.get('accepted'):
            return {'status': 'skipped', 'reason': (ingest_res or {}).get('reason', 'no_active_member_session')}

        if ingest_res.get('reservation_id') and ingest_res['reservation_id'] != meta['reservationId']:
            raise _PermanentHttpError('reservation_mismatch')
        session_id = ingest_res.get('session_id')
        if not session_id:
            raise _TransientSyncError('El Hub del centro no devolvió session_id')

        with tempfile.TemporaryDirectory() as tmp_dir:
            # 1. Telemetry JSONL (always gzip-compressed, including multipart >32 MiB)
            gz_path = Path(tmp_dir) / f'{sid}.jsonl.gz'
            with jsonl_path.open('rb') as src, gz_path.open('wb') as gz_fh:
                with gzip.GzipFile(filename='', mode='wb', compresslevel=5, fileobj=gz_fh, mtime=0) as gz_out:
                    shutil.copyfileobj(src, gz_out, length=262144)
            self._upload_media(
                f'{hub_url}/api/rigs/ingest/{session_id}/media/telemetry',
                token,
                gz_path,
                'application/x-ndjson',
                timeout=120.0,
                extra_headers={'Content-Encoding': 'gzip'},
                extra_start_payload={'contentEncoding': 'gzip'},
            )

            # 2. Compact portable .vrtx archive (telemetry-only so MP4 isn't duplicated)
            vrtx_path = Path(tmp_dir) / f'{sid}.vrtx'
            export_meta = dict(meta)
            export_meta.pop('videoPath', None)
            portable.export_session(export_meta, jsonl_path, vrtx_path)
            self._upload_media(
                f'{hub_url}/api/rigs/ingest/{session_id}/media/archive',
                token,
                vrtx_path,
                'application/vnd.vertexlab.session+zip',
                timeout=120.0,
            )

        # 3. MP4 video (remux moov atom to front first, then upload directly or in multipart chunks)
        video_candidate = meta.get('videoPath')
        video_path = Path(video_candidate) if video_candidate else (self.data_dir / f'{sid}.mp4')
        # A delayed OBS stop can include the next driver. This also forbids
        # remuxing/uploading a same-name backup when videoPath was cleared.
        if not meta.get('videoQuarantined') and video_path.is_file() and video_path.suffix.lower() == '.mp4':
            faststart_path = remux_mp4_faststart(video_path)
            self._upload_media(
                f'{hub_url}/api/rigs/ingest/{session_id}/media/video',
                token,
                faststart_path,
                'video/mp4',
                timeout=600.0,
            )
            if bool(self.config.values.get('hubDeleteLocalVideoAfterUpload')):
                try:
                    faststart_path.unlink(missing_ok=True)
                    if meta_path.is_file() and 'videoPath' in meta:
                        meta.pop('videoPath', None)
                        _atomic_write_json(meta_path, meta)
                except OSError:
                    pass

        with self._lock:
            self._last_sync_at = datetime.now(timezone.utc).isoformat()
            self._sync_error = None
        return {'status': 'synced', 'session_id': session_id}

    def process_pending_once(self):
        with self._lock:
            if not self._queue or not self.is_configured():
                return False
            now = time.time()
            idx = next(
                (
                    i for i, item in enumerate(self._queue)
                    if item.get('status') in (None, 'pending', 'retrying')
                    and float(item.get('next_retry_at') or 0) <= now
                ),
                None,
            )
            if idx is None:
                return False
            item = dict(self._queue[idx])

        sid = item['external_session_id']
        try:
            res = self.sync_one(item)
            if isinstance(res, dict) and res.get('status') == 'synced':
                with self._lock:
                    self._queue = [row for row in self._queue if row.get('external_session_id') != sid]
                    self._save_queue_locked()
                return True
            reason = (res or {}).get('reason', 'rejected') if isinstance(res, dict) else 'rejected'
            with self._lock:
                for row in self._queue:
                    if row.get('external_session_id') == sid:
                        row['status'] = 'quarantined'
                        row['quarantine_reason'] = reason
                        row['quarantined_at'] = time.time()
                self._save_queue_locked()
            return True
        except _AuthHttpError as err:
            with self._lock:
                self._sync_error = str(err)[:240]
                for row in self._queue:
                    if row.get('external_session_id') == sid:
                        row['status'] = 'auth_blocked'
                        row['last_error'] = str(err)[:240]
                self._save_queue_locked()
            return False
        except _PermanentHttpError as err:
            with self._lock:
                self._sync_error = str(err)[:240]
                for row in self._queue:
                    if row.get('external_session_id') == sid:
                        row['status'] = 'quarantined'
                        row['quarantine_reason'] = str(err)[:240]
                        row['quarantined_at'] = time.time()
                self._save_queue_locked()
            return False
        except Exception as err:
            attempts = int(item.get('attempts') or 0) + 1
            delay = min(300.0, 5.0 * (2 ** min(attempts - 1, 6)))
            with self._lock:
                self._sync_error = str(err)[:240]
                for row in self._queue:
                    if row.get('external_session_id') == sid:
                        row['status'] = 'retrying'
                        row['attempts'] = attempts
                        row['next_retry_at'] = time.time() + delay
                self._save_queue_locked()
            return False

    def _heartbeat_loop(self):
        while not self._stop.is_set():
            self._hb_wakeup.clear()
            if self.is_configured():
                self.send_heartbeat()
            if self._stop.is_set():
                break
            self._hb_wakeup.wait(self.heartbeat_interval)

    def _worker_loop(self):
        while not self._stop.is_set():
            did_work = self.process_pending_once()
            if did_work and not self._stop.is_set():
                continue
            self._wakeup.wait(2.0)
            self._wakeup.clear()
