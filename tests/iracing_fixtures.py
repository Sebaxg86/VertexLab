"""Synthetic IRSDK binary builders (.ibt and Shared Memory) for deterministic tests."""
import math
import struct

from sims.iracing_vars import (
    IRSDK_DISK_SUBHEADER_OFFSET,
    IRSDK_DISK_SUBHEADER_SIZE,
    IRSDK_DISK_SUBHEADER_STRUCT,
    IRSDK_HEADER_BASE_STRUCT,
    IRSDK_HEADER_SIZE,
    IRSDK_STATUS_CONNECTED,
    IRSDK_VARBUF_STRUCT,
    IRSDK_VARHEADER_SIZE,
    IRSDK_VARHEADER_STRUCT,
    VAR_TYPE_BOOL,
    VAR_TYPE_DOUBLE,
    VAR_TYPE_FLOAT,
    VAR_TYPE_INT,
    VAR_TYPE_SPECS,
)

DEFAULT_YAML = """---
WeekendInfo:
 TrackName: spa up
 TrackID: 163
 TrackLength: 6.93 km
 TrackDisplayName: Circuit de Spa-Francorchamps
 TrackDisplayShortName: Spa
 TrackConfigName: Grand Prix Pits
 TrackCity: Francorchamps
 TrackCountry: Belgium
 SessionID: 123456
 SubSessionID: 654321
 SimMode: full
SessionInfo:
 Sessions:
 - SessionNum: 0
   SessionLaps: unlimited
   SessionTime: 1800.0000 sec
   SessionType: Practice
   SessionName: PRACTICE
 - SessionNum: 1
   SessionLaps: 2
   SessionTime: 480.0000 sec
   SessionType: Lone Qualify
   SessionName: QUALIFY
 - SessionNum: 2
   SessionLaps: 15
   SessionTime: unlimited
   SessionType: Race
   SessionName: RACE
SplitTimeInfo:
 Sectors:
 - SectorNum: 0
   SectorStartPct: 0.000000
 - SectorNum: 1
   SectorStartPct: 0.312500
 - SectorNum: 2
   SectorStartPct: 0.678900
DriverInfo:
 DriverCarIdx: 3
 DriverUserID: 99999
 DriverCarRedLine: 9250.000
 DriverCarSLFirstRPM: 7500.000
 DriverCarSLShiftRPM: 8700.000
 DriverCarSLLastRPM: 8950.000
 DriverCarSLBlinkRPM: 9150.000
 Drivers:
 - CarIdx: 0
   UserName: Pace Car
   CarScreenName: Safety Car
   CarID: 12
 - CarIdx: 3
   UserName: Luis: Coach Torreón
   CarNumber: "024"
   CarID: 169
   CarScreenName: Porsche 911 GT3 R (992)
   CarScreenNameShort: Porsche 911 GT3 R
   CarClassID: 4011
   CarClassShortName: GT3
...
"""

