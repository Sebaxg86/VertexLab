"""Windows startup Run registry helpers and silent background OBS launcher."""
import os
import subprocess
import sys
from pathlib import Path

RUN_SUBKEY = r'Software\Microsoft\Windows\CurrentVersion\Run'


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


def launch_obs_background(custom_path=''):
    if is_obs_running():
        exe = find_obs_executable(custom_path=custom_path)
        return dict(launched=False, alreadyRunning=True, path=str(exe) if exe else '')
    exe = find_obs_executable(custom_path=custom_path)
    if not exe:
        return dict(launched=False, alreadyRunning=False, path='')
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
