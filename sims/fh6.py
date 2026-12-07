"""Forza Horizon 6 adapter and UDP telemetry source."""
import os
import socket
import threading
import time

from sims.schema import SIM_FH6
from telemetry import decode as decode_fh6


class FH6Adapter:
    """Session lifecycle and metadata rules for Forza Horizon 6 Data Out."""

    sim_id = SIM_FH6
    end_confirm_seconds = 1.5
    end_reason = 'returned-to-free-roam'
    pause_after = None

    def __init__(self, car_name_fn=None):
        self._car_name_fn = car_name_fn

    def _car_name(self, ordinal):
        if self._car_name_fn is not None:
            return self._car_name_fn(ordinal)
        from recorder import car_name
        return car_name(ordinal)

    def is_in_event(self, row, manual=False):
        return bool(row.get('active')) and (
            manual or (row.get('racePosition') or 0) > 0 or (row.get('lapTime') or 0) > 0
        )

    def should_confirm_end(self, row):
        # Inactive packets are also sent by some pause states. Only active
        # free-roam with both event signals cleared confirms departure.
        return bool(row.get('active'))

    def should_split(self, previous, row, meta):
        fresh_clock = (row.get('raceTime') or 0) < 2 and (previous.get('raceTime') or 0) > 5
        different_car = (
            bool(row.get('carOrdinal'))
            and bool(meta.get('carOrdinal'))
            and row['carOrdinal'] != meta['carOrdinal']
        )
        return fresh_clock or different_car

    def initial_metadata(self, row=None):
        row = row or {}
        ordinal = row.get('carOrdinal', 0) or 0
        return dict(
            sim=SIM_FH6,
            carOrdinal=ordinal,
            carClass=row.get('carClass'),
            carPI=row.get('carPI'),
            telemetrySource='udp',
        )

    def update_metadata(self, meta, row):
        if not meta.get('carOrdinal') and row.get('carOrdinal'):
            meta.update(
                carOrdinal=row['carOrdinal'],
                carClass=row.get('carClass'),
                carPI=row.get('carPI'),
            )
            if meta.get('automatic'):
                meta['name'] = self._car_name(row['carOrdinal'])
            return True
        return False

    def default_session_name(self, meta):
        return self._car_name(meta.get('carOrdinal', 0))


class FH6UdpSource:
    """UDP Data Out listener for Forza Horizon 6."""

    sim_id = SIM_FH6

    def __init__(self, on_row, on_invalid=None, on_error=None, host='127.0.0.1', port=5301):
        self.on_row = on_row
        self.on_invalid = on_invalid
        self.on_error = on_error
        self.host = host
        self.port = port
        self.sock = None
        self._stop = threading.Event()
        self._thread = None
        self.error = None

    def bind(self, host=None, port=None):
        host = self.host if host is None else host
        port = self.port if port is None else int(port)
        if self.sock and self.host == host and self.port == port and self._thread and self._thread.is_alive():
            return
        candidate = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            if os.name == 'nt':
                candidate.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            candidate.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
            candidate.bind((host, port))
            candidate.settimeout(0.2)
        except OSError as exc:
            candidate.close()
            self.error = str(exc)
            raise
        self.stop()
        self.sock = candidate
        self.host = host
        self.port = port
        self.error = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(candidate, self._stop), daemon=True)
        self._thread.start()

    def start(self):
        self.bind(self.host, self.port)

    def _run(self, sock, stopped):
        while not stopped.is_set():
            try:
                raw, _ = sock.recvfrom(65535)
                wall = time.monotonic()
                try:
                    row = decode_fh6(raw)
                except ValueError:
                    if self.on_invalid:
                        self.on_invalid()
                    continue
                self.on_row(row, wall)
            except socket.timeout:
                continue
            except OSError as exc:
                if not stopped.is_set():
                    self.error = str(exc)
                    if self.on_error:
                        self.on_error(str(exc))
                break

    def stop(self):
        self._stop.set()
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=1.0)
        self.sock = None
        self._thread = None

    def status(self):
        return dict(
            sim=self.sim_id,
            host=self.host,
            port=self.port,
            running=bool(self._thread and self._thread.is_alive()),
            error=self.error,
        )
