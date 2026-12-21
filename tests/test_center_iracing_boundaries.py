import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from center_hub import CenterHubSync
from sims.iracing import IracingAdapter
from sims.iracing_ibt import find_center_ibts, reconcile_session_with_ibts
from sims.iracing_shm import (
    BytesIracingMemory, IracingShmReader, IracingShmSource,
    IRSDK_TELEM_CMD_START, IRSDK_TELEM_CMD_STOP, IRSDK_TELEM_CMD_RESTART,
)
from telemetry import analyze
from tests.iracing_fixtures import DEFAULT_YAML, IracingBinaryBuilder


class CenterIracingBoundaries(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.builder = IracingBinaryBuilder()
        self.meta = dict(
            id='a' * 32, sim='iracing', version=2, name='Practice',
            reservationId='A', authorizationGeneration=1, created=1700000000, ended=1700000012,
            trackId=163, carId=169, iracingSessionId=123456, iracingSubSessionId=654321,
            iracingSessionNum=0, telemetrySource='irsdk-shm', duration=10,
            events=[dict(type='end', reason='session-changed', t=10)], syncSegments=[],
        )
        self.samples = [
            dict(SessionTime=5 + i / 60, Lap=1, Speed=50, IsOnTrack=True,
                 PlayerTrackSurface=3, SessionNum=0) for i in range(601)
        ]
        self.rows = [
            dict(sim='iracing', t=i/60, timestamp=round(sample['SessionTime']*1000),
                 raceTime=round(sample['SessionTime'], 4), lap=1, speed=180, x=i, z=0)
            for i, sample in enumerate(self.samples)
        ]
        self.adapter = IracingAdapter(telemetry_dir=self.root, replay_dir=self.root, defer_ibt_reconcile=True)

    def _file(self, filename, samples, offset=0):
        path = self.root / filename
        path.write_bytes(self.builder.build_ibt(samples, start_date=self.meta['created'] + offset))
        stamp = self.meta['ended'] + 1
        os.utime(path, (stamp, stamp))
        return path

    def _find(self, meta, owner=lambda: ('A', 1)):
        return find_center_ibts([self.root], meta, (5, 15), owner)

    def test_missing_or_ambiguous_snapshot_never_takes_the_next_pilot(self):
        self.adapter.on_session_begin(self.meta)
        closed = self.adapter.on_session_finished(self.root, self.meta)
        self.assertEqual(closed['ibtCandidates'], [])
        self._file('other.ibt', self.samples, offset=13)
        self.assertEqual(self._find(closed), [])
        self._file('late.ibt', self.samples)
        self.assertEqual(self._find(self.meta), [])
        self.assertEqual(self._find(dict(closed, iracingSessionId=0, iracingSubSessionId=0)), [])
        self.assertEqual(self._find(closed, lambda: ('B', 2)), [])
        self.assertEqual(self._find(closed, lambda: ('A', 3)), [])
        self.assertEqual(self._find(closed, lambda: None), [])
        self.assertEqual(self._find(closed), [self.root / 'late.ibt'])

    def test_late_second_ibt_is_detected_after_an_initial_partial_snapshot(self):
        self.adapter.on_session_begin(self.meta)
        first = self._file('first.ibt', self.samples[:300])
        closed = self.adapter.on_session_finished(self.root, self.meta)
        self.assertEqual(closed['ibtCandidates'], [str(first)])
        second = self._file('second.ibt', self.samples[300:], offset=6)
        paths = self._find(closed)
        self.assertEqual(paths, [first, second])
        meta, rows = reconcile_session_with_ibts(closed, self.rows, paths)
        self.assertEqual(meta['telemetrySource'], 'ibt')
        self.assertEqual(len(rows), 601)

    def test_same_name_replacement_and_owner_switch_during_flush_are_rejected(self):
        self.adapter.on_session_begin(self.meta)
        first = self._file('first.ibt', self.samples)
        closed = self.adapter.on_session_finished(self.root, self.meta)
        self._file('other.ibt', self.samples).replace(first)
        self._file('late.ibt', self.samples)
        owners = iter([('A', 1), ('B', 2)])
        self.assertEqual(self._find(closed, lambda: next(owners, ('B', 2))), [])

    def test_disallow_empty_live_or_a_hole_despite_good_global_sample_count(self):
        for rows, samples in [
            ([], self.samples),
            (self.rows, self.samples[:240] + self.samples[315:]),
            (self.rows, self.samples[60:]),
        ]:
            with self.subTest(count=len(samples)):
                blob = self.builder.build_ibt(samples)
                self.assertEqual(reconcile_session_with_ibts(self.meta, rows, [blob]), (self.meta, rows))
        padded = [dict(self.samples[0], SessionTime=5-1/60)] + self.samples + [dict(self.samples[-1], SessionTime=15+1/60)]
        meta, rows = reconcile_session_with_ibts(self.meta, self.rows, [self.builder.build_ibt(padded)])
        self.assertEqual(meta['telemetrySource'], 'ibt')
        self.assertEqual((len(rows), rows[0]['raceTime'], rows[-1]['raceTime']), (601, 5, 15))

    def test_video_retry_never_reconciles_again_after_shm_fallback(self):
        cfg = SimpleNamespace(values=dict(hubEnabled=True, hubUrl='https://hub.example.test',
                                         iracingTelemetryDir=str(self.root)), hub_token=lambda: 'a'*40)
        sync = CenterHubSync(cfg, self.root, lambda: {})
        sid = self.meta['id']
        (self.root / f'{sid}.json').write_text(json.dumps(self.meta), encoding='utf-8')
        (self.root / f'{sid}.jsonl').write_text(''.join(json.dumps(r)+'\n' for r in self.rows), encoding='utf-8')
        (self.root / f'{sid}.mp4').write_bytes(b'mp4')
        with patch('sims.iracing_ibt.find_center_ibts', return_value=[]) as find, \
                patch.object(sync, '_request_json', return_value=dict(accepted=True, session_id='session')) as ingest, \
                patch('center_hub.remux_mp4_faststart', side_effect=lambda path: path), \
                patch.object(sync, '_upload_media', side_effect=[{}, {}, TimeoutError(), {}, {}, {}]):
            item = dict(external_session_id=sid, reservation_id='A')
            with self.assertRaises(TimeoutError):
                sync.sync_one(item)
            self.assertEqual(sync.sync_one(item)['status'], 'synced')
            find.assert_called_once()
            self.assertEqual(ingest.call_args_list[0].kwargs['payload'], ingest.call_args_list[1].kwargs['payload'])

    def test_disk_switch_requires_inactive_tick_and_guest_disarms_enabled_logger(self):
        owner = ('A', 1)
        commands = []
        src = IracingShmSource(on_row=lambda *_: None, disk_logging_gate=lambda: owner,
                               telem_broadcaster=lambda command: commands.append(command) or True)
        src.reader.connected = True
        driving = dict(active=True, isDiskLoggingEnabled=True, isDiskLoggingActive=True)
        idle = dict(driving, isDiskLoggingActive=False)
        src._update_disk_logging(idle)
        src._update_disk_logging(driving)
        self.assertTrue(src.flush_disk_telemetry())
        owner = ('B', 2)
        src._update_disk_logging(driving)
        src._update_disk_logging(driving)
        self.assertEqual(commands, [IRSDK_TELEM_CMD_START, IRSDK_TELEM_CMD_RESTART, IRSDK_TELEM_CMD_STOP])
        self.assertFalse(src.flush_disk_telemetry())
        self.assertEqual(commands[-1], IRSDK_TELEM_CMD_STOP)
        src._update_disk_logging(idle)
        self.assertEqual(commands[-1], IRSDK_TELEM_CMD_START)
        owner = None
        src._update_disk_logging(dict(idle, active=False))
        self.assertEqual(commands[-1], IRSDK_TELEM_CMD_STOP)

    def test_guest_row_keeps_original_authorization_during_disk_stop(self):
        owner = None
        arrivals = []
        def change_owner(command):
            nonlocal owner
            self.assertEqual(command, IRSDK_TELEM_CMD_STOP)
            owner = ('B', 2)
            return True
        def receive(row, wall, capture):
            arrivals.append((row['lap'], capture))
            src._stop.set()
        src = IracingShmSource(on_row=receive, disk_logging_gate=lambda: owner,
                               capture_context=lambda: (owner, 123.5), telem_broadcaster=change_owner)
        src.reader.connected = True
        guest = dict(active=True, isDiskLoggingEnabled=True, isDiskLoggingActive=True, lap=4)
        with patch.object(src.reader, 'poll', return_value=('row', guest)), \
                patch.object(src.reader.backend, 'wait_data'):
            src._run()
        self.assertEqual(owner, ('B', 2))
        self.assertEqual(arrivals, [(4, (None, 123.5))])

    def test_session_id_alone_resets_ticks_and_splits_stint(self):
        buf, _ = self.builder.build_shm(self.samples[0], tick=90000)
        backend = BytesIracingMemory(buf)
        reader = IracingShmReader(backend=backend)
        _, previous = reader.poll()
        backend.buffer, _ = self.builder.build_shm(
            self.samples[1], tick=1, session_info_update=2,
            yaml_text=DEFAULT_YAML.replace('SessionID: 123456', 'SessionID: 123457'))
        event, current = reader.poll()
        self.assertEqual(event, 'row')
        metadata = self.adapter.initial_metadata(previous)
        self.assertTrue(self.adapter.should_split(previous, current, metadata))
        self.assertEqual(self.adapter.should_end_while_inactive(current, metadata), 'session-changed')

    def test_first_lap_requires_continuous_crossing_in_python_and_browser(self):
        cases = []
        for aborted in (True, False):
            rows = [dict(r, lapTime=r['t'], lapDistPct=(0.92 if aborted else 0.999)*r['t']/10) for r in self.rows]
            rows.append(dict(rows[-1], lap=2, lapTime=0, lapDistPct=0, breakBefore=aborted, x=1000 if aborted else 601))
            self.assertEqual(analyze(rows)[0]['partial'], aborted)
            cases.append(rows)
        script = """const {analyze}=require('./public/browser-core.js');
            const rows=JSON.parse(require('fs').readFileSync(0,'utf8'));
            process.stdout.write(JSON.stringify(rows.map(r=>analyze(r)[0].partial)));"""
        result = subprocess.run(['node', '-e', script], cwd=Path(__file__).resolve().parents[1],
                                input=json.dumps(cases), text=True, capture_output=True, check=True)
        self.assertEqual(json.loads(result.stdout), [True, False])

    def test_ibt_startup_lag_and_tail_offset_reconcile_while_truncation_fails(self):
        for label, samples in (
            ('startup-lag-15', self.samples[15:]),
            ('tail-offset-10', self.samples[:-10]),
            ('both-small-edges', self.samples[15:-10]),
        ):
            with self.subTest(label=label):
                meta, rows = reconcile_session_with_ibts(
                    self.meta, self.rows, [self.builder.build_ibt(samples)],
                )
                self.assertEqual(meta['telemetrySource'], 'ibt')
                self.assertEqual(len(rows), len(samples))

        for label, samples in (
            ('truncation-60', self.samples[60:]),
            ('interior-hole', self.samples[:240] + self.samples[315:]),
        ):
            with self.subTest(label=label):
                meta, rows = reconcile_session_with_ibts(
                    self.meta, self.rows, [self.builder.build_ibt(samples)],
                )
                self.assertEqual((meta, rows), (self.meta, self.rows))

    def test_member_prearms_disk_logging_in_garage_while_guest_stops(self):
        owner = ('A', 1)
        commands = []
        src = IracingShmSource(
            on_row=lambda *_: None,
            disk_logging_gate=lambda: owner,
            telem_broadcaster=lambda command: commands.append(command) or True,
        )
        src.reader.connected = True
        garage_disabled = dict(active=False, isDiskLoggingEnabled=False, isDiskLoggingActive=False)
        src._update_disk_logging(garage_disabled)
        self.assertEqual(commands, [IRSDK_TELEM_CMD_START])

        owner = None
        garage_enabled = dict(active=False, isDiskLoggingEnabled=True, isDiskLoggingActive=False)
        src._update_disk_logging(garage_enabled)
        self.assertEqual(commands, [IRSDK_TELEM_CMD_START, IRSDK_TELEM_CMD_STOP])

    def test_observed_ibt_accepts_ntfs_flush_within_15s_but_late_rejects_after_4s(self):
        self.adapter.on_session_begin(self.meta)
        first = self._file('observed.ibt', self.samples)
        closed = self.adapter.on_session_finished(self.root, self.meta)
        os.utime(first, (self.meta['ended'] + 8, self.meta['ended'] + 8))
        late = self._file('late_after_grace.ibt', self.samples)
        os.utime(late, (self.meta['ended'] + 5, self.meta['ended'] + 5))
        self.assertEqual(self._find(closed), [first])


if __name__ == '__main__':
    unittest.main()
