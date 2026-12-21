"""iRacing Shared Memory (IRSDK, 60 Hz) reader and passive background TelemetrySource."""
import ctypes
from ctypes import wintypes
import logging
import os
import struct
import threading
import time

from sims.iracing_vars import (
    IRSDK_HEADER_SIZE,
    IracingSampleMapper,
    parse_header,
    parse_var_headers,
)
from sims.iracing_yaml import extract_session_info, parse_iracing_yaml
from sims.schema import GeoProjector, SIM_IRACING

IRSDK_MEMMAP_NAME = 'Local\\IRSDKMemMapFileName'
IRSDK_DATA_VALID_EVENT = 'Local\\IRSDKDataValidEvent'
IRSDK_BROADCAST_MSG_NAME = 'IRSDK_BROADCASTMSG'
IRSDK_BROADCAST_TELEM_COMMAND = 10
IRSDK_TELEM_CMD_STOP = 0
IRSDK_TELEM_CMD_START = 1
IRSDK_TELEM_CMD_RESTART = 2

_BROADCAST_HWND = 0xFFFF
_BROADCAST_MSG_ID = None
_USER32 = None

_FILE_MAP_READ = 0x0004
_SYNCHRONIZE = 0x00100000
_WAIT_OBJECT_0 = 0x00000000
_TICK_STRUCT = struct.Struct('<i')


def broadcast_telem_command(mode):
    """Send IRSDK_BROADCASTMSG irsdk_BroadcastTelemCommand to iRacing on Windows."""
    if os.name != 'nt':
        return False
    global _USER32, _BROADCAST_MSG_ID
    try:
        if _USER32 is None:
            u32 = ctypes.WinDLL('user32', use_last_error=True)
            u32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
            u32.RegisterWindowMessageW.restype = wintypes.UINT
            u32.SendNotifyMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            u32.SendNotifyMessageW.restype = wintypes.BOOL
            _USER32 = u32
        if not _BROADCAST_MSG_ID:
            _BROADCAST_MSG_ID = int(_USER32.RegisterWindowMessageW(IRSDK_BROADCAST_MSG_NAME) or 0)
        if not _BROADCAST_MSG_ID:
            return False
        wparam = IRSDK_BROADCAST_TELEM_COMMAND | (int(mode) << 16)
        return bool(_USER32.SendNotifyMessageW(_BROADCAST_HWND, _BROADCAST_MSG_ID, wparam, 0))
    except Exception:
        return False


class _MemoryBasicInformation(ctypes.Structure):
    _fields_ = [
        ('BaseAddress', ctypes.c_void_p),
        ('AllocationBase', ctypes.c_void_p),
        ('AllocationProtect', wintypes.DWORD),
        ('RegionSize', ctypes.c_size_t),
        ('State', wintypes.DWORD),
        ('Protect', wintypes.DWORD),
        ('Type', wintypes.DWORD),
    ]


