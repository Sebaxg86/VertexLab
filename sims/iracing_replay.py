"""Detector for iRacing .rpy replay files saved during or after a stint."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import time


class _GUID(ctypes.Structure):
    _fields_ = [
        ('Data1', wintypes.DWORD),
        ('Data2', wintypes.WORD),
        ('Data3', wintypes.WORD),
        ('Data4', ctypes.c_ubyte * 8),
    ]


# FOLDERID_Documents = {FDD39AD0-238F-46AF-ADB4-6C85480369C7}
_FOLDERID_DOCUMENTS = _GUID(
    0xFDD39AD0, 0x238F, 0x46AF,
    (ctypes.c_ubyte * 8)(0xAD, 0xB4, 0x6C, 0x85, 0x48, 0x03, 0x69, 0xC7),
)


def windows_documents_dir():
    """Return the active Windows My Documents folder (handles OneDrive and localized paths)."""
    if os.name == 'nt':
        try:
            shell32 = ctypes.WinDLL('shell32', use_last_error=True)
            ole32 = ctypes.WinDLL('ole32', use_last_error=True)
            shell32.SHGetKnownFolderPath.argtypes = [
                ctypes.POINTER(_GUID), wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_wchar_p)
            ]
            shell32.SHGetKnownFolderPath.restype = ctypes.c_long
            ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
            path_ptr = ctypes.c_wchar_p()
            hr = shell32.SHGetKnownFolderPath(ctypes.byref(_FOLDERID_DOCUMENTS), 0, None, ctypes.byref(path_ptr))
            if hr == 0 and path_ptr.value:
                try:
                    return Path(path_ptr.value)
                finally:
                    ole32.CoTaskMemFree(path_ptr)
        except Exception:
            pass
    return Path.home() / 'Documents'


def _dedupe_paths(paths):
    seen = set()
    unique = []
    for raw in paths:
        if raw is None:
            continue
        p = Path(raw).expanduser()
        try:
            key = os.path.normcase(str(p.resolve()))
        except OSError:
            key = os.path.normcase(str(p))
        if key in seen:
            continue
        seen.add(key)
        unique.append(p)
    return unique


def candidate_iracing_dirs():
    """Return deduplicated candidate iRacing Documents folders (Known Folder, local, OneDrive)."""
    return _dedupe_paths([
        windows_documents_dir() / 'iRacing',
        Path.home() / 'Documents' / 'iRacing',
        Path.home() / 'OneDrive' / 'Documents' / 'iRacing',
    ])


def candidate_iracing_telemetry_dirs(configured_dir=None):
    """Return deduplicated candidate iRacing telemetry directories."""
    raw = [Path(configured_dir).expanduser()] if configured_dir else []
    raw.extend(d / 'telemetry' for d in candidate_iracing_dirs())
    return _dedupe_paths(raw)


def default_iracing_telemetry_dir():
    candidates = candidate_iracing_telemetry_dirs()
    for path in candidates:
        try:
            if path.is_dir() and next(path.glob('*.ibt'), None) is not None:
                return path
        except OSError:
            continue
    for path in candidates:
        try:
            if path.is_dir():
                return path
        except OSError:
            continue
    return windows_documents_dir() / 'iRacing' / 'telemetry'


def default_iracing_replay_dir():
    return windows_documents_dir() / 'iRacing' / 'replay'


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
