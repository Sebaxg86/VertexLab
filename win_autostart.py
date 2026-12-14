"""Windows startup Run registry helpers and silent background OBS launcher."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

RUN_SUBKEY = r'Software\Microsoft\Windows\CurrentVersion\Run'


def obs_studio_config_dir():
    if os.name != 'nt':
        return None
    appdata = os.environ.get('APPDATA')
    base = Path(appdata) if appdata else (Path.home() / 'AppData' / 'Roaming')
    return base / 'obs-studio'


def obs_websocket_config_path():
    root = obs_studio_config_dir()
    if root is None:
        return None
    return root / 'plugin_config' / 'obs-websocket' / 'config.json'


def _ensure_ini_defaults(path, defaults):
    """Losslessly add missing [Section] Key=value entries to an OBS INI file without altering existing entries."""
    target = Path(path)
    raw = ''
    had_bom = False
    if target.exists():
        raw = target.read_text(encoding='utf-8')
        if raw.startswith('\ufeff'):
            had_bom = True
            raw = raw[1:]
    lines = raw.splitlines()
    sections = []
    cur_header = None
    cur_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith('[') and stripped.endswith(']') and len(stripped) >= 2:
            if cur_header is not None or cur_lines:
                sections.append([cur_header, cur_lines])
            cur_header = stripped[1:-1]
            cur_lines = []
        else:
            cur_lines.append(line)
    if cur_header is not None or cur_lines:
        sections.append([cur_header, cur_lines])

    changed = False
    for section_name, kv_map in defaults.items():
        block = next((s for s in sections if (s[0] or '').lower() == section_name.lower()), None)
        if block is None:
            block = [section_name, []]
            sections.append(block)
        existing_keys = set()
        for entry in block[1]:
            s_entry = entry.strip()
            if not s_entry or s_entry.startswith((';', '#')) or '=' not in s_entry:
                continue
            existing_keys.add(s_entry.split('=', 1)[0].strip().lower())
        insert_pos = len(block[1])
        while insert_pos > 0 and not block[1][insert_pos - 1].strip():
            insert_pos -= 1
        to_insert = []
        for k, v in kv_map.items():
            if k.lower() not in existing_keys:
                to_insert.append(f'{k}={v}')
                existing_keys.add(k.lower())
                changed = True
        if to_insert:
            block[1][insert_pos:insert_pos] = to_insert

    if not changed:
        return False

    out_lines = []
    for header, block_lines in sections:
        if header is not None:
            out_lines.append(f'[{header}]')
        out_lines.extend(block_lines)
    content = '\n'.join(out_lines).rstrip('\n') + '\n'
    if had_bom:
        content = '\ufeff' + content
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix('.tmp')
    tmp.write_text(content, encoding='utf-8')
    tmp.replace(target)
    return True


def _set_ini_values(path, updates):
    """Losslessly update or insert [Section] Key=value entries in an OBS INI file while preserving other entries."""
    target = Path(path)
    raw = ''
    had_bom = False
    if target.exists():
        raw = target.read_text(encoding='utf-8')
        if raw.startswith('\ufeff'):
            had_bom = True
            raw = raw[1:]
    lines = raw.splitlines()
    sections = []
    cur_header = None
    cur_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith('[') and stripped.endswith(']') and len(stripped) >= 2:
            if cur_header is not None or cur_lines:
                sections.append([cur_header, cur_lines])
            cur_header = stripped[1:-1]
            cur_lines = []
        else:
            cur_lines.append(line)
    if cur_header is not None or cur_lines:
        sections.append([cur_header, cur_lines])

    changed = False
    for section_name, kv_map in updates.items():
        block = next((s for s in sections if (s[0] or '').lower() == section_name.lower()), None)
        if block is None:
            block = [section_name, []]
            sections.append(block)
        seen_keys = set()
        for idx, entry in enumerate(block[1]):
            s_entry = entry.strip()
            if not s_entry or s_entry.startswith((';', '#')) or '=' not in s_entry:
                continue
            k_part = s_entry.split('=', 1)[0].strip()
            match_key = next((uk for uk in kv_map if uk.lower() == k_part.lower()), None)
            if match_key is not None:
                seen_keys.add(match_key.lower())
                desired = f'{match_key}={kv_map[match_key]}'
                if entry != desired:
                    block[1][idx] = desired
                    changed = True
        insert_pos = len(block[1])
        while insert_pos > 0 and not block[1][insert_pos - 1].strip():
            insert_pos -= 1
        to_insert = []
        for k, v in kv_map.items():
            if k.lower() not in seen_keys:
                to_insert.append(f'{k}={v}')
                seen_keys.add(k.lower())
                changed = True
        if to_insert:
            block[1][insert_pos:insert_pos] = to_insert

    if not changed:
        return False

    out_lines = []
    for header, block_lines in sections:
        if header is not None:
            out_lines.append(f'[{header}]')
        out_lines.extend(block_lines)
    content = '\n'.join(out_lines).rstrip('\n') + '\n'
    if had_bom:
        content = '\ufeff' + content
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix('.tmp')
    tmp.write_text(content, encoding='utf-8')
    tmp.replace(target)
    return True


def _read_ini_value(path, section_name, key_name):
    target = Path(path)
    if not target.is_file():
        return None
    try:
        raw = target.read_text(encoding='utf-8')
    except OSError:
        return None
    if raw.startswith('\ufeff'):
        raw = raw[1:]
    in_section = False
    for line in raw.splitlines():
        s = line.strip()
        if s.startswith('[') and s.endswith(']') and len(s) >= 2:
            in_section = s[1:-1].lower() == section_name.lower()
            continue
        if not in_section or not s or s.startswith((';', '#')) or '=' not in s:
            continue
        k, v = s.split('=', 1)
        if k.strip().lower() == key_name.lower():
            return v.strip()
    return None


def _pick_obs_profile_dir(root, profile_dir_name=None):
    profiles_root = Path(root) / 'basic' / 'profiles'
    if profile_dir_name:
        clean = str(profile_dir_name).strip().replace('/', '_').replace('\\', '_')
        if clean:
            return profiles_root / clean
    for cfg_name in ('user.ini', 'global.ini'):
        for key in ('ProfileDir', 'Profile'):
            val = _read_ini_value(Path(root) / cfg_name, 'Basic', key)
            if val:
                clean = val.strip().replace('/', '_').replace('\\', '_')
                cand = profiles_root / clean
                if cand.is_dir() or key == 'ProfileDir':
                    return cand
    if profiles_root.is_dir():
        try:
            for item in sorted(profiles_root.iterdir()):
                if item.is_dir() and (item / 'basic.ini').is_file():
                    return item
        except OSError:
            pass
    return profiles_root / 'Untitled'


def has_nvidia_nvenc():
    """Return True when the NVIDIA NVENC runtime DLL is present on Windows."""
    if os.name != 'nt':
        return False
    sys_root = Path(os.environ.get('SystemRoot') or r'C:\Windows')
    return (sys_root / 'System32' / 'nvEncodeAPI64.dll').is_file()


def _pick_h264_encoder(existing_enc, simple_enc=None, nvenc_available=None):
    raw = str(existing_enc or '').strip()
    low = raw.lower()
    if any(tok in low for tok in ('nvenc', 'qsv', 'amf')) and not any(tok in low for tok in ('hevc', 'h265', 'av1')):
        return raw

    simple_raw = str(simple_enc or '').strip()
    simple_low = simple_raw.lower()
    if simple_low and not any(tok in simple_low for tok in ('hevc', 'h265', 'av1')):
        if 'nvenc' in simple_low:
            return 'jim_nvenc'
        if 'qsv' in simple_low:
            return 'obs_qsv11'
        if 'amf' in simple_low or 'amd' in simple_low:
            return 'h264_texture_amf'

    use_nvenc = has_nvidia_nvenc() if nvenc_available is None else bool(nvenc_available)
    if use_nvenc:
        return 'jim_nvenc'

    if low and low != 'none' and not any(tok in low for tok in ('hevc', 'h265', 'av1')):
        return raw
    return 'obs_x264'


def write_obs_center_bitrate_preset(config_dir=None, profile_dir_name=None, bitrate_kbps=3500, nvenc_available=None):
    """Write Advanced 720p30 CBR 3.5 Mbps zero-latency H.264 Hybrid MP4 preset + recordEncoder.json for Center rigs."""
    root = Path(config_dir) if config_dir else obs_studio_config_dir()
    if root is None:
        return dict(updated=False, path='', encoder='')
    profile_dir = _pick_obs_profile_dir(root, profile_dir_name=profile_dir_name)
    basic_ini = profile_dir / 'basic.ini'
    existing_enc = _read_ini_value(basic_ini, 'AdvOut', 'RecEncoder')
    simple_enc = _read_ini_value(basic_ini, 'SimpleOutput', 'RecEncoder') or _read_ini_value(
        basic_ini, 'SimpleOutput', 'StreamEncoder',
    )
    rec_encoder = _pick_h264_encoder(existing_enc, simple_enc=simple_enc, nvenc_available=nvenc_available)

    basic_updates = {
        'Output': {'Mode': 'Advanced'},
        'AdvOut': {
            'RecType': 'Standard',
            'RecFormat2': 'hybrid_mp4',
            'RecEncoder': rec_encoder,
            'RecAudioEncoder': 'ffmpeg_aac',
            'RecTracks': '1',
            'RecRescale': 'false',
            'Track1Bitrate': '128',
        },
        'Video': {
            'BaseCX': '1920',
            'BaseCY': '1080',
            'OutputCX': '1280',
            'OutputCY': '720',
            'FPSType': '0',
            'FPSCommon': '30',
        },
    }
    ini_changed = _set_ini_values(basic_ini, basic_updates)

    rec_enc_path = profile_dir / 'recordEncoder.json'
    low_enc = rec_encoder.lower()
    if 'nvenc' in low_enc:
        enc_payload = {
            'rate_control': 'CBR',
            'bitrate': int(bitrate_kbps),
            'keyint_sec': 2,
            'preset': 'p4',
            'profile': 'high',
            'lookahead': False,
            'psycho_aq': False,
            'bf': 0,
        }
    elif 'x264' in low_enc:
        enc_payload = {
            'rate_control': 'CBR',
            'bitrate': int(bitrate_kbps),
            'keyint_sec': 2,
            'preset': 'veryfast',
            'profile': 'high',
            'tune': 'zerolatency',
            'x264opts': 'bframes=0:rc-lookahead=0',
        }
    else:
        enc_payload = {
            'rate_control': 'CBR',
            'bitrate': int(bitrate_kbps),
            'keyint_sec': 2,
            'profile': 'high',
            'bf': 0,
        }
    profile_dir.mkdir(parents=True, exist_ok=True)
    enc_text = json.dumps(enc_payload, indent=4)
    old_enc_text = ''
    if rec_enc_path.is_file():
        try:
            old_enc_text = rec_enc_path.read_text(encoding='utf-8')
        except OSError:
            old_enc_text = ''
    json_changed = old_enc_text != enc_text
    if json_changed:
        tmp = rec_enc_path.with_suffix('.tmp')
        tmp.write_text(enc_text, encoding='utf-8')
        tmp.replace(rec_enc_path)

    return dict(
        updated=bool(ini_changed or json_changed),
        path=str(basic_ini),
        encoder=rec_encoder,
        bitrate=int(bitrate_kbps),
    )


def ensure_obs_first_run_ready(config_dir=None):
    """Ensure OBS skips its first-run Auto-Configuration Wizard, enables system tray, and seeds 720p30 CBR 3.5M basic.ini."""
    root = Path(config_dir) if config_dir else obs_studio_config_dir()
    if root is None:
        return dict(updated=False, paths=[])
    if config_dir is None and is_obs_running():
        return dict(updated=False, alreadyRunning=True, paths=[])
    defaults = {
        'General': {'FirstRun': 'true'},
        'Basic': {'Profile': 'Untitled', 'ProfileDir': 'Untitled'},
        'BasicWindow': {'SysTrayEnabled': 'true'},
    }
    updated_paths = []
    for filename in ('user.ini', 'global.ini'):
        ini_path = root / filename
        if _ensure_ini_defaults(ini_path, defaults):
            updated_paths.append(str(ini_path))

    profiles_root = root / 'basic' / 'profiles'
    has_any_profile_ini = False
    if profiles_root.is_dir():
        try:
            has_any_profile_ini = any((p / 'basic.ini').is_file() for p in profiles_root.iterdir() if p.is_dir())
        except OSError:
            has_any_profile_ini = False
    if not has_any_profile_ini:
        preset = write_obs_center_bitrate_preset(config_dir=root, profile_dir_name='Untitled')
        if preset.get('updated') and preset.get('path'):
            updated_paths.append(preset['path'])

    return dict(updated=bool(updated_paths), paths=updated_paths)


def read_obs_websocket_config(config_path=None):
    """Read (auth_required, server_password, server_port) from OBS obs-websocket config.json."""
    target = Path(config_path) if config_path else obs_websocket_config_path()
    if target is None or not target.exists():
        return False, '', 4455
    try:
        loaded = json.loads(target.read_text(encoding='utf-8'))
        if not isinstance(loaded, dict):
            return False, '', 4455
        auth_req = bool(loaded.get('auth_required', False))
        pwd = str(loaded.get('server_password') or '')
        port = int(loaded.get('server_port') or 4455)
        return auth_req, pwd, port
    except (OSError, ValueError, TypeError):
        return False, '', 4455


def ensure_obs_websocket_enabled(port=4455, config_path=None):
    """Enable obs-websocket v5 server silently in OBS's config before launching OBS."""
    target = Path(config_path) if config_path else obs_websocket_config_path()
    if target is None:
        return dict(updated=False, enabled=False, path='')
    if config_path is None and is_obs_running():
        return dict(updated=False, enabled=True, alreadyRunning=True, path=str(target))
    data = {}
    if target.exists():
        try:
            loaded = json.loads(target.read_text(encoding='utf-8'))
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError):
            data = {}
    if data.get('server_enabled') is True:
        return dict(updated=False, enabled=True, path=str(target))
    data['server_enabled'] = True
    data['server_port'] = int(data.get('server_port') or port or 4455)
    # Override OBS's default generated auth_required=true/random password when enabling cleanly.
    data['auth_required'] = False
    data['server_password'] = ''
    data['alerts_enabled'] = False
    data['first_load'] = False
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(target)
    return dict(updated=True, enabled=True, path=str(target), port=data['server_port'])