class Win32IracingMemory:
    """Read-only Windows shared memory backend using OpenFileMappingW (never creates mapping)."""

    def __init__(self, memmap_name=IRSDK_MEMMAP_NAME, event_name=IRSDK_DATA_VALID_EVENT):
        self.memmap_name = memmap_name
        self.event_name = event_name
        self._kernel = None
        self._map_handle = None
        self._view_ptr = None
        self._event_handle = None
        self._size = 0

    def _init_kernel(self):
        if self._kernel is not None:
            return self._kernel
        k = ctypes.WinDLL('kernel32', use_last_error=True)
        k.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        k.OpenFileMappingW.restype = ctypes.c_void_p
        k.MapViewOfFile.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
        k.MapViewOfFile.restype = ctypes.c_void_p
        k.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
        k.UnmapViewOfFile.restype = wintypes.BOOL
        k.VirtualQuery.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MemoryBasicInformation), ctypes.c_size_t]
        k.VirtualQuery.restype = ctypes.c_size_t
        k.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        k.OpenEventW.restype = ctypes.c_void_p
        k.WaitForSingleObject.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        k.WaitForSingleObject.restype = wintypes.DWORD
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        k.CloseHandle.restype = wintypes.BOOL
        self._kernel = k
        return k

    @property
    def is_open(self):
        return bool(self._view_ptr and self._size >= IRSDK_HEADER_SIZE)

    @property
    def size(self):
        return self._size

    def open(self):
        if os.name != 'nt':
            return False
        if self.is_open:
            return True
        k = self._init_kernel()
        handle = k.OpenFileMappingW(_FILE_MAP_READ, False, self.memmap_name)
        if not handle:
            return False
        view = k.MapViewOfFile(handle, _FILE_MAP_READ, 0, 0, 0)
        if not view:
            k.CloseHandle(handle)
            return False
        mbi = _MemoryBasicInformation()
        queried = k.VirtualQuery(view, ctypes.byref(mbi), ctypes.sizeof(mbi))
        if not queried or mbi.RegionSize < IRSDK_HEADER_SIZE:
            k.UnmapViewOfFile(view)
            k.CloseHandle(handle)
            return False
        self._map_handle = handle
        self._view_ptr = view
        self._size = int(mbi.RegionSize)
        self._event_handle = k.OpenEventW(_SYNCHRONIZE, False, self.event_name) or None
        return True

    def read(self, offset, length):
        if not self.is_open or offset < 0 or length < 0 or offset + length > self._size:
            raise ValueError('Lectura fuera de rango en memoria compartida de iRacing')
        return ctypes.string_at(self._view_ptr + offset, length)

    def wait_data(self, timeout=0.02):
        if self._event_handle and self._kernel:
            ms = max(1, int(timeout * 1000))
            return self._kernel.WaitForSingleObject(self._event_handle, ms) == _WAIT_OBJECT_0
        time.sleep(min(timeout, 1.0 / 120.0))
        return True

    def close(self):
        k = self._kernel
        if k is not None:
            if self._event_handle:
                k.CloseHandle(self._event_handle)
            if self._view_ptr:
                k.UnmapViewOfFile(self._view_ptr)
            if self._map_handle:
                k.CloseHandle(self._map_handle)
        self._event_handle = None
        self._view_ptr = None
        self._map_handle = None
        self._size = 0


class BytesIracingMemory:
    """In-memory mock backend for unit tests (supports live mutations and tear injection)."""

    def __init__(self, buffer=None, available=True, on_read=None):
        self.buffer = bytearray(buffer) if buffer is not None else bytearray()
        self.available = available
        self.on_read = on_read
        self._opened = False

    @property
    def is_open(self):
        return self._opened and self.available and len(self.buffer) >= IRSDK_HEADER_SIZE

    @property
    def size(self):
        return len(self.buffer) if self._opened else 0

    def open(self):
        if not self.available or len(self.buffer) < IRSDK_HEADER_SIZE:
            self._opened = False
            return False
        self._opened = True
        return True

    def read(self, offset, length):
        if not self.is_open or offset < 0 or length < 0 or offset + length > len(self.buffer):
            raise ValueError('Lectura fuera de rango en memoria simulada de iRacing')
        if self.on_read is not None:
            self.on_read(offset, length, self.buffer)
        return bytes(self.buffer[offset:offset + length])

    def wait_data(self, timeout=0.02):
        time.sleep(min(timeout, 0.005))
        return self.is_open

    def close(self):
        self._opened = False


