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


def inspect_iracing_app_ini(path=None, telemetry_dir=None, expected_auto_log=True):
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

    target_auto = True if expected_auto_log else False
    auto_ok = (info['autoLogDisk'] is True) if target_auto else (info['autoLogDisk'] is False)
    info['ready'] = bool(
        info['exists']
        and auto_ok
        and info['enableDisk'] is not False
        and info['enableMem'] is not False
    )
    return info


def enable_iracing_auto_log(path=None, telemetry_dir=None, auto_log=True):
    """Safely configure [Misc] irsdk* flags in iRacing app.ini.

    When auto_log=True (personal edition), sets irsdkAutoLogDisk=1.
    When auto_log=False (Center edition), sets irsdkAutoLogDisk=0 so guests never generate
    unsolicited .ibt files, while keeping irsdkEnableDisk=1 and irsdkEnableMem=1 enabled.
    Preserves every other section, key, blank line, inline comment, line ending, and encoding.
    Creates a one-time `.vertexlab.bak` copy before the first edit.
    """
    target_auto = bool(auto_log)
    target_auto_val = '1' if target_auto else '0'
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
    found_disk = False
    found_mem = False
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
                    if _parse_bool_flag(val) is not target_auto:
                        line = f'{lead}{key}{sep}{target_auto_val}{tail}'
                        changed = True
                elif low == 'irsdkenabledisk':
                    found_disk = True
                    if _parse_bool_flag(val) is False:
                        line = f'{lead}{key}{sep}1{tail}'
                        changed = True
                elif low == 'irsdkenablemem':
                    found_mem = True
                    if _parse_bool_flag(val) is False:
                        line = f'{lead}{key}{sep}1{tail}'
                        changed = True
        out.append(line)

    if section == 'misc' and misc_end is None:
        misc_end = len(out)

    missing_lines = []
    if not found_auto:
        missing_lines.append(f'irsdkAutoLogDisk={target_auto_val}')
    if not target_auto and not found_disk:
        missing_lines.append('irsdkEnableDisk=1')
    if not target_auto and not found_mem:
        missing_lines.append('irsdkEnableMem=1')

    if missing_lines:
        changed = True
        if misc_start is not None:
            insert_at = misc_end if misc_end is not None else len(out)
            # Keep any trailing blank lines after [Misc] intact.
            while insert_at > misc_start + 1 and not out[insert_at - 1].strip():
                insert_at -= 1
            for offset, extra in enumerate(missing_lines):
                out.insert(insert_at + offset, extra)
        else:
            if out and out[-1].strip():
                out.append('')
            out.append('[Misc]')
            out.extend(missing_lines)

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

    result = inspect_iracing_app_ini(ini_path, expected_auto_log=target_auto)
    result['updated'] = changed
    return result


def enable_all_iracing_auto_logs(telemetry_dir=None, auto_log=True):
    """Configure irsdkAutoLogDisk (and disk/mem flags) in every discovered Documents/iRacing/app.ini file."""
    target_auto = bool(auto_log)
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
        info = inspect_iracing_app_ini(p, expected_auto_log=target_auto)
        if info.get('exists') and not info.get('ready'):
            results.append(enable_iracing_auto_log(p, auto_log=target_auto))
        elif info.get('exists'):
            info['updated'] = False
            results.append(info)
    return results
