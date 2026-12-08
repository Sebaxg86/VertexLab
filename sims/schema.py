"""Canonical multi-sim telemetry schema, WGS-84 projection, and unit conversions."""
import math

SIM_FH6 = 'fh6'
SIM_IRACING = 'iracing'
KNOWN_SIMS = (SIM_FH6, SIM_IRACING)

# iRacing PlayerTrackSurface (irsdk_TrkLoc) enum values.
TRACK_SURFACE_NOT_IN_WORLD = -1
TRACK_SURFACE_OFF_TRACK = 0
TRACK_SURFACE_IN_PIT_STALL = 1
TRACK_SURFACE_APPROACHING_PITS = 2
TRACK_SURFACE_ON_TRACK = 3

# Portable multi-sim session metadata keys safe to include in .vrtx / cloud sync
# (never machine-local paths like ibtPath, videoPath, or raw replay file paths).
PORTABLE_MULTI_SIM_META_KEYS = frozenset({
    'sim',
    'carId',
    'carName',
    'trackId',
    'trackName',
    'trackConfig',
    'trackLengthM',
    'sessionType',
    'telemetrySource',
    'sectors',
    'shiftLights',
    'incidents',
    'originLatLon',
    'iracingSessionId',
    'iracingSubSessionId',
    'iracingSessionNum',
    'replays',
})

# WGS-84 ellipsoid constants for local East-North-Up tangent plane projection.
_WGS84_A = 6378137.0
_WGS84_F = 1.0 / 298.257223563
_WGS84_E2 = _WGS84_F * (2.0 - _WGS84_F)


def is_finite_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def is_valid_lat_lon(lat, lon):
    """Return True when (lat, lon) are valid non-zero WGS-84 coordinates in degrees."""
    if not (is_finite_number(lat) and is_finite_number(lon)):
        return False
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return False
    return not (abs(lat) < 1e-9 and abs(lon) < 1e-9)


class GeoProjector:
    """Project WGS-84 (lat, lon) degrees to local tangent-plane (x=East, z=North) meters."""

    def __init__(self, origin=None):
        self.lat0 = None
        self.lon0 = None
        self._r_n_cos = None
        self._r_m = None
        if origin is not None and len(origin) == 2 and is_valid_lat_lon(origin[0], origin[1]):
            self.set_origin(float(origin[0]), float(origin[1]))

    def set_origin(self, lat0_deg, lon0_deg):
        lat0_rad = math.radians(lat0_deg)
        sin_lat = math.sin(lat0_rad)
        cos_lat = math.cos(lat0_rad)
        denom = math.sqrt(1.0 - _WGS84_E2 * sin_lat * sin_lat)
        r_n = _WGS84_A / denom
        r_m = _WGS84_A * (1.0 - _WGS84_E2) / (denom ** 3)
        self.lat0 = float(lat0_deg)
        self.lon0 = float(lon0_deg)
        self._r_n_cos = r_n * cos_lat
        self._r_m = r_m

    def reset(self):
        self.lat0 = None
        self.lon0 = None
        self._r_n_cos = None
        self._r_m = None

    @property
    def origin(self):
        if self.lat0 is None or self.lon0 is None:
            return None
        return [self.lat0, self.lon0]

    def project(self, lat, lon):
        """Return (x_east_m, z_north_m), anchoring origin on the first valid GPS coordinate."""
        if not is_valid_lat_lon(lat, lon):
            return 0.0, 0.0
        if self.lat0 is None:
            self.set_origin(lat, lon)
        d_lat = math.radians(lat - self.lat0)
        d_lon = math.radians(lon - self.lon0)
        return d_lon * self._r_n_cos, d_lat * self._r_m


def normalize_steer_from_rad(angle_rad, max_angle_rad=None):
    """Convert iRacing SteeringWheelAngle (+left/CCW, rad) to VertexLab steer (-127 left .. +127 right).

    iRacing SteeringWheelAngleMax is full peak-to-peak lock-to-lock in radians, so half-lock is max / 2.
    """
    if not is_finite_number(angle_rad):
        return None
    if is_finite_number(max_angle_rad) and max_angle_rad > 0.1:
        half_lock = float(max_angle_rad) / 2.0
    else:
        # Fallback: 540 deg lock-to-lock (270 deg half-lock) typical of GT/formula cars.
        half_lock = math.radians(270.0)
    ratio = max(-1.0, min(1.0, -float(angle_rad) / half_lock))
    return round(ratio * 127.0, 3)


def normalize_iracing_gear(raw_gear):
    """Map iRacing Gear (-1=R, 0=N, 1..N) to VertexLab canonical gear (0=R, None=N, 1..N)."""
    if not isinstance(raw_gear, int) or isinstance(raw_gear, bool):
        return None
    if raw_gear < 0:
        return 0
    if raw_gear == 0:
        return None
    return raw_gear


def sanitize_portable_replays(replays):
    """Strip local OS paths from replay descriptors for portable (.vrtx / API) export."""
    if not isinstance(replays, list):
        return []
    cleaned = []
    for item in replays:
        if not isinstance(item, dict) or not isinstance(item.get('name'), str):
            continue
        entry = {'name': item['name']}
        if is_finite_number(item.get('size')):
            entry['size'] = int(item['size'])
        if is_finite_number(item.get('mtime')):
            entry['mtime'] = float(item['mtime'])
        cleaned.append(entry)
    return cleaned
