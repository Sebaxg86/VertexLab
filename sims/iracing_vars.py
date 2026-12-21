"""Shared IRSDK binary header/variable decoders and canonical row mapper for SHM & .ibt."""
from dataclasses import dataclass
import math
import struct

from sims.schema import (
    SIM_IRACING,
    TRACK_SURFACE_OFF_TRACK,
    is_finite_number,
    is_valid_lat_lon,
    normalize_iracing_gear,
    normalize_steer_from_rad,
)

IRSDK_STATUS_CONNECTED = 1
IRSDK_MAX_BUFS = 4

# irsdk_header (112 bytes): 10 ints + pad1[2] (48B) + varBuf[4] (4 * 16B = 64B)
IRSDK_HEADER_BASE_STRUCT = struct.Struct('<12i')
IRSDK_VARBUF_STRUCT = struct.Struct('<4i')
IRSDK_HEADER_SIZE = 112

# irsdk_diskSubHeader (32 bytes at offset 112 inside .ibt files)
IRSDK_DISK_SUBHEADER_OFFSET = 112
IRSDK_DISK_SUBHEADER_STRUCT = struct.Struct('<qddii')
IRSDK_DISK_SUBHEADER_SIZE = 32

# irsdk_varHeader (144 bytes per telemetry variable)
IRSDK_VARHEADER_STRUCT = struct.Struct('<iii?3x32s64s32s')
IRSDK_VARHEADER_SIZE = 144

# irsdk_VarType enum -> (struct format char, element size in bytes)
VAR_TYPE_CHAR = 0
VAR_TYPE_BOOL = 1
VAR_TYPE_INT = 2
VAR_TYPE_BITFIELD = 3
VAR_TYPE_FLOAT = 4
VAR_TYPE_DOUBLE = 5

VAR_TYPE_SPECS = {
    VAR_TYPE_CHAR: ('c', 1),
    VAR_TYPE_BOOL: ('?', 1),
    VAR_TYPE_INT: ('i', 4),
    VAR_TYPE_BITFIELD: ('I', 4),
    VAR_TYPE_FLOAT: ('f', 4),
    VAR_TYPE_DOUBLE: ('d', 8),
}


def _decode_cstr(raw):
    nul = raw.find(b'\x00')
    if nul >= 0:
        raw = raw[:nul]
    return raw.decode('cp1252', errors='replace')


@dataclass(frozen=True)
class VarBuf:
    tick_count: int
    buf_offset: int


@dataclass(frozen=True)
class IracingHeader:
    ver: int
    status: int
    tick_rate: int
    session_info_update: int
    session_info_len: int
    session_info_offset: int
    num_vars: int
    var_header_offset: int
    num_buf: int
    buf_len: int
    var_bufs: tuple

    @property
    def connected(self):
        return bool(self.status & IRSDK_STATUS_CONNECTED)


@dataclass(frozen=True)
class IracingDiskSubHeader:
    session_start_date: int
    session_start_time: float
    session_end_time: float
    session_lap_count: int
    session_record_count: int


class VarHeader:
    __slots__ = ('var_type', 'offset', 'count', 'count_as_time', 'name', 'desc', 'unit', '_struct', 'byte_size')

    def __init__(self, var_type, offset, count, count_as_time, name, desc, unit):
        if var_type not in VAR_TYPE_SPECS:
            raise ValueError(f'Tipo de variable IRSDK desconocido: {var_type}')
        if count < 1 or offset < 0:
            raise ValueError(f'Variable IRSDK inválida: {name}')
        fmt_char, elem_size = VAR_TYPE_SPECS[var_type]
        self.var_type = var_type
        self.offset = offset
        self.count = count
        self.count_as_time = bool(count_as_time)
        self.name = name
        self.desc = desc
        self.unit = unit
        self.byte_size = elem_size * count
        if var_type == VAR_TYPE_CHAR and count > 1:
            self._struct = struct.Struct(f'<{count}s')
        else:
            self._struct = struct.Struct(f'<{count}{fmt_char}')

    def unpack(self, row_bytes):
        if self.offset + self.byte_size > len(row_bytes):
            return None
        if self.var_type == VAR_TYPE_CHAR and self.count > 1:
            return _decode_cstr(self._struct.unpack_from(row_bytes, self.offset)[0])
        values = self._struct.unpack_from(row_bytes, self.offset)
        if self.count == 1:
            value = values[0]
            return value.decode('cp1252', errors='replace') if self.var_type == VAR_TYPE_CHAR else value
        return values


