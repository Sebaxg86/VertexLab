import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sims.iracing_replay import IracingReplayWatcher


class IracingReplayWatcherTests(unittest.TestCase):
    def test_detects_only_new_and_modified_replays_and_strips_paths_in_portable_view(self):
        with tempfile.TemporaryDirectory() as tmp:
            replay_dir = Path(tmp) / 'replay'
            replay_dir.mkdir()
            existing = replay_dir / 'existing.rpy'
            existing.write_bytes(b'already-there')
            updated = replay_dir / 'updated.rpy'
            updated.write_bytes(b'v1')

            watcher = IracingReplayWatcher(replay_dir)
            baseline = watcher.snapshot()
            started = time.time()

            # Create a new replay and grow an existing replay
            fresh = replay_dir / 'coaching_spa.rpy'
            fresh.write_bytes(b'fresh-replay-data')
            updated.write_bytes(b'v2-bigger-replay-data')
            # Non-.rpy files must be ignored
            (replay_dir / 'notes.txt').write_text('ignore me', encoding='utf-8')
            # Ensure mtime is distinct even on coarse filesystems
            now = time.time() + 1.0
            os.utime(fresh, (now, now))
            os.utime(updated, (now, now))

            local_entries, portable_entries = watcher.detect_new(
                baseline=baseline,
                started_after=started,
                stability_seconds=0.05,
                timeout=0.5,
            )

            self.assertEqual([e['name'] for e in local_entries], ['coaching_spa.rpy', 'updated.rpy'])
            self.assertEqual([e['name'] for e in portable_entries], ['coaching_spa.rpy', 'updated.rpy'])
            for entry in local_entries:
                self.assertTrue(Path(entry['path']).is_file())
            for entry in portable_entries:
                self.assertNotIn('path', entry)
                self.assertGreater(entry['size'], 0)

    def test_missing_directory_returns_empty_without_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            watcher = IracingReplayWatcher(Path(tmp) / 'does-not-exist')
            self.assertEqual(watcher.snapshot(), {})
            self.assertEqual(watcher.detect_new(baseline={}, stability_seconds=0, timeout=0), ([], []))


if __name__ == '__main__':
    unittest.main()