class IracingShmReader:
    """Lock-free IRSDK shared memory reader with tick consistency check and lazy YAML reload."""

    def __init__(self, backend=None):
        self.backend = backend if backend is not None else Win32IracingMemory()
        self.connected = False
        self.header = None
        self.var_headers = {}
        self.session_info = {}
        self._mapper = None
        self._projector = GeoProjector()
        self._last_session_info_update = None
        self._last_var_signature = None
        self._last_tick = -1
        self._last_session_key = None

    def _reset_state(self):
        self.connected = False
        self.header = None
        self.var_headers = {}
        self.session_info = {}
        if self._mapper is not None:
            self._mapper.reset_dead_reckoning()
        self._mapper = None
        self._last_session_info_update = None
        self._last_var_signature = None
        self._last_tick = -1
        self._last_session_key = None
        self._projector.reset()

    def close(self):
        self.backend.close()
        self._reset_state()

    def poll(self, force=False):
        """Read next canonical row if connected and a new tick is available.

        Returns tuple `(event, row)` where `event` is one of:
          - `'row'`: new sample decoded
          - `'idle'`: connected (or still disconnected) with no new tick
          - `'disconnected'`: transitioned from connected -> disconnected
        """
        was_connected = self.connected
        if not self.backend.is_open:
            if not self.backend.open():
                if was_connected:
                    self._reset_state()
                    return 'disconnected', None
                return 'idle', None

        try:
            header_bytes = self.backend.read(0, IRSDK_HEADER_SIZE)
            header = parse_header(header_bytes)
        except ValueError:
            self.close()
            return ('disconnected', None) if was_connected else ('idle', None)

        if not header.connected or header.buf_len <= 0 or not header.var_bufs:
            self.close()
            return ('disconnected', None) if was_connected else ('idle', None)

        self.header = header
        self.connected = True

        var_sig = (header.var_header_offset, header.num_vars, header.buf_len)
        if var_sig != self._last_var_signature:
            vh_bytes = self.backend.read(header.var_header_offset, header.num_vars * 144)
            self.var_headers = parse_var_headers(vh_bytes, 0, header.num_vars)
            self._mapper = IracingSampleMapper(self.var_headers)
            self._last_var_signature = var_sig

        if header.session_info_len > 0 and header.session_info_update != self._last_session_info_update:
            raw_yaml = self.backend.read(header.session_info_offset, header.session_info_len)
            self.session_info = extract_session_info(parse_iracing_yaml(raw_yaml))
            self._last_session_info_update = header.session_info_update
            session_key = (
                self.session_info.get('trackId'),
                self.session_info.get('trackConfig'),
                self.session_info.get('iracingSessionId'),
                self.session_info.get('iracingSubSessionId'),
            )
            if self._last_session_key is not None and session_key != self._last_session_key:
                self._projector.reset()
                if self._mapper is not None:
                    self._mapper.reset_dead_reckoning()
                    self._mapper.reset_lap_tracker()
                self._last_tick = -1
            self._last_session_key = session_key

        best_idx = max(range(len(header.var_bufs)), key=lambda idx: header.var_bufs[idx].tick_count)
        best_buf = header.var_bufs[best_idx]
        if not force and best_buf.tick_count <= self._last_tick:
            return 'idle', None

        tick_offset = 48 + best_idx * 16
        snapshot = None
        consistent_tick = None
        for _ in range(3):
            before = _TICK_STRUCT.unpack_from(self.backend.read(tick_offset, 4), 0)[0]
            data = self.backend.read(best_buf.buf_offset, header.buf_len)
            after = _TICK_STRUCT.unpack_from(self.backend.read(tick_offset, 4), 0)[0]
            if before == after:
                snapshot = data
                consistent_tick = before
                break

        if snapshot is None:
            return 'idle', None
        if not force and consistent_tick <= self._last_tick:
            return 'idle', None

        self._last_tick = consistent_tick
        row = self._mapper.map_sample(snapshot, self.session_info, self._projector)
        row['iracingTick'] = consistent_tick
        return 'row', row


