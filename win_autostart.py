"""Windows startup Run registry helpers and silent background OBS launcher."""
import json
import os
import subprocess
import sys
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


def ensure_obs_first_run_ready(config_dir=None):
    """Ensure OBS skips its first-run Auto-Configuration Wizard, enables system tray, and seeds 720p30 Small basic.ini."""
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
        basic_ini = profiles_root / 'Untitled' / 'basic.ini'
        basic_defaults = {
            'Output': {'Mode': 'Simple'},
            'SimpleOutput': {'RecFormat2': 'hybrid_mp4', 'RecQuality': 'Small'},
            'Video': {
                'BaseCX': '1920',
                'BaseCY': '1080',
                'OutputCX': '1280',
                'OutputCY': '720',
                'FPSType': '0',
                'FPSCommon': '30',
            },
        }
        if _ensure_ini_defaults(basic_ini, basic_defaults):
            updated_paths.append(str(basic_ini))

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