# (name, var_type, count, count_as_time, unit, desc)
STANDARD_VARS = (
    ('SessionTime', VAR_TYPE_DOUBLE, 1, False, 's', 'Seconds since session start'),
    ('SessionNum', VAR_TYPE_INT, 1, False, '', 'Session number'),
    ('SessionFlags', VAR_TYPE_INT, 1, False, '', 'Session flags bitfield'),
    ('Lap', VAR_TYPE_INT, 1, False, '', 'Laps started count'),
    ('LapCompleted', VAR_TYPE_INT, 1, False, '', 'Laps completed count'),
    ('LapCurrentLapTime', VAR_TYPE_FLOAT, 1, False, 's', 'Estimate of players current lap time'),
    ('LapLastLapTime', VAR_TYPE_FLOAT, 1, False, 's', 'Players last lap time'),
    ('LapDist', VAR_TYPE_FLOAT, 1, False, 'm', 'Meters traveled from S/F this lap'),
    ('LapDistPct', VAR_TYPE_FLOAT, 1, False, '%', 'Percentage distance around lap'),
    ('Speed', VAR_TYPE_FLOAT, 1, False, 'm/s', 'GPS vehicle speed'),
    ('VelocityX', VAR_TYPE_FLOAT, 1, False, 'm/s', 'X velocity'),
    ('VelocityY', VAR_TYPE_FLOAT, 1, False, 'm/s', 'Y velocity'),
    ('Yaw', VAR_TYPE_FLOAT, 1, False, 'rad', 'Yaw orientation'),
    ('YawRate', VAR_TYPE_FLOAT, 1, False, 'rad/s', 'Yaw rate'),
    ('RPM', VAR_TYPE_FLOAT, 1, False, 'revs/min', 'Engine rpm'),
    ('ShiftIndicatorPct', VAR_TYPE_FLOAT, 1, False, '%', 'DEPRECATED: Shift light percentage 0..1'),
    ('Gear', VAR_TYPE_INT, 1, False, '', '-1=reverse 0=neutral 1..n=current gear'),
    ('Throttle', VAR_TYPE_FLOAT, 1, False, '%', '0=off throttle to 1=full throttle'),
    ('Brake', VAR_TYPE_FLOAT, 1, False, '%', '0=brake released to 1=max pedal force'),
    ('BrakeABSactive', VAR_TYPE_BOOL, 1, False, '', 'true if abs is currently reducing brake force pressure'),
    ('Clutch', VAR_TYPE_FLOAT, 1, False, '%', '0=disengaged to 1=fully engaged'),
    ('SteeringWheelAngle', VAR_TYPE_FLOAT, 1, False, 'rad', 'Steering wheel angle'),
    ('SteeringWheelAngleMax', VAR_TYPE_FLOAT, 1, False, 'rad', 'Steering wheel max angle'),
    ('Lat', VAR_TYPE_DOUBLE, 1, False, 'deg', 'Latitude in decimal degrees'),
    ('Lon', VAR_TYPE_DOUBLE, 1, False, 'deg', 'Longitude in decimal degrees'),
    ('Alt', VAR_TYPE_FLOAT, 1, False, 'm', 'Altitude in meters'),
    ('LatAccel', VAR_TYPE_FLOAT, 1, False, 'm/s^2', 'Lateral acceleration'),
    ('LongAccel', VAR_TYPE_FLOAT, 1, False, 'm/s^2', 'Longitudinal acceleration'),
    ('VertAccel', VAR_TYPE_FLOAT, 1, False, 'm/s^2', 'Vertical acceleration'),
    ('LFspeed', VAR_TYPE_FLOAT, 1, False, 'm/s', 'LF wheel speed'),
    ('RFspeed', VAR_TYPE_FLOAT, 1, False, 'm/s', 'RF wheel speed'),
    ('LRspeed', VAR_TYPE_FLOAT, 1, False, 'm/s', 'LR wheel speed'),
    ('RRspeed', VAR_TYPE_FLOAT, 1, False, 'm/s', 'RR wheel speed'),
    ('LFshockDefl', VAR_TYPE_FLOAT, 1, False, 'm', 'LF shock deflection'),
    ('RFshockDefl', VAR_TYPE_FLOAT, 1, False, 'm', 'RF shock deflection'),
    ('LRshockDefl', VAR_TYPE_FLOAT, 1, False, 'm', 'LR shock deflection'),
    ('RRshockDefl', VAR_TYPE_FLOAT, 1, False, 'm', 'RR shock deflection'),
    ('LFtempM', VAR_TYPE_FLOAT, 1, False, 'C', 'LF tire middle surface temperature'),
    ('RFtempM', VAR_TYPE_FLOAT, 1, False, 'C', 'RF tire middle surface temperature'),
    ('LRtempM', VAR_TYPE_FLOAT, 1, False, 'C', 'LR tire middle surface temperature'),
    ('RRtempM', VAR_TYPE_FLOAT, 1, False, 'C', 'RR tire middle surface temperature'),
    ('LFtempCM', VAR_TYPE_FLOAT, 1, False, 'C', 'LF tire middle carcass temperature'),
    ('RFtempCM', VAR_TYPE_FLOAT, 1, False, 'C', 'RF tire middle carcass temperature'),
    ('LRtempCM', VAR_TYPE_FLOAT, 1, False, 'C', 'LR tire middle carcass temperature'),
    ('RRtempCM', VAR_TYPE_FLOAT, 1, False, 'C', 'RR tire middle carcass temperature'),
    ('PlayerTrackSurface', VAR_TYPE_INT, 1, False, '', 'Track location'),
    ('PlayerCarPosition', VAR_TYPE_INT, 1, False, '', 'Position in race'),
    ('PlayerCarMyIncidentCount', VAR_TYPE_INT, 1, False, '', 'Player incident count'),
    ('IsOnTrack', VAR_TYPE_BOOL, 1, False, '', '1=Car on track physics running'),
    ('IsReplayPlaying', VAR_TYPE_BOOL, 1, False, '', '0=replay not playing 1=replay playing'),
    ('OnPitRoad', VAR_TYPE_BOOL, 1, False, '', 'Is the player car on pit road'),
    ('IsDiskLoggingEnabled', VAR_TYPE_BOOL, 1, False, '', '1=Disk telemetry armed'),
    ('IsDiskLoggingActive', VAR_TYPE_BOOL, 1, False, '', '1=Disk telemetry actively writing'),
    ('LFshockVel_ST', VAR_TYPE_FLOAT, 6, True, 'm/s', '360Hz LF shock velocity'),
)