class IracingShmSource:
    """Passive background TelemetrySource polling iRacing IRSDK Shared Memory (1 Hz idle -> 60 Hz live)."""

    sim_id = SIM_IRACING

    def __init__(
        self,
        on_row,
        on_disconnect=None,
        on_error=None,
        backend=None,
        idle_poll=1.0,
        active_wait=0.02,
        auto_start_disk_telemetry=True,
        telem_broadcaster=None,
        disk_logging_gate=None,
        capture_context=None,
    ):
        self.on_row = on_row
        self.on_disconnect = on_disconnect
        self.on_error = on_error
        self.reader = IracingShmReader(backend=backend)
        self.idle_poll = max(0.01, float(idle_poll))
        self.active_wait = max(0.002, float(active_wait))
        self.auto_start_disk_telemetry = bool(auto_start_disk_telemetry)
        self._telem_broadcaster = telem_broadcaster or broadcast_telem_command
        self.disk_logging_gate = disk_logging_gate
        self.capture_context = capture_context
        self._disk_lock = threading.RLock()
        self._disk_owner = None
        self._disk_stop_pending = False
        self._disk_driving = False
        self._last_disk_cmd_monotonic = None
        self._last_stop_cmd_monotonic = None
        self._stop = threading.Event()
        self._thread = None
        self.error = None

    def stop_disk_telemetry(self):
        """Ask iRacing to stop writing the current .ibt file."""
        with self._disk_lock:
            if not self.reader.connected:
                return False
            if self._disk_owner is not None:
                self._disk_stop_pending = True
            self._disk_owner = None
            self._last_disk_cmd_monotonic = None
            sent = bool(self._telem_broadcaster(IRSDK_TELEM_CMD_STOP))
            self._last_stop_cmd_monotonic = time.monotonic()
            logging.info('IRSDK disk telemetry stop broadcast (sent=%s)', sent)
            return sent

    def flush_disk_telemetry(self):
        """Ask iRacing to close/flush the current .ibt file and roll to a new one if authorized."""
        with self._disk_lock:
            if not self.reader.connected:
                return False
            if self.disk_logging_gate is not None:
                owner = self.disk_logging_gate()
                if (not owner or self._disk_stop_pending
                        or (owner is not True and (owner != self._disk_owner or not self._disk_driving))):
                    self.stop_disk_telemetry()
                    return False
            sent = bool(self._telem_broadcaster(IRSDK_TELEM_CMD_RESTART))
            logging.info('IRSDK disk telemetry restart/flush broadcast (sent=%s)', sent)
            return sent

    def _update_disk_logging(self, row):
        """Serialize disk commands with the recorder's asynchronous STOP/RESTART."""
        with self._disk_lock:
            active = row.get('isDiskLoggingActive')
            enabled = row.get('isDiskLoggingEnabled')
            self._disk_driving = bool(row.get('active'))
            now = time.monotonic()
            if self.disk_logging_gate is not None:
                owner = self.disk_logging_gate()
                if self._disk_stop_pending and active is False:
                    self._disk_stop_pending = False
                # Center passes (reservation, generation). A new member must never adopt
                # another member's open file, even if no guest tick occurred in between.
                changed = self._disk_owner is not None and owner != self._disk_owner
                unknown = active is True and not self._disk_owner
                if changed or unknown or self._disk_stop_pending or not owner:
                    if changed or active is True:
                        self._disk_stop_pending = True
                    retry_due = self._last_stop_cmd_monotonic is None or now - self._last_stop_cmd_monotonic >= 2.0
                    if changed or (retry_due and (self._disk_stop_pending or enabled is True)):
                        self.stop_disk_telemetry()
                    return
                self._disk_owner = owner
                want_start = (enabled is False) or (self._disk_driving and active is False)
            else:
                want_start = enabled is False or (self._disk_driving and active is False)
            if self.auto_start_disk_telemetry and want_start:
                if self._last_disk_cmd_monotonic is None or now - self._last_disk_cmd_monotonic >= 3.0:
                    sent = bool(self._telem_broadcaster(IRSDK_TELEM_CMD_START))
                    self._last_disk_cmd_monotonic = now
                    logging.info('IRSDK disk telemetry start broadcast (sent=%s)', sent)

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop = threading.Event()
        self.error = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            try:
                # A heartbeat can switch pilots while reading SHM or broadcasting STOP.
                capture = (self.capture_context(),) if self.capture_context is not None else ()
                event, row = self.reader.poll()
                wall = time.monotonic()
            except Exception as exc:
                self.error = str(exc)
                if self.on_error:
                    self.on_error(str(exc))
                self._stop.wait(self.idle_poll)
                continue

            if event == 'row' and row is not None:
                self.error = None
                self._update_disk_logging(row)
                self.on_row(row, wall, *capture)
                self.reader.backend.wait_data(self.active_wait)
            elif event == 'disconnected':
                with self._disk_lock:
                    self._last_disk_cmd_monotonic = None
                    self._last_stop_cmd_monotonic = None
                    self._disk_owner = None
                    self._disk_stop_pending = False
                    self._disk_driving = False
                if self.on_disconnect:
                    self.on_disconnect(wall, *capture)
                self._stop.wait(self.idle_poll)
            else:
                if self.reader.connected:
                    self.reader.backend.wait_data(self.active_wait)
                else:
                    self._stop.wait(self.idle_poll)

    def stop(self):
        self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.5)
        self._thread = None
        if self.disk_logging_gate is not None and (self._disk_owner or self._disk_stop_pending):
            self.stop_disk_telemetry()
        self.reader.close()

    def status(self):
        return dict(
            sim=self.sim_id,
            running=bool(self._thread and self._thread.is_alive()),
            connected=bool(self.reader.connected),
            error=self.error,
        )
