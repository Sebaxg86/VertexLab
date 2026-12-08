import json
import subprocess
import unittest
from pathlib import Path
from telemetry import analyze


class BrowserParityTests(unittest.TestCase):
    def test_python_and_browser_compute_equivalent_laps_gaps_and_distances(self):
        rows = [dict(t=t, timestamp=stamp, lap=lap, x=x, z=z, speed=100, breakBefore=cut)
                for t,stamp,lap,x,z,cut in [(0,0,0,0,0,False),(.1,100,0,3,4,False),
                    (.2,200,1,0,0,False),(.3,300,1,6,8,False),(.3,300,1,7,9,True),
                    (2,400,1,8,10,False),(2.1,1,1,0,0,False),(2.2,2,2,3,4,False)]]
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(['node','-e',"let s='';process.stdin.on('data',c=>s+=c);process.stdin.on('end',()=>process.stdout.write(JSON.stringify(require('./public/browser-core.js').analyze(JSON.parse(s)))));"],
                                input=json.dumps(rows),capture_output=True,text=True,cwd=root,check=True)
        browser = json.loads(result.stdout)
        expected = analyze(rows)
        self.assertEqual(len(browser),len(expected))
        for a,b in zip(browser,expected):
            self.assertEqual((a['id'],a['number'],a['partial']),(b['id'],b['number'],b['partial']))
            for x,y in zip(a['rows'],b['rows']):
                self.assertEqual(x['gap'],y['gap'])
                self.assertAlmostEqual(x['d'],y['d'],places=10)
                self.assertEqual(x['t'],y['t'])

    def test_python_and_browser_agree_on_iracing_pit_outlap_and_flying_laps(self):
        rows = [
            # Outlap starting in pit stall (trackSurface=1, lapDistPct=0.85) -> partial=True
            dict(sim='iracing', t=0.0, timestamp=0, lap=0, lapTime=0.0, lapDistPct=0.85, trackSurface=1, x=0.0, z=0.0, speed=40.0, breakBefore=False),
            dict(sim='iracing', t=1.0, timestamp=1000, lap=0, lapTime=1.0, lapDistPct=0.95, trackSurface=3, x=20.0, z=0.0, speed=80.0, breakBefore=False),
            # Complete flying lap 1 -> partial=False
            dict(sim='iracing', t=2.0, timestamp=2000, lap=1, lapTime=0.0, lapDistPct=0.01, trackSurface=3, x=0.0, z=0.0, speed=150.0, breakBefore=False),
            dict(sim='iracing', t=3.0, timestamp=3000, lap=1, lapTime=1.0, lapDistPct=0.50, trackSurface=0, offTrack=True, x=60.0, z=60.0, speed=150.0, breakBefore=False),
            dict(sim='iracing', t=4.0, timestamp=4000, lap=1, lapTime=2.0, lapDistPct=0.99, trackSurface=3, x=2.0, z=1.0, speed=150.0, breakBefore=False),
            # Complete flying lap 2 closing near start/finish -> partial=False
            dict(sim='iracing', t=5.0, timestamp=5000, lap=2, lapTime=0.0, lapDistPct=0.01, trackSurface=3, x=0.0, z=0.0, speed=155.0, breakBefore=False),
            dict(sim='iracing', t=6.0, timestamp=6000, lap=2, lapTime=1.0, lapDistPct=0.50, trackSurface=3, x=60.0, z=60.0, speed=155.0, breakBefore=False),
            dict(sim='iracing', t=7.0, timestamp=7000, lap=2, lapTime=2.0, lapDistPct=0.99, trackSurface=3, x=2.0, z=1.0, speed=155.0, breakBefore=False),
            # Aborted middle lap (only 3% completed before ESC/reset) -> partial=True
            dict(sim='iracing', t=8.0, timestamp=8000, lap=3, lapTime=0.0, lapDistPct=0.005, trackSurface=3, x=0.0, z=0.0, speed=155.0, breakBefore=False),
            dict(sim='iracing', t=9.0, timestamp=9000, lap=3, lapTime=1.0, lapDistPct=0.03, trackSurface=3, x=15.0, z=0.0, speed=10.0, breakBefore=False),
            # Final partial lap after pit reset -> partial=True
            dict(sim='iracing', t=10.0, timestamp=10000, lap=4, lapTime=0.0, lapDistPct=0.99, trackSurface=1, x=0.0, z=0.0, speed=20.0, breakBefore=False),
            dict(sim='iracing', t=11.0, timestamp=11000, lap=4, lapTime=1.0, lapDistPct=0.10, trackSurface=2, x=40.0, z=0.0, speed=60.0, breakBefore=False),
        ]
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(
            ['node', '-e', "let s='';process.stdin.on('data',c=>s+=c);process.stdin.on('end',()=>process.stdout.write(JSON.stringify(require('./public/browser-core.js').analyze(JSON.parse(s)))));"],
            input=json.dumps(rows), capture_output=True, text=True, cwd=root, check=True,
        )
        browser = json.loads(result.stdout)
        expected = analyze(rows)
        self.assertEqual([l['partial'] for l in expected], [True, False, False, True, True])
        self.assertEqual([l['partial'] for l in browser], [True, False, False, True, True])