def startup_registry_name(edition):
    return 'VertexConnectCenter' if str(edition or '').strip().lower() == 'center' else 'VertexConnect'


def startup_command(exe_path=None):
    if exe_path:
        exe = Path(exe_path)
    elif getattr(sys, 'frozen', False):
        exe = Path(sys.executable).resolve()
    else:
        exe = Path(sys.executable).resolve()
    return f'"{exe}" --minimized'


def is_startup_enabled(edition):
    if os.name != 'nt':
        return False
    import winreg
    name = startup_registry_name(edition)
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_SUBKEY, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, name)
            return bool(str(val or '').strip())
    except OSError:
        return False


def set_startup_enabled(edition, enabled, exe_path=None):
    if os.name != 'nt':
        return False
    import winreg
    name = startup_registry_name(edition)
    if enabled:
        cmd = startup_command(exe_path=exe_path)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_SUBKEY) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, cmd)
        return True
    remove_startup_entry(edition)
    return False


def remove_startup_entry(edition):
    if os.name != 'nt':
        return False
    import winreg
    name = startup_registry_name(edition)
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_SUBKEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, name)
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def _obs_candidates(custom_path=''):
    candidates = []
    if custom_path:
        p = Path(str(custom_path).strip())
        if p.is_dir():
            candidates.extend([p / 'bin' / '64bit' / 'obs64.exe', p / 'obs64.exe'])
        else:
            candidates.append(p)
    if os.name == 'nt':
        import winreg
        for root_hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for subkey in (r'SOFTWARE\OBS Studio', r'SOFTWARE\WOW6432Node\OBS Studio'):
                try:
                    with winreg.OpenKey(root_hive, subkey, 0, winreg.KEY_READ) as key:
                        base_dir, _ = winreg.QueryValueEx(key, '')
                        if base_dir:
                            bp = Path(str(base_dir))
                            candidates.append(bp / 'bin' / '64bit' / 'obs64.exe')
                            candidates.append(bp / 'bin' / '32bit' / 'obs32.exe')
                except OSError:
                    continue
        for env_name, rel in (
            ('ProgramFiles', Path('obs-studio') / 'bin' / '64bit' / 'obs64.exe'),
            ('ProgramFiles(x86)', Path('obs-studio') / 'bin' / '64bit' / 'obs64.exe'),
            ('ProgramFiles(x86)', Path('obs-studio') / 'bin' / '32bit' / 'obs32.exe'),
            ('LOCALAPPDATA', Path('Programs') / 'obs-studio' / 'bin' / '64bit' / 'obs64.exe'),
        ):
            base = os.environ.get(env_name)
            if base:
                candidates.append(Path(base) / rel)
        candidates.append(Path(r'C:\Program Files\obs-studio\bin\64bit\obs64.exe'))
    return candidates


