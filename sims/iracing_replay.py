"""Detector for iRacing .rpy replay files saved during or after a stint."""
from pathlib import Path
import time


def default_iracing_telemetry_dir():
    return Path.home() / 'Documents' / 'iRacing' / 'telemetry'


def default_iracing_replay_dir():
    return Path.home() / 'Documents' / 'iRacing' / 'replay'


class IracingReplayWatcher:
    """Watches Documents\\iRacing\\replay\\ for newly saved or updated .rpy files."""

    def __init__(self, replay_dir=None):
        self.replay_dir = Path(replay_dir) if replay_dir else default_iracing_replay_dir()

    def snapshot(self):
        """Capture current .rpy files as {name: (size, mtime_ns)}."""
        if not self.replay_dir.is_dir():
            return {}
        state = {}
        for path in self.replay_dir.glob('*.rpy'):
            try:
                st = path.stat()
                state[path.name] = (st.st_size, st.st_mtime_ns)
            except OSError:
                continue
        return state

    def _wait_stable(self, path, stability_seconds, timeout, poll=0.05):
        if stability_seconds <= 0 or timeout <= 0:
            try:
                return path.stat()
            except OSError:
                return None
        deadline = time.monotonic() + timeout
        last_sig = None
        stable_since = None
        last_stat = None
        while True:
            try:
                st = path.stat()
                sig = (st.st_size, st.st_mtime_ns)
                last_stat = st
            except OSError:
                return None
            now = time.monotonic()
            if sig == last_sig and sig[0] > 0:
                if stable_since is None:
                    stable_since = now
                if now - stable_since >= stability_seconds:
                    return st
            else:
                last_sig = sig
                stable_since = now
            if now >= deadline:
                return last_stat if (last_stat and last_stat.st_size > 0) else None
            time.sleep(min(poll, max(0.0, deadline - now)))

    def detect_new(self, baseline=None, started_after=None, stability_seconds=0.3, timeout=2.0):
        """Return newly created or modified .rpy files since baseline snapshot.

        Returns `(local_entries, portable_entries)` where local_entries include full OS `path`
        and portable_entries only keep safe `{name, size, mtime}` metadata.
        """
        if not self.replay_dir.is_dir():
            return [], []
        baseline = baseline or {}
        candidates = []
        for path in sorted(self.replay_dir.glob('*.rpy'), key=lambda p: p.stat().st_mtime):
            try:
                st = path.stat()
            except OSError:
                continue
            prev = baseline.get(path.name)
            is_new = prev is None
            is_modified = prev is not None and (st.st_size, st.st_mtime_ns) != prev
            if not (is_new or is_modified):
                continue
            if started_after is not None and st.st_mtime < started_after - 2.0:
                continue
            candidates.append(path)

        local_entries = []
        portable_entries = []
        for path in candidates:
            st = self._wait_stable(path, stability_seconds=stability_seconds, timeout=timeout)
            if st is None or st.st_size <= 0:
                continue
            portable = {
                'name': path.name,
                'size': int(st.st_size),
                'mtime': float(st.st_mtime),
            }
            local = dict(portable, path=str(path.resolve()))
            portable_entries.append(portable)
            local_entries.append(local)
        return local_entries, portable_entries
