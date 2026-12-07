"""Cached Windows process presence for supported sims; no game memory is read."""
import os
import time
import threading
import ctypes
from ctypes import wintypes

FH6_EXECUTABLES = frozenset({'forzahorizon6.exe'})
IRACING_EXECUTABLES = frozenset({
    'iracingsim64dx11.exe',
    'iracingsim64.exe',
    'iracingsim64dx11vr.exe',
})


def _running_process_names():
    if os.name != 'nt':
        return None
    class ProcessEntry(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('usage', wintypes.DWORD),
                    ('pid', wintypes.DWORD), ('heap', ctypes.c_size_t),
                    ('module', wintypes.DWORD), ('threads', wintypes.DWORD),
                    ('parent', wintypes.DWORD), ('priority', wintypes.LONG),
                    ('flags', wintypes.DWORD), ('exe', wintypes.WCHAR * 260)]
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
    kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateToolhelp32Snapshot(2, 0)
    if handle == ctypes.c_void_p(-1).value:
        return None
    try:
        names = set()
        entry = ProcessEntry()
        entry.size = ctypes.sizeof(entry)
        success = kernel.Process32FirstW(handle, ctypes.byref(entry))
        while success:
            names.add(entry.exe.casefold())
            success = kernel.Process32NextW(handle, ctypes.byref(entry))
        return names
    finally:
        kernel.CloseHandle(handle)


def running_sims():
    names = _running_process_names()
    if names is None:
        return None
    return {
        'fh6': bool(names & FH6_EXECUTABLES),
        'iracing': bool(names & IRACING_EXECUTABLES),
    }


def forza_running():
    sims = running_sims()
    return None if sims is None else sims['fh6']


def iracing_running():
    sims = running_sims()
    return None if sims is None else sims['iracing']


class GamePresence:
    def __init__(self, probe=None):
        self.checked = -float('inf')
        self.running = None
        self._sims = None
        self._probe = probe or running_sims
        self.lock = threading.Lock()

    def _refresh_locked(self):
        now = time.monotonic()
        if now - self.checked >= 2:
            self._sims = self._probe()
            self.running = None if self._sims is None else any(self._sims.values())
            self.checked = now

    def sims(self):
        with self.lock:
            self._refresh_locked()
            return dict(self._sims) if isinstance(self._sims, dict) else None

    def get(self, sim=None):
        with self.lock:
            self._refresh_locked()
            if sim is not None:
                return self._sims.get(sim) if isinstance(self._sims, dict) else None
            return self.running
