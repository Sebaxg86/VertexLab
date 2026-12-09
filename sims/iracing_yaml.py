"""Pure-Python cp1252-safe parser for iRacing SessionInfo YAML."""
import re

_UNIT_DISTANCE_RE = re.compile(r'^\s*([0-9]+(?:\.[0-9]+)?)\s*(km|mi|m)\b', re.IGNORECASE)
_INT_RE = re.compile(r'^-?\d+$')
_FLOAT_RE = re.compile(r'^-?(?:\d+\.\d*|\.\d+)(?:[eE][+-]?\d+)?$')
_KEY_VAL_RE = re.compile(r'^([A-Za-z0-9_][A-Za-z0-9_ .-]*?):(?:\s+(.*))?$')


def _parse_scalar(raw):
    text = raw.strip()
    if not text:
        return ''
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        inner = text[1:-1]
        return inner.replace('\\"', '"').replace('\\\\', '\\')
    if len(text) >= 2 and text[0] == "'" and text[-1] == "'":
        return text[1:-1].replace("''", "'")
    low = text.lower()
    if low in ('null', '~'):
        return None
    if low == 'true':
        return True
    if low == 'false':
        return False
    if _INT_RE.match(text):
        try:
            return int(text)
        except ValueError:
            return text
    if _FLOAT_RE.match(text):
        try:
            return float(text)
        except ValueError:
            return text
    return text


def parse_iracing_yaml(raw):
    """Parse iRacing SessionInfo YAML (bytes in cp1252 or str) into nested Python dicts/lists."""
    if isinstance(raw, (bytes, bytearray, memoryview)):
        raw_bytes = bytes(raw)
        nul = raw_bytes.find(b'\x00')
        if nul >= 0:
            raw_bytes = raw_bytes[:nul]
        text = raw_bytes.decode('cp1252', errors='replace')
    elif isinstance(raw, str):
        nul = raw.find('\x00')
        text = raw[:nul] if nul >= 0 else raw
    else:
        return {}

    lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith('#') or stripped in ('---', '...'):
            continue
        indent = len(line) - len(line.lstrip(' '))
        lines.append((indent, stripped))

    root = {}
    stack = [(-1, root)]

    def assign_key(container, key, raw_val, key_indent, index):
        if raw_val is not None and raw_val.strip() != '':
            container[key] = _parse_scalar(raw_val)
            return
        next_line = lines[index + 1] if index + 1 < len(lines) else None
        if next_line is None:
            container[key] = ''
            return
        next_indent, next_text = next_line
        next_is_list = next_text == '-' or next_text.startswith('- ')
        if next_indent > key_indent or (next_indent == key_indent and next_is_list):
            child = [] if next_is_list else {}
            container[key] = child
            stack.append((next_indent, child))
        else:
            container[key] = ''

    for i, (indent, stripped) in enumerate(lines):
        while len(stack) > 1 and indent < stack[-1][0]:
            stack.pop()

        if stripped == '-' or stripped.startswith('- '):
            while len(stack) > 1 and not isinstance(stack[-1][1], list):
                stack.pop()
            if not isinstance(stack[-1][1], list):
                continue
            target_list = stack[-1][1]
            rest = stripped[1:].lstrip(' ')
            if not rest:
                next_line = lines[i + 1] if i + 1 < len(lines) else None
                if next_line and next_line[0] > indent:
                    child = [] if (next_line[1] == '-' or next_line[1].startswith('- ')) else {}
                    target_list.append(child)
                    stack.append((next_line[0], child))
                else:
                    target_list.append(None)
                continue
            match = _KEY_VAL_RE.match(rest)
            if match:
                item = {}
                target_list.append(item)
                key_col = indent + (len(stripped) - len(rest))
                stack.append((key_col, item))
                assign_key(item, match.group(1).strip(), match.group(2), key_col, i)
            else:
                target_list.append(_parse_scalar(rest))
        else:
            while len(stack) > 1 and (indent < stack[-1][0] or not isinstance(stack[-1][1], dict)):
                stack.pop()
            if not isinstance(stack[-1][1], dict):
                continue
            match = _KEY_VAL_RE.match(stripped)
            if not match:
                continue
            assign_key(stack[-1][1], match.group(1).strip(), match.group(2), indent, i)

    return root