def parse_header(buffer):
    if len(buffer) < IRSDK_HEADER_SIZE:
        raise ValueError(f'Cabecera IRSDK incompleta ({len(buffer)} bytes)')
    fields = IRSDK_HEADER_BASE_STRUCT.unpack_from(buffer, 0)
    ver, status, tick_rate, si_update, si_len, si_offset, num_vars, vh_offset, num_buf, buf_len = fields[:10]
    buf_count = max(0, min(IRSDK_MAX_BUFS, num_buf))
    var_bufs = []
    for index in range(buf_count):
        tick_count, buf_offset, _, _ = IRSDK_VARBUF_STRUCT.unpack_from(buffer, 48 + index * 16)
        var_bufs.append(VarBuf(tick_count=tick_count, buf_offset=buf_offset))
    return IracingHeader(
        ver=ver,
        status=status,
        tick_rate=tick_rate,
        session_info_update=si_update,
        session_info_len=si_len,
        session_info_offset=si_offset,
        num_vars=num_vars,
        var_header_offset=vh_offset,
        num_buf=num_buf,
        buf_len=buf_len,
        var_bufs=tuple(var_bufs),
    )


def parse_disk_subheader(buffer, offset=IRSDK_DISK_SUBHEADER_OFFSET):
    if len(buffer) < offset + IRSDK_DISK_SUBHEADER_SIZE:
        raise ValueError('Subcabecera .ibt incompleta')
    start_date, start_time, end_time, lap_count, record_count = IRSDK_DISK_SUBHEADER_STRUCT.unpack_from(buffer, offset)
    return IracingDiskSubHeader(
        session_start_date=start_date,
        session_start_time=start_time,
        session_end_time=end_time,
        session_lap_count=lap_count,
        session_record_count=record_count,
    )


def parse_var_headers(buffer, offset, num_vars):
    if offset < 0 or num_vars < 0 or offset + num_vars * IRSDK_VARHEADER_SIZE > len(buffer):
        raise ValueError('Tabla de variables IRSDK fuera de rango')
    variables = {}
    for index in range(num_vars):
        pos = offset + index * IRSDK_VARHEADER_SIZE
        var_type, var_offset, count, count_as_time, name_raw, desc_raw, unit_raw = IRSDK_VARHEADER_STRUCT.unpack_from(
            buffer, pos
        )
        name = _decode_cstr(name_raw)
        if not name or var_type not in VAR_TYPE_SPECS or count < 1 or var_offset < 0:
            continue
        variables[name] = VarHeader(
            var_type=var_type,
            offset=var_offset,
            count=count,
            count_as_time=count_as_time,
            name=name,
            desc=_decode_cstr(desc_raw),
            unit=_decode_cstr(unit_raw),
        )
    return variables


def _finite_float(value, default=None):
    if is_finite_number(value):
        return float(value)
    return default


def _clamp(value, low, high):
    return max(low, min(high, value))


# Static session-level keys stripped from individual .jsonl rows to keep storage compact (~70% smaller).
_SESSION_CONSTANT_ROW_KEYS = frozenset({
    'carId',
    'carName',
    'carClass',
    'carPI',
    'trackId',
    'trackName',
    'trackConfig',
    'trackLengthM',
    'sessionType',
    'iracingSessionId',
    'iracingSubSessionId',
    'sectors',
    'shiftLights',
    'originLatLon',
    'isDiskLoggingEnabled',
    'isDiskLoggingActive',
})


_ROW_FLOAT_DECIMALS = {
    't': 4,
    'wall': 4,
    'videoTime': 4,
    'raceTime': 4,
    'lapTime': 4,
    'lapCurrentTimeRaw': 4,
    'lapLastTimeRaw': 4,
    'lapDistPct': 4,
    'steer': 4,
    'steeringWheelAngle': 4,
    'steeringWheelAngleMax': 4,
    'shiftIndicatorPct': 4,
    'x': 3,
    'y': 3,
    'z': 3,
    'speed': 3,
    'distance': 3,
    'lapDist': 3,
    'accelX': 3,
    'accelY': 3,
    'accelZ': 3,
    'rpm': 1,
    'throttle': 1,
    'brake': 1,
    'clutch': 1,
    'lat': 6,
    'lon': 6,
}


