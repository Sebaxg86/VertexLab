"""Regression tests for OBS pause/resume video sync, clamping, IBT reconciliation, and calibration."""
import math
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from center_hub import _clean_vertex_meta
from obs_control import OBS
from portable import export_session
from recorder import Recorder
from sims.iracing import IracingAdapter
from sims.iracing_ibt import _video_time_for, reconcile_session_with_ibts
from sims.schema import SIM_IRACING
from sync_calibration import (
    apply_segment_video_calibration,
    diagnose_sync_segments,
    estimate_segment_deltas,
)
from telemetry import analyze
from tests.iracing_fixtures import IracingBinaryBuilder as IracingFixtureBuilder


def _iracing_pkt(st, lap=1, dist_pct=0.2, active=True, gear=3, brake=0.0, throttle=0.8):
    return dict(
        sim=SIM_IRACING,
        active=active,
        isReplay=False,
        raceTime=float(st),
        timestamp=float(st),
        lap=lap,
        lapDistPct=dist_pct,
        speed=45.0,
        gear=gear,
        brake=brake,
        throttle=throttle,
        carId=148,
        carName='FIA F4',
        trackId=606,
        trackName='Circuit Paul Ricard',
        trackConfig='Grand Prix',
        trackLengthM=5741.1,
        sessionNum=0,
        sessionType='Offline Testing',
        iracingSessionId=0,
        iracingSubSessionId=0,
        onPitRoad=False,
        trackSurface=3,
        lat=43.25267,
        lon=5.79068,
        x=0.0,
        z=0.0,
    )


class ScriptedOBS:
    """Simulated OBS capturing pause-flush delay and variable resume encode lag."""

    def __init__(self, start_wall=100.0):
        self.enabled = True
        self.owned = False
        self.stop_pending = False
        self.before_start = None
        self.pause_interrupted = False
        self.error = None
        self.wall = start_wall
        self.duration = 0.0
        self.calls = []
        self.last_record_status = {'outputActive': False, 'outputPaused': False, 'outputDuration': 0}
        self._pause_behavior = None
        self._resume_behavior = None

    def connect(self, *args, **kwargs):
        pass

    def start(self):
        if self.before_start:
            self.before_start()
        self.owned = True
        self.calls.append('start')
        return dict(wall=self.wall, video=self.duration, uncertainty=0.0, active=True, paused=False, observations=[])

    def pause(self):
        self.calls.append('pause')
        if self._pause_behavior:
            return self._pause_behavior()
        return dict(wall=self.wall, video=self.duration, uncertainty=0.0, active=True, paused=True)

    def resume(self):
        self.calls.append('resume')
        if self._resume_behavior:
            return self._resume_behavior()
        return dict(wall=self.wall, video=self.duration, uncertainty=0.0, active=True, paused=False, resumeAdvanced=True)

    def stop(self):
        self.owned = False
        self.calls.append('stop')
        return 'capture.mp4'

    def status(self):
        return dict(connected=True, owned=self.owned, externalRecording=False)


class VideoSyncPauseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.obs = ScriptedOBS()
        self.rec = Recorder(self.root, self.obs)
        self.rec.auto = True
        self.rec.adapters[SIM_IRACING] = IracingAdapter(reconcile_ibt=False)

    def tearDown(self):
        if getattr(self.rec, 'file', None) is not None:
            try:
                self.rec.file.close()
            except OSError:
                pass
        self.tmp.cleanup()

    def _run_timeline_js(self, script):
        repo_root = Path(__file__).resolve().parents[1]
        proc = subprocess.run(['node', '-e', script], text=True, capture_output=True, cwd=repo_root)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout) if proc.stdout.strip() else None

    def test_obs_pause_waits_for_two_stable_polls_during_encoder_flush(self):
        obs = OBS()
        obs.owned = True
        obs.stop_pending = False
        obs.STATE_TIMEOUT = 0.5
        obs.STATE_POLL = 0.001
        obs.PAUSE_SETTLE_POLL = 0.001
        obs.PAUSE_SETTLE_ROUNDS = 8
        obs.PAUSE_SETTLE_STABLE = 2
        # Simulate encoder flushing 374ms of trailing garage frames before stabilizing
        status_seq = [
            {'outputActive': True, 'outputPaused': False, 'outputDuration': 19850},
            {'outputActive': True, 'outputPaused': True, 'outputDuration': 19875},
            {'outputActive': True, 'outputPaused': True, 'outputDuration': 20050},
            {'outputActive': True, 'outputPaused': True, 'outputDuration': 20249},
            {'outputActive': True, 'outputPaused': True, 'outputDuration': 20249},
            {'outputActive': True, 'outputPaused': True, 'outputDuration': 20249},
        ]
        idx = {'i': 0}

        def fake_request(name, *args, **kwargs):
            if name == 'PauseRecord':
                return {}
            val = status_seq[min(idx['i'], len(status_seq) - 1)]
            idx['i'] += 1
            obs.last_record_status = dict(val)
            return dict(val)

        with patch.object(obs, 'request', side_effect=fake_request), \
             patch.object(obs, '_reconcile_owned', return_value=True), \
             patch('obs_control.time.sleep'):
            anchor = obs.pause()
        self.assertAlmostEqual(anchor['video'], 20.249, places=3)
        self.assertEqual(obs._paused_duration, 20249)

    def test_obs_resume_waits_for_advance_and_catch_up_burst(self):
        obs = OBS()
        obs.owned = True
        obs.stop_pending = False
        obs.STATE_TIMEOUT = 5.0
        obs.RESUME_ADVANCE_TIMEOUT = 1.0
        obs.RESUME_ADVANCE_POLL = 0.01
        obs.RESUME_SETTLE_INTERVAL = 0.01
        obs.RESUME_SETTLE_SAMPLES = 5
        obs.RESUME_EXTRA_SAMPLES = 3
        obs._paused_duration = 20249

        # First 3 polls still stuck at pre-resume 20.249, then encode catches up to real PTS
        samples = [
            dict(wall=200.00, video=20.249, uncertainty=0.001, active=True, paused=False),
            dict(wall=200.02, video=20.249, uncertainty=0.001, active=True, paused=False),
            dict(wall=200.04, video=20.249, uncertainty=0.001, active=True, paused=False),
            dict(wall=200.08, video=20.260, uncertainty=0.001, active=True, paused=False),  # advanced!
            dict(wall=200.11, video=20.310, uncertainty=0.001, active=True, paused=False),  # catching up
            dict(wall=200.15, video=20.390, uncertainty=0.001, active=True, paused=False),  # catching up
            dict(wall=200.18, video=20.460, uncertainty=0.001, active=True, paused=False),  # catching up
            dict(wall=200.22, video=20.530, uncertainty=0.001, active=True, paused=False),  # settled!
            dict(wall=200.25, video=20.562, uncertainty=0.001, active=True, paused=False),  # steady
            dict(wall=200.29, video=20.600, uncertainty=0.001, active=True, paused=False),  # steady
        ]
        idx_state = {'i': 0}

        def next_sample():
            i = idx_state['i']
            idx_state['i'] += 1
            if i < len(samples):
                return samples[i]
            extra = i - len(samples) + 1
            w = 200.29 + extra * 0.03
            v = 20.600 + extra * 0.03
            return dict(wall=w, video=round(v, 4), uncertainty=0.001, active=True, paused=False)

        def fake_request(name, *args, **kwargs):
            if name == 'GetRecordStatus':
                return {'outputActive': True, 'outputPaused': True, 'outputDuration': 20249}
            return {}

        with patch.object(obs, 'request', side_effect=fake_request), \
             patch.object(obs, '_reconcile_owned', return_value=True), \
             patch.object(obs, 'anchor', side_effect=next_sample), \
             patch('obs_control.time.sleep'):
            res = obs.resume()

        self.assertEqual(res['method'], 'resume-frame-settle-v2')
        self.assertTrue(res['resumeAdvanced'])
        self.assertTrue(res['resumeStable'])
        self.assertAlmostEqual(res['resumeBaseline'], 20.249, places=3)
        self.assertGreaterEqual(res['video'], 20.530)
        self.assertGreater(res['resumeAdvanceWait'], 0.0)
        self.assertGreater(res['anchorSpread'], 0.0)

    def test_zero_pauses_continuous_recording_single_segment(self):
        self.obs.wall = 100.0
        self.obs.duration = 0.0
        for k in range(120):
            self.rec.feed(_iracing_pkt(10.0 + k * 0.5), 100.0 + k * 0.5)
        self.assertEqual(len(self.rec.meta['syncSegments']), 1)
        seg = self.rec.meta['syncSegments'][0]
        self.assertAlmostEqual(seg['tStart'], 0.0, places=6)
        self.assertAlmostEqual(seg['videoStart'], 0.0, places=6)
        self.assertAlmostEqual(seg['tEnd'], 59.5, places=6)
        self.assertTrue(diagnose_sync_segments(self.rec.meta)['healthy'])

    def test_single_pause_benja_pattern_no_overlap_and_clamps_stale_anchor(self):
        # Reproduce segment 1 ending at t=19.875, stale resume returning 19.819 (< prev_video_end!)
        self.obs.wall = 100.0
        self.obs.duration = 0.0
        self.rec.feed(_iracing_pkt(10.0), 100.0)
        self.rec.feed(_iracing_pkt(29.875), 119.875)
        # Garage debounce (0.35s) triggers pause cleanly
        self.obs._pause_behavior = lambda: dict(wall=120.25, video=19.875, uncertainty=0.0, active=True, paused=True)
        self.rec.feed(_iracing_pkt(30.0, active=False), 120.0)
        self.rec.feed(_iracing_pkt(30.4, active=False), 120.4)
        self.assertEqual(self.rec.mode, 'paused')

        # Case A: stale OBS anchor below prev_video_end must clamp (never overlap!)
        self.obs._resume_behavior = lambda: dict(
            wall=135.15, video=19.819, uncertainty=0.0, active=True, paused=False,
            resumeBaseline=19.875, resumeAdvanced=False, resumeAdvanceWait=1.2,
            method='resume-frame-settle-v2',
        )
        self.rec.feed(_iracing_pkt(45.0, active=True), 135.0)
        seg2 = self.rec.meta['syncSegments'][1]
        self.assertGreaterEqual(seg2['videoStart'], 19.875)
        self.assertTrue(seg2['syncDiag']['clamped'])
        self.assertTrue(diagnose_sync_segments(self.rec.meta)['healthy'])

    def test_three_pauses_variable_encode_delay_and_long_garage_pause(self):
        self.obs.wall = 100.0
        self.obs.duration = 0.0
        t_wall = 100.0
        self.rec.feed(_iracing_pkt(0.0), t_wall)
        expected_vstarts = [0.0]
        cum_video = 0.0
        # 3 pauses with distinct garage tails (374ms, 431ms, 388ms) and 1 long 25-min pause
        pause_specs = [
            (482.328, 0.431, 0.160, 15.0),
            (236.609, 0.388, 0.220, 1500.0),  # 25-minute garage pause
            (422.281, 0.371, 0.205, 45.0),
        ]
        for run_dur, tail_s, resume_lag_s, garage_s in pause_specs:
            t_wall += run_dur
            self.rec.feed(_iracing_pkt(t_wall - 100.0), t_wall)
            cum_video += run_dur
            paused_v = round(cum_video + tail_s, 6)
            self.obs._pause_behavior = lambda pv=paused_v, w=t_wall + 0.38: dict(
                wall=w, video=pv, uncertainty=0.0, active=True, paused=True
            )
            self.rec.feed(_iracing_pkt(t_wall - 100.0, active=False), t_wall + 0.05)
            self.rec.feed(_iracing_pkt(t_wall - 100.0, active=False), t_wall + 0.42)
            self.assertEqual(self.rec.mode, 'paused')

            cum_video = paused_v
            expected_vstarts.append(cum_video)
            t_wall += garage_s
            self.obs._resume_behavior = lambda pv=cum_video, lag=resume_lag_s, w=t_wall: dict(
                wall=w + lag, video=round(pv + lag, 6), uncertainty=0.0, active=True, paused=False,
                resumeBaseline=pv, resumeAdvanced=True, resumeAdvanceWait=lag,
                method='resume-frame-settle-v2',
            )
            self.rec.feed(_iracing_pkt(t_wall - 100.0, active=True), t_wall)

        t_wall += 120.0
        self.rec.feed(_iracing_pkt(t_wall - 100.0), t_wall)
        segs = self.rec.meta['syncSegments']
        self.assertEqual(len(segs), 4)
        for seg, exp_vs in zip(segs, expected_vstarts):
            self.assertAlmostEqual(seg['videoStart'], exp_vs, places=3)
        self.assertTrue(diagnose_sync_segments(self.rec.meta)['healthy'])

        # Exercise real timeline.js seek, roundtrip, pause-tail skip, and lap comparison
        js = f"""
const assert = require('node:assert/strict');
const T = require('./public/timeline.js');
const meta = {json.dumps(self.rec.meta)};
const segs = meta.syncSegments;
for (let i = 0; i < segs.length; i++) {{
  const s = segs[i];
  const mid = (s.tStart + s.tEnd) / 2;
  assert.ok(Math.abs(T.fromVideo(meta, T.toVideo(meta, mid)) - mid) < 1e-5);
  if (i > 0) {{
    const prevEnd = segs[i-1].videoStart + segs[i-1].tEnd - segs[i-1].tStart;
    const tailMid = (prevEnd + s.videoStart) / 2;
    assert.ok(Math.abs(T.fromVideo(meta, tailMid) - s.tStart) < 1e-5);
  }}
}}
const nextP = T.nextPlayable(meta, segs[0].tEnd + 0.001, segs.at(-1).tEnd, 10000);
assert.ok(Math.abs(nextP - segs[1].tStart) < 1e-3);
console.log(JSON.stringify({{ok: true}}));
"""
        self.assertEqual(self._run_timeline_js(js)['ok'], True)

    def test_clock_jump_on_resume_stays_monotonic(self):
        self.obs.wall = 100.0
        self.rec.feed(_iracing_pkt(0.0), 100.0)
        self.rec.feed(_iracing_pkt(10.0), 110.0)
        self.obs._pause_behavior = lambda: dict(wall=110.4, video=10.4, uncertainty=0.0, active=True, paused=True)
        self.rec.pause('inactive-event')

        # Negative wall jump (anchor['wall'] < wall) and huge positive wall jump (anchor['wall'] >> wall)
        self.obs._resume_behavior = lambda: dict(
            wall=99.0, video=10.45, uncertainty=0.0, active=True, paused=False,
            resumeBaseline=10.4, resumeAdvanced=True, resumeAdvanceWait=0.05,
        )
        self.rec.feed(_iracing_pkt(20.0), 120.0)
        seg2 = self.rec.meta['syncSegments'][1]
        self.assertGreaterEqual(seg2['videoStart'], 10.4)
        self.assertTrue(diagnose_sync_segments(self.rec.meta)['healthy'])

    def test_ibt_reconciliation_preserves_multi_pause_sync_boundaries(self):
        meta = dict(
            sim=SIM_IRACING,
            iracingSessionNum=0,
            syncSegments=[
                dict(tStart=0.0, tEnd=10.0, videoStart=0.0),
                dict(tStart=10.0, tEnd=20.0, videoStart=10.4),
            ],
        )
        self.assertAlmostEqual(_video_time_for(meta, 10.0 - 5e-7, prefer_latest=True), 10.4, places=5)
        self.assertAlmostEqual(_video_time_for(meta, 10.0, prefer_latest=False), 10.0, places=6)
        live_rows = [dict(sim=SIM_IRACING, t=k * 0.5, raceTime=k * 0.5, breakBefore=False) for k in range(21)]
        live_rows += [dict(sim=SIM_IRACING, t=10.0 + k * 0.5, raceTime=30.0 + k * 0.5, breakBefore=(k == 0)) for k in range(21)]
        builder = IracingFixtureBuilder()
        samples_a = [dict(SessionTime=k * 0.5, Lap=1, Speed=30.0, IsOnTrack=True, PlayerTrackSurface=3, SessionNum=0, Lat=43.25, Lon=5.79) for k in range(21)]
        samples_b = [dict(SessionTime=30.0 + k * 0.5, Lap=2, Speed=30.0, IsOnTrack=True, PlayerTrackSurface=3, SessionNum=0, Lat=43.25, Lon=5.79) for k in range(21)]
        ibt_a = builder.build_ibt(samples_a, start_date=1735001000)
        ibt_b = builder.build_ibt(samples_b, start_date=1735001030)
        updated, rec_rows = reconcile_session_with_ibts(meta, live_rows, [ibt_a, ibt_b])
        self.assertEqual(updated['telemetrySource'], 'ibt')
        self.assertEqual(updated['syncSegments'], meta['syncSegments'])
        brk_idx = next(i for i, r in enumerate(rec_rows) if r.get('breakBefore'))
        self.assertAlmostEqual(rec_rows[brk_idx]['videoTime'], 10.4, places=5)

    def test_sync_calibration_diagnostics_and_overlap_rejection(self):
        bad_meta = dict(
            version=2,
            offset=0,
            syncSegments=[
                dict(tStart=0.093, tEnd=19.968, videoStart=0.0),
                dict(tStart=19.968, tEnd=1997.734, videoStart=19.819),
            ],
        )
        diag_bad = diagnose_sync_segments(bad_meta)
        self.assertFalse(diag_bad['healthy'])
        self.assertEqual(diag_bad['issues'][0]['code'], 'video_overlap')

        events = [
            dict(segment=1, channel='gear', delta_ms=-5.0),
            dict(segment=1, channel='gear', delta_ms=-4.0),
            dict(segment=1, channel='gear', delta_ms=-6.0),
            dict(segment=2, channel='gear', delta_ms=432.0),
            dict(segment=2, channel='gear', delta_ms=430.0),
            dict(segment=2, channel='gear', delta_ms=428.0),
        ]
        est = estimate_segment_deltas(events, bad_meta['syncSegments'], min_events=3)
        self.assertEqual(est[1]['recommendedDeltaSeconds'], 0.0)
        self.assertAlmostEqual(est[2]['recommendedDeltaSeconds'], 0.430, places=3)

        fixed = apply_segment_video_calibration(bad_meta, {2: 0.430}, mp4_duration=2000.0)
        self.assertAlmostEqual(fixed['syncSegments'][1]['videoStart'], 20.249, places=3)
        self.assertEqual(fixed['syncSegments'][0]['videoStart'], 0.0)
        self.assertEqual(fixed['syncCalibration']['previousVideoStarts'], [0.0, 19.819])
        self.assertTrue(diagnose_sync_segments(fixed, mp4_duration=2000.0)['healthy'])

        # Reject calibration that creates overlap or exceeds MP4 duration
        with self.assertRaises(ValueError):
            apply_segment_video_calibration(fixed, {2: -0.5})
        with self.assertRaises(ValueError):
            apply_segment_video_calibration(fixed, {2: 5.0}, mp4_duration=2000.0)

    def _sim_resume_scenario(self, mode, delay, fps=30.0):
        start = 19.968
        true_video = 20.249
        wall = 200.0
        baseline = {'contador_atrasado': 19.819, 'atraso_sin_solape': 20.044}.get(mode, true_video)
        obs = OBS()
        obs.owned = True
        obs._paused_duration = round(baseline * 1000)
        rec = Recorder.__new__(Recorder)
        rec.t = start
        rec.meta = dict(syncState='estimated', syncSegments=[
            dict(tStart=0.093, tEnd=start, videoStart=0.0, uncertainty=0.0)
        ])

        class Clock:
            now = wall

            @classmethod
            def monotonic(cls):
                return cls.now

            @classmethod
            def sleep(cls, seconds):
                cls.now += seconds

        paused = True

        def request(name, *args, **kwargs):
            nonlocal paused
            if name == 'ResumeRecord':
                paused = False
                return {}
            dt = Clock.now - wall
            pts = math.floor(dt * fps + 1e-7) / fps
            if mode in ('contador_atrasado', 'atraso_sin_solape') and dt >= delay:
                pts += true_video - baseline
            if dt < delay:
                if mode == 'primer_frame_y_espera':
                    pts = min(1.0 / fps, pts)
                elif mode == 'congelado':
                    pts = 0.0
            return dict(outputActive=True, outputPaused=paused,
                        outputDuration=round(1000 * (baseline + pts)))

        with patch('obs_control.time', Clock), patch.object(obs, 'request', side_effect=request):
            anchor = obs.resume()
            rec.set_segment(anchor, wall, baseline=baseline)
        seg = rec.segment
        seg['tEnd'] = start + 60.0
        # Measure playback error at start (+0.1s), +5s, and end (+60s)
        errors_ms = {}
        for label, offset_t in (('start', 0.1), ('plus5', 5.0), ('end', 60.0)):
            t_q = start + offset_t
            self.assertLessEqual(seg['tStart'], t_q + 1e-6)
            mapped_v = seg['videoStart'] + (t_q - seg['tStart'])
            errors_ms[label] = abs(1000.0 * ((true_video + offset_t) - mapped_v))
        return errors_ms, Clock.now - wall, anchor, seg

    def test_all_seven_resume_scenarios_within_one_frame_at_30fps(self):
        scenarios = [
            ('normal', 0.0),
            ('congelado', 0.15),
            ('primer_frame_y_espera', 0.35),
            ('contador_atrasado', 0.15),
            ('contador_atrasado', 0.35),
            ('atraso_sin_solape', 0.35),
            ('congelado', 1.60),
        ]
        for mode, delay in scenarios:
            errors_ms, wait_s, anchor, seg = self._sim_resume_scenario(mode, delay, fps=30.0)
            self.assertLessEqual(wait_s, 0.95, f'{mode} {delay}s blocked too long: {wait_s}s')
            for pt, err in errors_ms.items():
                self.assertLessEqual(err, 33.4, f'{mode} {delay}s @ {pt}: {err:.1f}ms > 1 frame')
            self.assertFalse(seg['syncDiag']['clamped'], f'{mode} {delay}s unexpectedly clamped')
            if mode == 'congelado' and delay >= 1.0:
                self.assertFalse(anchor['resumeAdvanced'])
                self.assertTrue(seg['syncUncertain'])
                self.assertTrue(seg['syncDiag']['resumePendingReconcile'])
                self.assertAlmostEqual(seg['tStart'], 19.968, places=6)
            else:
                self.assertTrue(anchor['resumeAdvanced'])
                self.assertTrue(anchor['resumeStable'])

    def test_resume_fps_variations_within_one_frame_plus_margin(self):
        for fps in (24.0, 25.0, 30.0, 50.0, 60.0, 120.0):
            frame_ms = 1000.0 / fps
            errors_ms, wait_s, anchor, seg = self._sim_resume_scenario('contador_atrasado', 0.35, fps=fps)
            self.assertLessEqual(wait_s, 0.95, f'fps={fps} waited {wait_s}s')
            self.assertTrue(anchor['resumeAdvanced'], f'fps={fps} did not advance')
            self.assertLessEqual(errors_ms['plus5'], max(33.4, frame_ms + 2.0), f'fps={fps} err={errors_ms}')

    def test_live_nonblocking_reconcile_recovers_after_1_6s_freeze_and_stale_baseline(self):
        start_wall = 100.0
        self.obs.wall = start_wall
        self.obs.duration = 0.0
        self.rec.feed(_iracing_pkt(0.0, lap=1), start_wall)
        self.rec.feed(_iracing_pkt(19.875, lap=1), start_wall + 19.875)
        self.obs._pause_behavior = lambda: dict(wall=start_wall + 20.25, video=20.249, uncertainty=0.0, active=True, paused=True)
        self.rec.pause('inactive-event')

        # Resume with counter frozen at stale 19.819 (true video is 20.249) for 1.6s
        resume_wall = start_wall + 30.0
        true_video = 20.249
        self.obs._resume_behavior = lambda: dict(
            wall=resume_wall, video=19.819, uncertainty=0.0, active=True, paused=False,
            resumeBaseline=19.819, resumeAdvanced=False, resumeStable=False,
            resumePendingReconcile=True, resumeAdvanceWait=0.5,
            method='resume-frozen-fallback-v2',
        )

        # Anchor reports frozen 19.819 until dt>=1.6s, then catches up to true_video + dt
        sim_clock = {'now': resume_wall}

        def live_anchor():
            dt = sim_clock['now'] - resume_wall
            vid = 19.819 if dt < 1.6 else round(true_video + dt, 6)
            return dict(wall=sim_clock['now'], video=vid, uncertainty=0.0, active=True, paused=False)

        self.obs.anchor = live_anchor
        count_before = 2
        for k in range(40):
            w = resume_wall + k * 0.1
            sim_clock['now'] = w
            self.rec.feed(_iracing_pkt(30.0 + k * 0.1, lap=2, dist_pct=(0.1 + k * 0.02) % 1.0), w)

        seg2 = self.rec.meta['syncSegments'][1]
        self.assertAlmostEqual(seg2['tStart'], 19.875, places=6)
        self.assertAlmostEqual(seg2['videoStart'], true_video, places=2)
        self.assertNotIn('syncUncertain', seg2)
        self.assertEqual(seg2['syncDiag']['syncQuality'], 'reconciled')
        self.assertFalse(seg2['syncDiag']['resumePendingReconcile'])
        # Confirm zero samples lost across pause + reconciliation
        lines = (self.root / f"{self.rec.meta['id']}.jsonl").read_text(encoding='utf-8').strip().splitlines()
        self.assertEqual(len(lines), count_before + 40)

    def test_unrecovered_freeze_marks_only_affected_segment_uncertain_and_keeps_samples(self):
        start_wall = 100.0
        self.rec.feed(_iracing_pkt(0.0, lap=1, dist_pct=0.1), start_wall)
        self.rec.feed(_iracing_pkt(10.0, lap=1, dist_pct=0.5), start_wall + 10.0)
        self.obs._pause_behavior = lambda: dict(wall=start_wall + 10.4, video=10.4, uncertainty=0.0, active=True, paused=True)
        self.rec.pause('inactive-event')

        resume_wall = start_wall + 20.0
        self.obs._resume_behavior = lambda: dict(
            wall=resume_wall, video=10.4, uncertainty=0.0, active=True, paused=False,
            resumeBaseline=10.4, resumeAdvanced=False, resumeStable=False,
            resumePendingReconcile=True, resumeAdvanceWait=0.5,
            method='resume-frozen-fallback-v2',
        )
        # Counter stays permanently frozen for >5s
        self.obs.anchor = lambda: dict(wall=resume_wall + 6.0, video=10.4, uncertainty=0.0, active=True, paused=False)
        for k in range(12):
            w = resume_wall + k * 0.6
            self.rec.feed(_iracing_pkt(20.0 + k * 0.6, lap=2, dist_pct=(0.1 + k * 0.07) % 1.0), w)

        seg1, seg2 = self.rec.meta['syncSegments']
        self.assertNotIn('syncUncertain', seg1)
        self.assertTrue(seg2['syncUncertain'])
        self.assertTrue(seg2['syncDiag']['reconcileTimedOut'])
        self.assertEqual(seg2['syncDiag']['syncQuality'], 'uncertain')
        self.assertAlmostEqual(seg2['tStart'], 10.0, places=6)

        # Samples & laps preserved; center_hub & portable preserve diagnostics while compacting 0-pause segs
        sid = self.rec.meta['id']
        self.rec.finish('test')
        meta = json.loads((self.root / f'{sid}.json').read_text(encoding='utf-8'))
        jsonl_path = self.root / f'{sid}.jsonl'
        rows = [json.loads(ln) for ln in jsonl_path.read_text(encoding='utf-8').splitlines() if ln.strip()]
        self.assertEqual(len(rows), 14)
        self.assertGreaterEqual(len(analyze(rows)), 2)

        cleaned = _clean_vertex_meta(meta)
        self.assertTrue(cleaned['syncSegments'][1]['syncUncertain'])
        self.assertEqual(cleaned['syncSegments'][1]['syncDiag']['syncQuality'], 'uncertain')
        self.assertIn('syncHealth', cleaned)

        # Plain 0-pause segment keeps strict 4 keys without syncHealth noise
        plain = _clean_vertex_meta(dict(
            version=2, offset=0, syncState='estimated',
            syncSegments=[dict(tStart=0.0, tEnd=125.0, videoStart=0.0, uncertainty=0.0)],
        ))
        self.assertEqual(plain['syncSegments'], [dict(tStart=0.0, tEnd=125.0, videoStart=0.0, uncertainty=0.0)])
        self.assertNotIn('syncHealth', plain)

        # Portable .vrtx export succeeds and retains syncHealth & segment diagnostics
        export_meta = dict(cleaned, ended=meta['ended'], name='Sync Test', created=meta['created'], videoPath=None)
        vrtx_path = self.root / 'test.vrtx'
        export_session(export_meta, jsonl_path, vrtx_path)
        import zipfile
        with zipfile.ZipFile(vrtx_path) as zf:
            exported_meta = json.loads(zf.read('session.json').decode('utf-8'))
        self.assertIn('syncHealth', exported_meta)
        self.assertTrue(exported_meta['syncSegments'][1]['syncUncertain'])


if __name__ == '__main__':
    unittest.main()