def parse_distance_meters(value):
    """Convert iRacing TrackLength string like '6.93 km' or '1.50 mi' to meters."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if not isinstance(value, str):
        return None
    match = _UNIT_DISTANCE_RE.match(value)
    if not match:
        return None
    amount = float(match.group(1))
    unit = match.group(2).lower()
    if unit == 'km':
        return round(amount * 1000.0, 3)
    if unit == 'mi':
        return round(amount * 1609.344, 3)
    return round(amount, 3)


def _as_int(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str) and _INT_RE.match(value.strip()):
        return int(value.strip())
    return None


def _as_float(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        token = value.strip().split(' ', 1)[0]
        try:
            return float(token)
        except ValueError:
            return None
    return None


def _clean_str(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def extract_session_info(yaml_data):
    """Extract normalized track, car, RPM, sector, and sub-session metadata from parsed YAML."""
    if not isinstance(yaml_data, dict):
        yaml_data = {}
    weekend = yaml_data.get('WeekendInfo') if isinstance(yaml_data.get('WeekendInfo'), dict) else {}
    driver_info = yaml_data.get('DriverInfo') if isinstance(yaml_data.get('DriverInfo'), dict) else {}
    split_info = yaml_data.get('SplitTimeInfo') if isinstance(yaml_data.get('SplitTimeInfo'), dict) else {}
    session_info = yaml_data.get('SessionInfo') if isinstance(yaml_data.get('SessionInfo'), dict) else {}

    driver_idx = _as_int(driver_info.get('DriverCarIdx'))
    drivers = driver_info.get('Drivers') if isinstance(driver_info.get('Drivers'), list) else []
    player_driver = None
    if driver_idx is not None:
        for entry in drivers:
            if isinstance(entry, dict) and _as_int(entry.get('CarIdx')) == driver_idx:
                player_driver = entry
                break
    if player_driver is None and drivers and isinstance(drivers[0], dict):
        player_driver = drivers[0]
    player_driver = player_driver or {}

    redline = _as_float(driver_info.get('DriverCarRedLine'))
    first_rpm = _as_float(driver_info.get('DriverCarSLFirstRPM'))
    shift_rpm = _as_float(driver_info.get('DriverCarSLShiftRPM'))
    last_rpm = _as_float(driver_info.get('DriverCarSLLastRPM'))
    blink_rpm = _as_float(driver_info.get('DriverCarSLBlinkRPM'))
    engine_max_rpm = next(
        (rpm for rpm in (redline, blink_rpm, last_rpm) if rpm is not None and rpm > 0),
        None,
    )
    shift_lights = None
    if first_rpm and blink_rpm and blink_rpm > first_rpm:
        shift_lights = {
            'firstRpm': round(first_rpm, 1),
            'shiftRpm': round(shift_rpm, 1) if shift_rpm else None,
            'lastRpm': round(last_rpm, 1) if last_rpm else None,
            'blinkRpm': round(blink_rpm, 1),
            'redlineRpm': round(redline, 1) if redline else None,
        }

    sectors = []
    raw_sectors = split_info.get('Sectors') if isinstance(split_info.get('Sectors'), list) else []
    for item in raw_sectors:
        if not isinstance(item, dict):
            continue
        num = _as_int(item.get('SectorNum'))
        pct = _as_float(item.get('SectorStartPct'))
        if num is not None and pct is not None:
            sectors.append({'num': num, 'startPct': round(pct, 6)})

    sessions = {}
    raw_sessions = session_info.get('Sessions') if isinstance(session_info.get('Sessions'), list) else []
    for item in raw_sessions:
        if not isinstance(item, dict):
            continue
        num = _as_int(item.get('SessionNum'))
        if num is None:
            continue
        sessions[num] = {
            'num': num,
            'type': _clean_str(item.get('SessionType')),
            'name': _clean_str(item.get('SessionName')),
            'laps': item.get('SessionLaps'),
            'time': item.get('SessionTime'),
        }

    track_name = _clean_str(weekend.get('TrackDisplayName')) or _clean_str(weekend.get('TrackName'))
    car_name = _clean_str(player_driver.get('CarScreenName')) or _clean_str(player_driver.get('CarScreenNameShort'))

    return {
        'trackId': _as_int(weekend.get('TrackID')),
        'trackName': track_name,
        'trackShortName': _clean_str(weekend.get('TrackDisplayShortName')),
        'trackConfig': _clean_str(weekend.get('TrackConfigName')),
        'trackLengthM': parse_distance_meters(weekend.get('TrackLength')),
        'iracingSessionId': _as_int(weekend.get('SessionID')),
        'iracingSubSessionId': _as_int(weekend.get('SubSessionID')),
        'simMode': _clean_str(weekend.get('SimMode')),
        'driverCarIdx': driver_idx,
        'carId': _as_int(player_driver.get('CarID')),
        'carName': car_name,
        'carClassName': _clean_str(player_driver.get('CarClassShortName')),
        'carClassId': _as_int(player_driver.get('CarClassID')),
        'driverName': _clean_str(player_driver.get('UserName')),
        'engineMaxRpm': engine_max_rpm,
        'shiftLights': shift_lights,
        'sectors': sectors,
        'sessions': sessions,
    }


def extract_official_race_result(yaml_data, session_num=None):
    """Return official iRacing race result dict (finish, start, pole, series) or None."""
    if not isinstance(yaml_data, dict):
        return None
    weekend = yaml_data.get('WeekendInfo') if isinstance(yaml_data.get('WeekendInfo'), dict) else {}
    raw_official = weekend.get('Official')
    if isinstance(raw_official, str):
        is_official = raw_official.strip().lower() in ('1', 'true', 'yes')
    else:
        is_official = bool(raw_official) and _as_int(raw_official) != 0
    if not is_official:
        return None

    driver_info = yaml_data.get('DriverInfo') if isinstance(yaml_data.get('DriverInfo'), dict) else {}
    driver_idx = _as_int(driver_info.get('DriverCarIdx'))
    if driver_idx is None or driver_idx < 0:
        return None

    session_info = yaml_data.get('SessionInfo') if isinstance(yaml_data.get('SessionInfo'), dict) else {}
    raw_sessions = session_info.get('Sessions') if isinstance(session_info.get('Sessions'), list) else []
    sessions = [item for item in raw_sessions if isinstance(item, dict)]

    target_session = None
    if session_num is not None:
        wanted_num = _as_int(session_num)
        for item in sessions:
            if _as_int(item.get('SessionNum')) == wanted_num:
                session_type = (_clean_str(item.get('SessionType')) or '').lower()
                if 'race' not in session_type:
                    return None
                target_session = item
                break
        if target_session is None:
            return None
    else:
        for item in reversed(sessions):
            session_type = (_clean_str(item.get('SessionType')) or '').lower()
            if 'race' in session_type:
                target_session = item
                break
        if target_session is None:
            return None

    positions = target_session.get('ResultsPositions') if isinstance(target_session.get('ResultsPositions'), list) else []
    finish_position = None
    for idx, entry in enumerate(positions):
        if not isinstance(entry, dict) or _as_int(entry.get('CarIdx')) != driver_idx:
            continue
        pos = _as_int(entry.get('Position'))
        finish_position = pos if pos is not None and pos >= 1 else idx + 1
        break
    if finish_position is None:
        return None

    start_position = None
    for item in sessions:
        session_type = (_clean_str(item.get('SessionType')) or '').lower()
        if 'qualify' not in session_type:
            continue
        q_positions = item.get('ResultsPositions') if isinstance(item.get('ResultsPositions'), list) else []
        for idx, entry in enumerate(q_positions):
            if not isinstance(entry, dict) or _as_int(entry.get('CarIdx')) != driver_idx:
                continue
            pos = _as_int(entry.get('Position'))
            start_position = pos if pos is not None and pos >= 1 else idx + 1
            break
        if start_position is not None:
            break

    if start_position is None:
        qual_info = yaml_data.get('QualifyResultsInfo') if isinstance(yaml_data.get('QualifyResultsInfo'), dict) else {}
        q_results = qual_info.get('Results') if isinstance(qual_info.get('Results'), list) else []
        zero_based = any(isinstance(r, dict) and _as_int(r.get('Position')) == 0 for r in q_results)
        for idx, entry in enumerate(q_results):
            if not isinstance(entry, dict) or _as_int(entry.get('CarIdx')) != driver_idx:
                continue
            pos = _as_int(entry.get('Position'))
            if pos is not None:
                start_position = pos + 1 if zero_based else max(1, pos)
            else:
                start_position = idx + 1
            break

    series_name = _clean_str(weekend.get('SeriesName')) or _clean_str(weekend.get('EventType'))
    return {
        'official': True,
        'series_name': series_name,
        'finish_position': finish_position,
        'start_position': start_position,
        'pole': start_position == 1,
        'session_num': _as_int(target_session.get('SessionNum')),
    }
