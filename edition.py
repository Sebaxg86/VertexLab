"""Product edition: the personal VertexConnect or VertexConnect Center (simulation centers).

Resolution order:
1. ``VERTEX_EDITION`` environment variable (development and tests).
2. ``edition.json`` bundled next to the application by ``tools/build_desktop.py --edition center``.
3. Personal edition by default, so the public product never exposes Center features.
"""
import json
import os
import sys
from pathlib import Path

PERSONAL = 'personal'
CENTER = 'center'
EDITIONS = (PERSONAL, CENTER)


def _bundle_root():
    if getattr(sys, 'frozen', False):
        return Path(getattr(sys, '_MEIPASS', Path(sys.executable).parent))
    return Path(__file__).resolve().parent


def current_edition(root=None):
    override = str(os.environ.get('VERTEX_EDITION') or '').strip().lower()
    if override in EDITIONS:
        return override
    marker = Path(root or _bundle_root()) / 'edition.json'
    try:
        value = str(json.loads(marker.read_text(encoding='utf-8')).get('edition') or '').strip().lower()
        if value in EDITIONS:
            return value
    except (OSError, ValueError, AttributeError):
        pass
    return PERSONAL


def is_center(root=None):
    return current_edition(root) == CENTER
