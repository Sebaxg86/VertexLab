"""Build the Windows companion plus its shared offline web interface."""
import argparse
import json
import subprocess
import sys
import shutil
from importlib.metadata import distribution
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from edition import CENTER, EDITIONS, PERSONAL


def main():
    parser = argparse.ArgumentParser(description='Build VertexConnect desktop bundle')
    parser.add_argument(
        '--edition',
        choices=EDITIONS,
        default=PERSONAL,
        help='Product edition to bundle: personal (default) or center.',
    )
    args = parser.parse_args()

    if sys.platform != 'win32':
        raise SystemExit('Build VertexConnect on Windows')

    licenses = ROOT / 'build' / 'licenses'
    licenses.mkdir(parents=True, exist_ok=True)
    for name in ['pywebview', 'pystray', 'Pillow', 'pythonnet', 'clr_loader', 'cffi',
                 'websocket-client', 'bottle', 'proxy_tools', 'typing_extensions', 'six', 'pycparser']:
        package = distribution(name)
        for file in package.files or []:
            if file.name.lower().startswith(('license', 'copying')):
                destination = licenses / name / file.name
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(package.locate_file(file), destination)
    python_license = Path(sys.base_prefix) / 'LICENSE.txt'
    if python_license.exists():
        shutil.copy2(python_license, licenses / 'Python-LICENSE.txt')

    exe_name = 'VertexConnectCenter' if args.edition == CENTER else 'VertexConnect'
    command = [
        sys.executable, '-m', 'PyInstaller', '--noconfirm', '--windowed', '--onedir',
        '--name', exe_name, '--icon', str(ROOT / 'public/vertexlab.ico'),
        '--distpath', str(ROOT / 'dist'), '--workpath', str(ROOT / 'build'),
        '--specpath', str(ROOT / 'build'),
        '--collect-all', 'webview', '--collect-all', 'pystray', '--collect-submodules', 'sims',
        '--collect-submodules', 'websocket',
        '--hidden-import', 'pystray._win32',
        '--add-data', f'{licenses}:licenses',
    ]
    if args.edition == CENTER:
        edition_marker = ROOT / 'build' / 'edition.json'
        edition_marker.parent.mkdir(parents=True, exist_ok=True)
        edition_marker.write_text(json.dumps({'edition': CENTER}), encoding='utf-8')
        command += ['--add-data', f'{edition_marker}:.']
    else:
        command += ['--exclude-module', 'center_hub']

    for name in ['public', 'cars.json', 'car-brands.json', 'THIRD_PARTY_NOTICES.md']:
        command += ['--add-data', f'{ROOT/name}:.'] if name != 'public' else ['--add-data', f'{ROOT/name}:public']

    subprocess.run(command + [str(ROOT / 'vertexconnect.py')], cwd=ROOT, check=True)
    print(f'Build ready: dist/{exe_name}/{exe_name}.exe')


if __name__ == '__main__':
    main()