def compact_iracing_row(row):
    """Return a storage-compact copy of an iRacing row without duplicating static session metadata."""
    out = {}
    for key, value in row.items():
        if key in _SESSION_CONSTANT_ROW_KEYS:
            continue
        if key in ('tireSlipCombined', 'tireSlipRatio', 'suspension') and isinstance(value, list) and all(v is None for v in value):
            continue
        decimals = _ROW_FLOAT_DECIMALS.get(key)
        if decimals is not None and isinstance(value, float) and math.isfinite(value):
            out[key] = round(value, decimals)
        else:
            out[key] = value
    return out


class IracingSampleMapper:
    """Fast reusable mapper from raw IRSDK sample bytes to canonical VertexLab rows."""

    _NAMES = (
        'SessionTime', 'SessionNum', 'Lap', 'LapCompleted',
        'LapCurrentLapTime', 'LapLastLapTime', 'LapBestLapTime', 'LapDist', 'LapDistPct',
        'Speed', 'VelocityX', 'VelocityY', 'Yaw', 'YawNorth', 'YawRate',
        'RPM', 'ShiftIndicatorPct', 'Gear', 'Throttle', 'Brake', 'BrakeABSactive', 'Clutch',
        'SteeringWheelAngle', 'SteeringWheelAngleMax',
        'Lat', 'Lon', 'Alt', 'LatAccel', 'LongAccel', 'VertAccel',
        'LFspeed', 'RFspeed', 'LRspeed', 'RRspeed',
        'LFshockDefl', 'RFshockDefl', 'LRshockDefl', 'RRshockDefl',
        'LFtempCM', 'RFtempCM', 'LRtempCM', 'RRtempCM',
        'LFtempCL', 'LFtempCR', 'RFtempCL', 'RFtempCR', 'LRtempCL', 'LRtempCR', 'RRtempCL', 'RRtempCR',
        'LFtempM', 'RFtempM', 'LRtempM', 'RRtempM',
        'LFtempL', 'LFtempR', 'RFtempL', 'RFtempR', 'LRtempL', 'LRtempR', 'RRtempL', 'RRtempR',
        'PlayerTrackSurface', 'PlayerCarPosition', 'SessionFlags',
        'PlayerCarMyIncidentCount', 'PlayerCarTeamIncidentCount',
        'IsOnTrack', 'IsOnTrackCar', 'IsReplayPlaying', 'OnPitRoad',
        'IsDiskLoggingEnabled', 'IsDiskLoggingActive',
    )

    def __init__(self, var_headers):
        self.vars = {name: var_headers[name] for name in self._NAMES if name in var_headers}
        self._last_lap = None
        self._lap_start_st = None
        self._dr_x = 0.0
        self._dr_z = 0.0
        self._dr_has_pos = False
        self._dr_last_st = None
        self._dr_last_lap = None
        self._dr_last_dist = None

    def reset_lap_tracker(self):
        self._last_lap = None
        self._lap_start_st = None

    def reset_dead_reckoning(self):
        self._dr_x = 0.0
        self._dr_z = 0.0
        self._dr_has_pos = False
        self._dr_last_st = None
        self._dr_last_lap = None
        self._dr_last_dist = None

    def _read(self, row_bytes, name):
        header = self.vars.get(name)
        return header.unpack(row_bytes) if header is not None else None

    def _tire_temp(self, row_bytes, *keys):
        for key in keys:
            val = _finite_float(self._read(row_bytes, key))
            if val is not None and -40.0 < val < 300.0 and abs(val) > 1e-6:
                return round(val, 2)
        return None

    def _clean_lap_time(self, raw_lap_time, lap, session_time, lap_dist_pct):
        # iRacing updates `Lap` at S/F crossing ~0.25s before resetting `LapCurrentLapTime`.
        # When `Lap` increments near S/F, replace stale previous-lap clock values with elapsed SessionTime.
        if self._last_lap is None or lap != self._last_lap or (
            self._lap_start_st is not None and session_time + 1.0 < self._lap_start_st
        ):
            if self._last_lap is not None and lap > self._last_lap and (lap_dist_pct is None or lap_dist_pct < 0.1):
                self._lap_start_st = session_time
            else:
                self._lap_start_st = None
            self._last_lap = lap

        cleaned = max(0.0, raw_lap_time) if raw_lap_time is not None else 0.0
        if self._lap_start_st is not None:
            elapsed = max(0.0, session_time - self._lap_start_st)
            if cleaned > elapsed + 1.0:
                return round(elapsed, 6)
            # Once iRacing's own LapCurrentLapTime resets and agrees, hand back to it.
            self._lap_start_st = None
        return cleaned

    def map_sample(self, row_bytes, session_info, projector):
        session_info = session_info or {}
        session_time = _finite_float(self._read(row_bytes, 'SessionTime'), 0.0)
        session_time = max(0.0, session_time)
        session_num = self._read(row_bytes, 'SessionNum')
        if isinstance(session_num, bool) or not isinstance(session_num, int):
            session_num = 0

        raw_lap = self._read(row_bytes, 'Lap')
        lap = max(0, int(raw_lap)) if isinstance(raw_lap, int) and not isinstance(raw_lap, bool) else 0

        lap_dist = _finite_float(self._read(row_bytes, 'LapDist'))
        lap_dist_pct = _finite_float(self._read(row_bytes, 'LapDistPct'))
        if lap_dist_pct is not None:
            lap_dist_pct = _clamp(lap_dist_pct, 0.0, 1.0)

        raw_lap_time = _finite_float(self._read(row_bytes, 'LapCurrentLapTime'))
        lap_time = self._clean_lap_time(raw_lap_time, lap, session_time, lap_dist_pct)

        raw_surface = self._read(row_bytes, 'PlayerTrackSurface')
        track_surface = int(raw_surface) if isinstance(raw_surface, int) and not isinstance(raw_surface, bool) else None
        off_track = track_surface == TRACK_SURFACE_OFF_TRACK if track_surface is not None else False

        is_replay = bool(self._read(row_bytes, 'IsReplayPlaying') or False)
        is_on_track_val = self._read(row_bytes, 'IsOnTrack')
        if is_on_track_val is None:
            is_on_track_val = self._read(row_bytes, 'IsOnTrackCar')
        if is_on_track_val is None:
            is_on_track_val = (track_surface is not None and track_surface >= 0)
        # Filter 1-tick NotInWorld (-1) glitches iRacing emits during tow/reset transitions.
        in_world = track_surface is None or track_surface >= 0
        active = bool(is_on_track_val) and not is_replay and in_world
        on_pit_road = bool(self._read(row_bytes, 'OnPitRoad') or False)

        speed_ms = _finite_float(self._read(row_bytes, 'Speed'), 0.0)
        speed_kmh = max(0.0, speed_ms * 3.6)
        vx = _finite_float(self._read(row_bytes, 'VelocityX'))
        vy = _finite_float(self._read(row_bytes, 'VelocityY'))

        lat = _finite_float(self._read(row_bytes, 'Lat'))
        lon = _finite_float(self._read(row_bytes, 'Lon'))
        alt = _finite_float(self._read(row_bytes, 'Alt'), 0.0)
        if is_valid_lat_lon(lat, lon):
            x, z = projector.project(lat, lon)
            self._dr_x, self._dr_z = x, z
            self._dr_has_pos = True
            if active:
                self._dr_last_st = session_time
                self._dr_last_lap = lap
                self._dr_last_dist = lap_dist
            else:
                self._dr_last_st = None
                self._dr_last_lap = None
                self._dr_last_dist = None
        else:
            lat, lon = None, None
            yaw = _finite_float(self._read(row_bytes, 'Yaw'))
            if yaw is None:
                yaw = _finite_float(self._read(row_bytes, 'YawNorth'))
            if yaw is not None and (vx is not None or speed_ms > 0.0):
                if active:
                    teleported = (
                        lap_dist is not None
                        and self._dr_last_dist is not None
                        and self._dr_last_lap == lap
                        and (self._dr_last_dist - lap_dist) > 150.0
                    )
                    if self._dr_last_st is not None and not teleported:
                        dt = session_time - self._dr_last_st
                        if 0.0 < dt <= 0.5:
                            v_fwd = vx if vx is not None else speed_ms
                            v_lat = vy if vy is not None else 0.0
                            self._dr_x += (v_fwd * math.cos(yaw) - v_lat * math.sin(yaw)) * dt
                            self._dr_z += (v_fwd * math.sin(yaw) + v_lat * math.cos(yaw)) * dt
                    self._dr_last_st = session_time
                    self._dr_last_lap = lap
                    self._dr_last_dist = lap_dist
                    self._dr_has_pos = True
                else:
                    self._dr_last_st = None
                    self._dr_last_lap = None
                    self._dr_last_dist = None
                x, z = round(self._dr_x, 3), round(self._dr_z, 3)
            elif self._dr_has_pos:
                # Hold last known GPS/dead-reckoned position on brief dropout instead of teleporting to (0, 0).
                x, z = round(self._dr_x, 3), round(self._dr_z, 3)
            else:
                x, z = 0.0, 0.0

        rpm = _finite_float(self._read(row_bytes, 'RPM'), 0.0)
        rpm = max(0.0, rpm)
        engine_max_rpm = _finite_float(session_info.get('engineMaxRpm'), 0.0)
        raw_shift_pct = _finite_float(self._read(row_bytes, 'ShiftIndicatorPct'))
        shift_indicator_pct = round(_clamp(raw_shift_pct, 0.0, 1.0), 4) if raw_shift_pct is not None else None

        raw_gear = self._read(row_bytes, 'Gear')
        if not isinstance(raw_gear, int) or isinstance(raw_gear, bool):
            raw_gear = None
        gear = normalize_iracing_gear(raw_gear)

        throttle_raw = _finite_float(self._read(row_bytes, 'Throttle'), 0.0)
        brake_raw = _finite_float(self._read(row_bytes, 'Brake'), 0.0)
        clutch_raw = _finite_float(self._read(row_bytes, 'Clutch'))
        abs_raw = self._read(row_bytes, 'BrakeABSactive')
        throttle = _clamp(throttle_raw * 100.0, 0.0, 100.0)
        brake = _clamp(brake_raw * 100.0, 0.0, 100.0)
        clutch = _clamp((1.0 - clutch_raw) * 100.0, 0.0, 100.0) if clutch_raw is not None else None
        abs_active = bool(abs_raw) if abs_raw is not None else None

        steer_rad = _finite_float(self._read(row_bytes, 'SteeringWheelAngle'))
        steer_max_rad = _finite_float(self._read(row_bytes, 'SteeringWheelAngleMax'))
        steer = normalize_steer_from_rad(steer_rad, steer_max_rad)

        # iRacing LatAccel is +left; VertexLab inertia convention uses accelX +right, accelZ +forward.
        lat_accel = _finite_float(self._read(row_bytes, 'LatAccel'))
        vert_accel = _finite_float(self._read(row_bytes, 'VertAccel'))
        long_accel = _finite_float(self._read(row_bytes, 'LongAccel'))
        accel_x = -lat_accel if lat_accel is not None else None
        accel_y = vert_accel
        accel_z = long_accel

        # Prefer 60 Hz dynamic surface temp (M/L/R, live in .ibt); fall back to carcass temp (CM/CL/CR).
        tire_temps = [
            self._tire_temp(row_bytes, 'LFtempM', 'LFtempL', 'LFtempR', 'LFtempCM', 'LFtempCL', 'LFtempCR'),
            self._tire_temp(row_bytes, 'RFtempM', 'RFtempL', 'RFtempR', 'RFtempCM', 'RFtempCL', 'RFtempCR'),
            self._tire_temp(row_bytes, 'LRtempM', 'LRtempL', 'LRtempR', 'LRtempCM', 'LRtempCL', 'LRtempCR'),
            self._tire_temp(row_bytes, 'RRtempM', 'RRtempL', 'RRtempR', 'RRtempCM', 'RRtempCL', 'RRtempCR'),
        ]

        # Real 60 Hz per-wheel slip from LFspeed..RRspeed + body lateral slip from VelocityY/VelocityX;
        # falls back to vehicle-dynamics slip estimator when wheel speeds are omitted (e.g. live SHM).
        wheel_speeds = [
            _finite_float(self._read(row_bytes, name))
            for name in ('LFspeed', 'RFspeed', 'LRspeed', 'RRspeed')
        ]
        v_ref = abs(vx) if vx is not None else speed_ms
        has_wheel_speeds = all(w is not None for w in wheel_speeds) and (
            any(abs(w) > 1e-4 for w in wheel_speeds) or v_ref < 1.5
        )
        if has_wheel_speeds:
            if v_ref < 1.5 and max(abs(w) for w in wheel_speeds) < 1.5:
                tire_slip_ratio = [0.0, 0.0, 0.0, 0.0]
                tire_slip_combined = [0.0, 0.0, 0.0, 0.0]
            else:
                beta = math.atan2(vy, max(abs(vx), 2.0)) if (vx is not None and vy is not None and v_ref >= 3.0) else 0.0
                tire_slip_ratio = []
                tire_slip_combined = []
                for w in wheel_speeds:
                    denom = max(v_ref, abs(w), 2.0)
                    sr = (w - v_ref) / denom
                    tire_slip_ratio.append(round(sr, 4))
                    # Normalize to VertexLab grip-limit scale (~1.0 = limit: 12% long. slip or ~8 deg slip angle).
                    combined = math.hypot(sr / 0.12, beta / 0.14)
                    tire_slip_combined.append(round(min(combined, 5.0), 3))
        elif any(val is not None for val in (vx, vy, lat_accel, long_accel)):
            tire_slip_ratio = [None, None, None, None]
            if v_ref < 1.5:
                tire_slip_combined = [0.0, 0.0, 0.0, 0.0]
            else:
                yaw_r = _finite_float(self._read(row_bytes, 'YawRate'), 0.0)
                v_x_safe = max(v_ref, 3.0)
                vy_val = vy if vy is not None else 0.0
                delta = (steer_rad / 14.0) if steer_rad is not None else 0.0
                alpha_f = abs(math.atan2(vy_val + yaw_r * 1.35, v_x_safe) - delta)
                alpha_r = abs(math.atan2(vy_val - yaw_r * 1.35, v_x_safe))
                g_lat = abs(lat_accel) / 9.80665 if lat_accel is not None else 0.0
                g_long = (long_accel / 9.80665) if long_accel is not None else 0.0
                lat_bias = _clamp((-(lat_accel or 0.0) / 9.80665) * 0.18, -0.25, 0.25)
                front_base = max(alpha_f / 0.14, math.hypot(g_lat / 1.45, max(0.0, -g_long) / 1.45))
                rear_base = max(alpha_r / 0.14, math.hypot(g_lat / 1.45, max(0.0, g_long) / 1.15))
                if abs_active:
                    front_base = max(front_base, 1.15)
                tire_slip_combined = [
                    round(_clamp(v, 0.0, 5.0), 3)
                    for v in (
                        front_base * (1.0 - lat_bias),
                        front_base * (1.0 + lat_bias),
                        rear_base * (1.0 - lat_bias),
                        rear_base * (1.0 + lat_bias),
                    )
                ]
        else:
            tire_slip_ratio = [None, None, None, None]
            tire_slip_combined = [None, None, None, None]

        shocks = [
            _finite_float(self._read(row_bytes, name))
            for name in ('LFshockDefl', 'RFshockDefl', 'LRshockDefl', 'RRshockDefl')
        ]
        suspension = [round(s, 5) if s is not None else None for s in shocks]

        raw_lap_completed = self._read(row_bytes, 'LapCompleted')
        lap_completed = (
            int(raw_lap_completed)
            if isinstance(raw_lap_completed, int) and not isinstance(raw_lap_completed, bool)
            else None
        )
        raw_session_flags = self._read(row_bytes, 'SessionFlags')
        session_flags = (
            int(raw_session_flags)
            if isinstance(raw_session_flags, int) and not isinstance(raw_session_flags, bool)
            else None
        )
        raw_last_lt = _finite_float(self._read(row_bytes, 'LapLastLapTime'))
        lap_last_time = round(raw_last_lt, 6) if (raw_last_lt is not None and raw_last_lt > 0) else None
        lap_current_time_raw = round(raw_lap_time, 4) if raw_lap_time is not None else None
        lap_last_time_raw = round(raw_last_lt, 4) if raw_last_lt is not None else None

        raw_pos = self._read(row_bytes, 'PlayerCarPosition')
        race_position = max(0, int(raw_pos)) if isinstance(raw_pos, int) and not isinstance(raw_pos, bool) else 0

        inc_my = self._read(row_bytes, 'PlayerCarMyIncidentCount')
        inc_team = self._read(row_bytes, 'PlayerCarTeamIncidentCount')
        incidents = (
            int(inc_my) if isinstance(inc_my, int) and not isinstance(inc_my, bool) and inc_my >= 0
            else (int(inc_team) if isinstance(inc_team, int) and not isinstance(inc_team, bool) and inc_team >= 0 else None)
        )

        raw_disk_en = self._read(row_bytes, 'IsDiskLoggingEnabled')
        raw_disk_act = self._read(row_bytes, 'IsDiskLoggingActive')
        disk_logging_enabled = bool(raw_disk_en) if raw_disk_en is not None else None
        disk_logging_active = bool(raw_disk_act) if raw_disk_act is not None else None

        sessions_map = session_info.get('sessions') or {}
        current_sub = sessions_map.get(session_num) or {}
        session_type = current_sub.get('type') or current_sub.get('name')

        distance = lap_dist if lap_dist is not None and lap_dist >= 0 else 0.0

        row = {
            'sim': SIM_IRACING,
            'active': active,
            'isReplay': is_replay,
            'onPitRoad': on_pit_road,
            'timestamp': int(round(session_time * 1000.0)),
            'x': x,
            'y': alt,
            'z': z,
            'lat': lat,
            'lon': lon,
            'speed': speed_kmh,
            'distance': distance,
            'lapDist': lap_dist,
            'lapDistPct': lap_dist_pct,
            'lapTime': lap_time,
            'raceTime': session_time,
            'lap': lap,
            'racePosition': race_position,
            'carOrdinal': 0,
            'carId': session_info.get('carId'),
            'carName': session_info.get('carName'),
            'carClass': None,
            'carPI': None,
            'trackId': session_info.get('trackId'),
            'trackName': session_info.get('trackName'),
            'trackConfig': session_info.get('trackConfig'),
            'trackLengthM': session_info.get('trackLengthM'),
            'sessionNum': session_num,
            'sessionType': session_type,
            'iracingSessionId': session_info.get('iracingSessionId'),
            'iracingSubSessionId': session_info.get('iracingSubSessionId'),
            'sectors': session_info.get('sectors') or [],
            'shiftLights': session_info.get('shiftLights'),
            'rpm': rpm,
            'engineMaxRpm': engine_max_rpm,
            'shiftIndicatorPct': shift_indicator_pct,
            'gear': gear,
            'gearRaw': raw_gear,
            'steer': steer,
            'steeringWheelAngle': steer_rad,
            'steeringWheelAngleMax': steer_max_rad,
            'accelX': accel_x,
            'accelY': accel_y,
            'accelZ': accel_z,
            'tireTempsC': tire_temps,
            'tireSlipCombined': tire_slip_combined,
            'tireSlipRatio': tire_slip_ratio,
            'suspension': suspension,
            'throttle': throttle,
            'brake': brake,
            'clutch': clutch,
            'trackSurface': track_surface,
            'offTrack': off_track,
            'incidents': incidents,
            'originLatLon': projector.origin,
            'isDiskLoggingEnabled': disk_logging_enabled,
            'isDiskLoggingActive': disk_logging_active,
        }
        if abs_active is not None:
            row['absActive'] = abs_active
        if lap_last_time is not None:
            row['lapLastTime'] = lap_last_time
        if lap_completed is not None:
            row['lapCompleted'] = lap_completed
        if lap_current_time_raw is not None:
            row['lapCurrentTimeRaw'] = lap_current_time_raw
        if lap_last_time_raw is not None:
            row['lapLastTimeRaw'] = lap_last_time_raw
        if session_flags is not None:
            row['sessionFlags'] = session_flags
        return row