def _pad_bytes(text, length):
    raw = text.encode('cp1252', errors='replace')[:length - 1]
    return raw + b'\x00' * (length - len(raw))


class IracingBinaryBuilder:
    """Packs synthetic IRSDK .ibt files and live Shared Memory ring buffers."""

    def __init__(self, variables=STANDARD_VARS):
        self.variables = []
        offset = 0
        for name, var_type, count, count_as_time, unit, desc in variables:
            fmt_char, elem_size = VAR_TYPE_SPECS[var_type]
            # Align 4/8-byte types cleanly like C structs.
            align = min(elem_size, 8)
            if offset % align:
                offset += align - (offset % align)
            self.variables.append({
                'name': name,
                'type': var_type,
                'offset': offset,
                'count': count,
                'count_as_time': count_as_time,
                'unit': unit,
                'desc': desc,
                'struct': struct.Struct(f'<{count}{fmt_char}'),
            })
            offset += elem_size * count
        self.buf_len = offset
        self.by_name = {v['name']: v for v in self.variables}

    def pack_var_headers(self):
        out = bytearray()
        for v in self.variables:
            out.extend(IRSDK_VARHEADER_STRUCT.pack(
                v['type'],
                v['offset'],
                v['count'],
                v['count_as_time'],
                _pad_bytes(v['name'], 32),
                _pad_bytes(v['desc'], 64),
                _pad_bytes(v['unit'], 32),
            ))
        return bytes(out)

    def pack_sample(self, values):
        row = bytearray(self.buf_len)
        for v in self.variables:
            val = values.get(v['name'])
            if val is None:
                continue
            if v['count'] == 1:
                v['struct'].pack_into(row, v['offset'], val)
            else:
                v['struct'].pack_into(row, v['offset'], *val)
        return bytes(row)

    def build_ibt(
        self,
        samples,
        yaml_text=DEFAULT_YAML,
        tick_rate=60,
        start_date=1735000000,
        declared_records=None,
        truncate_bytes=0,
    ):
        yaml_bytes = yaml_text.encode('cp1252') + b'\x00'
        vh_offset = IRSDK_DISK_SUBHEADER_OFFSET + IRSDK_DISK_SUBHEADER_SIZE
        vh_bytes = self.pack_var_headers()
        si_offset = vh_offset + len(vh_bytes)
        data_offset = si_offset + len(yaml_bytes)

        rows_blob = b''.join(self.pack_sample(s) for s in samples)
        start_time = float(samples[0].get('SessionTime', 0.0)) if samples else 0.0
        end_time = float(samples[-1].get('SessionTime', 0.0)) if samples else 0.0
        laps = len({s.get('Lap', 0) for s in samples}) if samples else 0
        rec_count = len(samples) if declared_records is None else declared_records

        out = bytearray(data_offset)
        IRSDK_HEADER_BASE_STRUCT.pack_into(
            out, 0,
            2,                       # ver
            IRSDK_STATUS_CONNECTED,  # status
            tick_rate,               # tickRate
            1,                       # sessionInfoUpdate
            len(yaml_bytes),         # sessionInfoLen
            si_offset,               # sessionInfoOffset
            len(self.variables),     # numVars
            vh_offset,               # varHeaderOffset
            1,                       # numBuf
            self.buf_len,            # bufLen
            0, 0,                    # pad1
        )
        IRSDK_VARBUF_STRUCT.pack_into(out, 48, 0, data_offset, 0, 0)
        IRSDK_DISK_SUBHEADER_STRUCT.pack_into(
            out, IRSDK_DISK_SUBHEADER_OFFSET,
            start_date, start_time, end_time, laps, rec_count,
        )
        out[vh_offset:vh_offset + len(vh_bytes)] = vh_bytes
        out[si_offset:si_offset + len(yaml_bytes)] = yaml_bytes
        out.extend(rows_blob)
        if truncate_bytes > 0:
            del out[-truncate_bytes:]
        return bytes(out)

    def build_shm(
        self,
        sample,
        yaml_text=DEFAULT_YAML,
        tick=1,
        status=IRSDK_STATUS_CONNECTED,
        session_info_update=1,
        num_buf=4,
        yaml_capacity=8192,
    ):
        vh_offset = IRSDK_HEADER_SIZE
        vh_bytes = self.pack_var_headers()
        si_offset = vh_offset + len(vh_bytes)
        yaml_bytes = yaml_text.encode('cp1252') + b'\x00'
        cap = max(yaml_capacity, len(yaml_bytes))
        buf0_offset = si_offset + cap
        total_size = buf0_offset + num_buf * self.buf_len

        buf = bytearray(total_size)
        IRSDK_HEADER_BASE_STRUCT.pack_into(
            buf, 0,
            2, status, 60, session_info_update, len(yaml_bytes), si_offset,
            len(self.variables), vh_offset, num_buf, self.buf_len, 0, 0,
        )
        for i in range(num_buf):
            slot_offset = buf0_offset + i * self.buf_len
            slot_tick = tick if i == 0 else max(0, tick - i)
            IRSDK_VARBUF_STRUCT.pack_into(buf, 48 + i * 16, slot_tick, slot_offset, 0, 0)
        buf[vh_offset:vh_offset + len(vh_bytes)] = vh_bytes
        buf[si_offset:si_offset + len(yaml_bytes)] = yaml_bytes
        row_bytes = self.pack_sample(sample)
        buf[buf0_offset:buf0_offset + self.buf_len] = row_bytes
        return buf, {'si_offset': si_offset, 'buf0_offset': buf0_offset, 'num_buf': num_buf}

    def update_shm(self, buf, layout, sample, tick, slot=0, yaml_text=None, session_info_update=None, status=None):
        if status is not None:
            struct.pack_into('<i', buf, 4, status)
        if yaml_text is not None:
            yaml_bytes = yaml_text.encode('cp1252') + b'\x00'
            si_offset = layout['si_offset']
            buf[si_offset:si_offset + len(yaml_bytes)] = yaml_bytes
            struct.pack_into('<i', buf, 16, len(yaml_bytes))
        if session_info_update is not None:
            struct.pack_into('<i', buf, 12, session_info_update)
        slot_offset = layout['buf0_offset'] + (slot % layout['num_buf']) * self.buf_len
        buf[slot_offset:slot_offset + self.buf_len] = self.pack_sample(sample)
        IRSDK_VARBUF_STRUCT.pack_into(buf, 48 + (slot % layout['num_buf']) * 16, tick, slot_offset, 0, 0)


def circular_track_lat_lon(angle_rad, center_lat=50.4372, center_lon=5.9714, radius_m=150.0):
    """Generate realistic WGS-84 (lat, lon) around a circular ~942 m test loop."""
    d_lat = (radius_m * math.sin(angle_rad)) / 111320.0
    d_lon = (radius_m * math.cos(angle_rad)) / (111320.0 * math.cos(math.radians(center_lat)))
    return center_lat + d_lat, center_lon + d_lon