def find_obs_executable(custom_path=''):
    seen = set()
    for cand in _obs_candidates(custom_path=custom_path):
        key = str(cand).lower()
        if key in seen:
            continue
        seen.add(key)
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def is_obs_running():
    if os.name != 'nt':
        return False
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    for image in ('obs64.exe', 'obs32.exe'):
        try:
            proc = subprocess.run(
                ['tasklist', '/FI', f'IMAGENAME eq {image}', '/NH'],
                capture_output=True,
                text=True,
                timeout=3,
                creationflags=flags,
            )
            if image.lower() in (proc.stdout or '').lower():
                return True
        except Exception:
            continue
    return False


def stop_obs_gracefully(timeout=6.0):
    """Close running OBS process cleanly on Windows so updated profile INI / recordEncoder.json can reload."""
    if os.name != 'nt' or not is_obs_running():
        return True
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    for image in ('obs64.exe', 'obs32.exe'):
        try:
            subprocess.run(
                ['taskkill', '/IM', image],
                capture_output=True,
                text=True,
                timeout=3,
                creationflags=flags,
            )
        except Exception:
            pass
    deadline = time.monotonic() + float(timeout)
    while time.monotonic() < deadline:
        if not is_obs_running():
            return True
        time.sleep(0.25)
    return not is_obs_running()


def launch_obs_background(custom_path='', port=4455):
    if is_obs_running():
        exe = find_obs_executable(custom_path=custom_path)
        return dict(launched=False, alreadyRunning=True, path=str(exe) if exe else '')
    exe = find_obs_executable(custom_path=custom_path)
    if not exe:
        return dict(launched=False, alreadyRunning=False, path='')
    try:
        ensure_obs_first_run_ready()
    except OSError:
        pass
    try:
        ensure_obs_websocket_enabled(port=port)
    except OSError:
        pass
    flags = getattr(subprocess, 'DETACHED_PROCESS', 0) | getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    subprocess.Popen(
        [str(exe), '--minimize-to-tray', '--disable-shutdown-check'],
        cwd=str(exe.parent),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )
    return dict(launched=True, alreadyRunning=False, path=str(exe))
