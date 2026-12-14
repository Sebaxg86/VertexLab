"""iRacing adapter: stint lifecycle, OBS-synced .ibt reconciliation, and .rpy association."""
import json
import logging
import os
from pathlib import Path

from sims.iracing_ibt import IbtFile, find_matching_ibts, reconcile_session_with_ibts
from sims.iracing_yaml import extract_official_race_result
from sims.iracing_replay import (
    IracingReplayWatcher,
    candidate_iracing_telemetry_dirs,
    default_iracing_replay_dir,
    default_iracing_telemetry_dir,
)
from sims.iracing_vars import compact_iracing_row
from sims.schema import SIM_IRACING


class IracingAdapter:
    """Session/stint rules for iRacing.

    - Never records menus/launcher/lobby before clicking Test/Practice/Qualify/Grid (`IsOnTrack`).
    - Starts recording as soon as the driver is in the car on track (`IsOnTrack and not IsReplayPlaying`).
    - Pauses (without closing) when exiting to garage/ESC or watching replay.
    - Splits into a new stint whenever car, track, config, SubSessionID, or SessionNum changes.
    - Closes on sim disconnect or explicit external stop (e.g., manual stop / Boxes close).
    """

    sim_id = SIM_IRACING
    end_confirm_seconds = None
    end_reason = 'iracing-disconnected'
    pause_after = 1.5
    pause_debounce_seconds = 0.35

    def __init__(
        self,
        telemetry_dir=None,
        replay_dir=None,
        reconcile_ibt=True,
        ibt_stability_seconds=0.25,
        ibt_wait_timeout=15.0,
        replay_stability_seconds=0.25,
        replay_wait_timeout=1.5,
        flush_disk_telemetry=None,
    ):
        self._custom_telemetry_dir = bool(telemetry_dir)
        self.telemetry_dir = Path(telemetry_dir) if telemetry_dir else default_iracing_telemetry_dir()
        self.replay_dir = Path(replay_dir) if replay_dir else default_iracing_replay_dir()
        self.reconcile_ibt = bool(reconcile_ibt)
        self.ibt_stability_seconds = ibt_stability_seconds
        self.ibt_wait_timeout = ibt_wait_timeout
        self.replay_stability_seconds = replay_stability_seconds
        self.replay_wait_timeout = replay_wait_timeout
        self.flush_disk_telemetry = flush_disk_telemetry
        self._replay_snapshots = {}

    def is_in_event(self, row, manual=False):
        if manual:
            return bool(row.get('active')) and not bool(row.get('isReplay'))
        return bool(row.get('active')) and not bool(row.get('isReplay'))

    def should_confirm_end(self, row):
        # Staying in garage/ESC/replay pauses OBS and waits; never closes by an arbitrary timer.
        return False

    def _session_changed(self, row, meta):
        for row_key, meta_key in (
            ('trackId', 'trackId'),
            ('trackConfig', 'trackConfig'),
            ('carId', 'carId'),
            ('iracingSubSessionId', 'iracingSubSessionId'),
            ('sessionNum', 'iracingSessionNum'),
        ):
            r_val = row.get(row_key)
            m_val = meta.get(meta_key)
            if r_val is not None and m_val is not None and r_val != m_val:
                return True
        return False

    def should_end_while_inactive(self, row, meta):
        """Close a paused stint immediately if iRacing transitions to another phase/car/track."""
        if self._session_changed(row, meta):
            return 'session-changed'
        return None

    def should_split(self, previous, row, meta):
        if self._session_changed(row, meta):
            return True
        prev_st = previous.get('raceTime')
        cur_st = row.get('raceTime')
        if prev_st is not None and cur_st is not None and cur_st + 2.0 < prev_st:
            return True
        return False

    def initial_metadata(self, row=None):
        row = row or {}
        meta = dict(
            sim=SIM_IRACING,
            carOrdinal=0,
            carId=row.get('carId'),
            carName=row.get('carName'),
            carClass=None,
            carPI=None,
            trackId=row.get('trackId'),
            trackName=row.get('trackName'),
            trackConfig=row.get('trackConfig'),
            trackLengthM=row.get('trackLengthM'),
            sessionType=row.get('sessionType'),
            telemetrySource='irsdk-shm',
            sectors=row.get('sectors') or [],
            shiftLights=row.get('shiftLights'),
            incidents=row.get('incidents'),
            originLatLon=row.get('originLatLon'),
            iracingSessionId=row.get('iracingSessionId'),
            iracingSubSessionId=row.get('iracingSubSessionId'),
            iracingSessionNum=row.get('sessionNum'),
        )
        return meta

    def update_metadata(self, meta, row):
        changed = False
        for row_key, meta_key in (
            ('carId', 'carId'),
            ('carName', 'carName'),
            ('trackId', 'trackId'),
            ('trackName', 'trackName'),
            ('trackConfig', 'trackConfig'),
            ('trackLengthM', 'trackLengthM'),
            ('sessionType', 'sessionType'),
            ('iracingSessionId', 'iracingSessionId'),
            ('iracingSubSessionId', 'iracingSubSessionId'),
            ('sessionNum', 'iracingSessionNum'),
            ('originLatLon', 'originLatLon'),
        ):
            val = row.get(row_key)
            if val is not None and meta.get(meta_key) is None:
                meta[meta_key] = val
                changed = True
        if row.get('sectors') and not meta.get('sectors'):
            meta['sectors'] = row['sectors']
            changed = True
        if row.get('shiftLights') and not meta.get('shiftLights'):
            meta['shiftLights'] = row['shiftLights']
            changed = True
        inc = row.get('incidents')
        if isinstance(inc, int) and (meta.get('incidents') is None or inc > meta['incidents']):
            meta['incidents'] = inc
            changed = True
        if changed and meta.get('automatic'):
            suggested = self.default_session_name(meta)
            if suggested and meta.get('name') in (None, '', 'iRacing'):
                meta['name'] = suggested
        return changed

    def default_session_name(self, meta):
        parts = [p for p in (meta.get('sessionType'), meta.get('trackName'), meta.get('carName')) if p]
        if parts:
            return ' · '.join(parts)
        return meta.get('carName') or meta.get('trackName') or 'iRacing'

    def compact_row(self, row):
        return compact_iracing_row(row)

    def on_session_begin(self, meta):
        sid = meta.get('id')
        if not sid:
            return
        watcher = IracingReplayWatcher(self.replay_dir)
        self._replay_snapshots[sid] = watcher.snapshot()

    def on_session_finished(self, data_dir, meta):
        """Post-finish hook: reconcile lossless .ibt files (if present) and attach new .rpy replays."""
        sid = meta.get('id')
        if not sid:
            return meta
        data_dir = Path(data_dir)
        meta_path = data_dir / f'{sid}.json'
        jsonl_path = data_dir / f'{sid}.jsonl'
        updated = dict(meta)
        changed = False

        # 1. Reconcile against 1..N lossless .ibt files if available (silently fall back to SHM if absent).
        if self.reconcile_ibt and self.telemetry_dir and jsonl_path.is_file():
            try:
                events = updated.get('events') or []
                last_reason = events[-1].get('reason') if events and isinstance(events[-1], dict) else None
                if last_reason != 'iracing-disconnected' and callable(self.flush_disk_telemetry):
                    try:
                        self.flush_disk_telemetry()
                    except Exception:
                        pass

                search_dirs = (
                    [self.telemetry_dir]
                    if self._custom_telemetry_dir
                    else candidate_iracing_telemetry_dirs(self.telemetry_dir)
                )
                live_rows = [
                    json.loads(line)
                    for line in jsonl_path.read_text(encoding='utf-8').splitlines()
                    if line.strip()
                ]
                live_sts = [r['raceTime'] for r in live_rows if isinstance(r.get('raceTime'), (int, float))]
                live_range = (min(live_sts), max(live_sts)) if live_sts else None
                ibt_paths = find_matching_ibts(
                    search_dirs,
                    updated,
                    started_after=updated.get('created'),
                    live_st_range=live_range,
                    stability_seconds=self.ibt_stability_seconds,
                    timeout=self.ibt_wait_timeout,
                )
                if ibt_paths:
                    logging.info('Reconciling iRacing session %s with %d .ibt file(s) from %s', sid, len(ibt_paths), [str(d) for d in search_dirs])
                    reconciled_meta, reconciled_rows = reconcile_session_with_ibts(updated, live_rows, ibt_paths)
                    if reconciled_meta.get('telemetrySource') == 'ibt' and reconciled_rows:
                        tmp_jsonl = jsonl_path.with_suffix('.jsonl.tmp')
                        with tmp_jsonl.open('w', encoding='utf-8') as out:
                            for row in reconciled_rows:
                                out.write(json.dumps(row, ensure_ascii=False) + '\n')
                        os.replace(tmp_jsonl, jsonl_path)
                        updated = reconciled_meta
                        changed = True
                        logging.info(
                            'Reconciled iRacing session %s -> telemetrySource=%s rows=%d originLatLon=%s',
                            sid,
                            updated.get('telemetrySource'),
                            len(reconciled_rows),
                            bool(updated.get('originLatLon')),
                        )
                    try:
                        ibt_yaml = IbtFile(ibt_paths[-1]).yaml_data
                        race_result = extract_official_race_result(
                            ibt_yaml,
                            session_num=updated.get('sessionNum'),
                        )
                        if race_result:
                            updated['officialRace'] = race_result
                            changed = True
                    except Exception:
                        pass
                else:
                    logging.warning('No matching .ibt file found for iRacing session %s in %s', sid, [str(d) for d in search_dirs])
            except Exception as exc:
                # Never fail or discard a recorded live session if .ibt is unavailable or unreadable.
                logging.warning('iRacing .ibt reconciliation failed for %s: %r', sid, exc)

        # 2. Associate newly saved .rpy replay files (e.g. Coaching sessions with Luis).
        baseline = self._replay_snapshots.pop(sid, None)
        if self.replay_dir:
            try:
                watcher = IracingReplayWatcher(self.replay_dir)
                local_replays, portable_replays = watcher.detect_new(
                    baseline=baseline,
                    started_after=updated.get('created'),
                    stability_seconds=self.replay_stability_seconds,
                    timeout=self.replay_wait_timeout,
                )
                if portable_replays:
                    updated['replays'] = portable_replays
                    updated['replayPaths'] = [item['path'] for item in local_replays]
                    changed = True
            except Exception:
                pass

        if changed and meta_path.is_file():
            tmp_meta = meta_path.with_suffix('.tmp')
            tmp_meta.write_text(json.dumps(updated, ensure_ascii=False), encoding='utf-8')
            os.replace(tmp_meta, meta_path)
        return updated
