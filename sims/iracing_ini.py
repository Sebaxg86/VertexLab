"""Safe reader and 1-click updater for iRacing Documents/iRacing/app.ini telemetry flags."""
import os
import re
from pathlib import Path

from sims.iracing_replay import candidate_iracing_dirs, windows_documents_dir

_SECTION_RE = re.compile(r'^\s*\[([^\]]+)\]\s*(?:;.*)?$')
_KEY_RE = re.compile(r'^(\s*)([A-Za-z0-9_]+)(\s*=\s*)([^\s;#]*)(.*)$')


def default_iracing_app_ini(telemetry_dir=None):
    """Locate Documents/iRacing/app.ini, honoring a custom telemetry_dir parent or candidate dirs."""
    if telemetry_dir:
        candidate = Path(telemetry_dir).expanduser().parent / 'app.ini'
        if candidate.is_file():
            return candidate
    for base in candidate_iracing_dirs():
        candidate = base / 'app.ini'
        if candidate.is_file():
            return candidate
    return windows_documents_dir() / 'iRacing' / 'app.ini'


def _read_text_preserving_encoding(path):
    raw = path.read_bytes()
    for encoding in ('utf-8-sig', 'utf-8', 'cp1252'):
        try:
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    return raw.decode('latin-1'), 'latin-1'


def _parse_bool_flag(value):
    text = str(value or '').strip().lower()
    if text in ('1', 'true', 'yes', 'on'):
        return True
    if text in ('0', 'false', 'no', 'off'):
        return False
    return None


def inspect_iracing_app_ini(path=None, telemetry_dir=None):
    """Inspect [Misc] irsdk* flags in iRacing app.ini without modifying the file."""
    ini_path = Path(path).expanduser() if path else default_iracing_app_ini(telemetry_dir=telemetry_dir)
    info = dict(
        path=str(ini_path),
        exists=False,
        autoLogDisk=None,
        enableDisk=None,
        enableMem=None,
        ready=False,
    )
    if not ini_path.is_file():
        return info
    try:
        text, _ = _read_text_preserving_encoding(ini_path)
    except OSError:
        return info

    info['exists'] = True
    section = ''
    for line in text.splitlines():
        sec = _SECTION_RE.match(line)
        if sec:
            section = sec.group(1).strip().lower()
            continue
        if section != 'misc':
            continue
        match = _KEY_RE.match(line)
        if not match:
            continue
        key = match.group(2).lower()
        val = _parse_bool_flag(match.group(4))
        if key == 'irsdkautologdisk':
            info['autoLogDisk'] = val
        elif key == 'irsdkenabledisk':
            info['enableDisk'] = val
        elif key == 'irsdkenablemem':
            info['enableMem'] = val

    info['ready'] = bool(
        info['exists']
        and info['autoLogDisk'] is True
        and info['enableDisk'] is not False
        and info['enableMem'] is not False
    )
    return info


def enable_iracing_auto_log(path=None, telemetry_dir=None):
    """Safely set irsdkAutoLogDisk=1 (and ensure disk/mem telemetry enabled) under [Misc].

    Preserves every other section, key, blank line, inline comment, line ending, and encoding.
    Creates a one-time `.vertexlab.bak` copy before the first edit.
    """
    ini_path = Path(path).expanduser() if path else default_iracing_app_ini(telemetry_dir=telemetry_dir)
    if not ini_path.is_file():
        raise ValueError(
            'No se encontró Documents\\iRacing\\app.ini. Abre iRacing al menos una vez para crearlo.'
        )

    text, encoding = _read_text_preserving_encoding(ini_path)
    newline = '\r\n' if '\r\n' in text else '\n'
    had_trailing_nl = text.endswith(('\r\n', '\n'))
    lines = text.splitlines()

    section = ''
    misc_start = None
    misc_end = None
    found_auto = False
    changed = False

    out = []
    for idx, line in enumerate(lines):
        sec = _SECTION_RE.match(line)
        if sec:
            if section == 'misc' and misc_end is None:
                misc_end = len(out)
            section = sec.group(1).strip().lower()
            if section == 'misc' and misc_start is None:
                misc_start = len(out)
            out.append(line)
            continue

        if section == 'misc':
            match = _KEY_RE.match(line)
            if match:
                lead, key, sep, val, tail = match.groups()
                low = key.lower()
                if low == 'irsdkautologdisk':
                    found_auto = True
                    if _parse_bool_flag(val) is not True:
                        line = f'{lead}{key}{sep}1{tail}'
                        changed = True
                elif low in ('irsdkenabledisk', 'irsdkenablemem'):
                    if _parse_bool_flag(val) is False:
                        line = f'{lead}{key}{sep}1{tail}'
                        changed = True
        out.append(line)

    if section == 'misc' and misc_end is None:
        misc_end = len(out)

    if not found_auto:
        changed = True
        if misc_start is not None:
            insert_at = misc_end if misc_end is not None else len(out)
            # Keep any trailing blank lines after [Misc] intact.
            while insert_at > misc_start + 1 and not out[insert_at - 1].strip():
                insert_at -= 1
            out.insert(insert_at, 'irsdkAutoLogDisk=1')
        else:
            if out and out[-1].strip():
                out.append('')
            out.append('[Misc]')
            out.append('irsdkAutoLogDisk=1')

    if changed:
        backup = ini_path.with_name(ini_path.name + '.vertexlab.bak')
        if not backup.exists():
            try:
                backup.write_bytes(ini_path.read_bytes())
            except OSError:
                pass
        rendered = newline.join(out) + (newline if had_trailing_nl or out else '')
        encoded = rendered.encode(encoding)
        temp = ini_path.with_name(ini_path.name + '.vertexlab.tmp')
        try:
            temp.write_bytes(encoded)
            temp.replace(ini_path)
        except OSError:
            try:
                temp.unlink(missing_ok=True)
            except OSError:
                pass
            ini_path.write_bytes(encoded)

    result = inspect_iracing_app_ini(ini_path)
    result['updated'] = changed
    return result


def enable_all_iracing_auto_logs(telemetry_dir=None):
    """Enable irsdkAutoLogDisk=1 in every discovered Documents/iRacing/app.ini file."""
    candidates = [default_iracing_app_ini(telemetry_dir=telemetry_dir)]
    if telemetry_dir:
        candidates.append(Path(telemetry_dir).expanduser().parent / 'app.ini')
    for base in candidate_iracing_dirs():
        candidates.append(base / 'app.ini')

    seen = set()
    results = []
    for raw_path in candidates:
        p = Path(raw_path).expanduser()
        try:
            key = os.path.normcase(str(p.resolve()))
        except OSError:
            key = os.path.normcase(str(p))
        if key in seen or not p.is_file():
            continue
        seen.add(key)
        info = inspect_iracing_app_ini(p)
        if info.get('exists') and not info.get('ready'):
            results.append(enable_iracing_auto_log(p))
        elif info.get('exists'):
            info['updated'] = False
            results.append(info)
    return results
