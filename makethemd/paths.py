"""A projekt közös útvonalai. Csak a standard könyvtárat használja: a setup_env még a .venv
előtt, a rendszer Pythonjával is betölti."""
from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
# Az egész projekt (app, OCR, CI) egyetlen Python-verzión fut: erre van wheel minden
# csomagból (PaddlePaddle, PyTorch, pandas 3), így nem kell verziónként más-más build.
PYTHON_VERSION = (3, 12)
OUTPUT_DIR = PROJECT_ROOT / "output"
# A Flet alapból az indított szkript mellett keresné (python -m esetén makethemd/assets).
ASSETS_DIR = PROJECT_ROOT / "assets"
MARKITDOWN_DIR = PROJECT_ROOT / "packages" / "markitdown"
# Helyi, gépenként keletkező adatok (beállítások, OCR-modellek és -cache), gitignore-ban.
LOCAL_DIR = PROJECT_ROOT / ".local"
SETTINGS_PATH = LOCAL_DIR / "settings.json"
OCR_CACHE = LOCAL_DIR / "ocr-cache"

# korábbi verziók a gyökérben tartották ezeket
_LEGACY_LOCATIONS = {
    PROJECT_ROOT / "settings.json": SETTINGS_PATH,
    PROJECT_ROOT / ".ocr-cache": OCR_CACHE,
}


def migrate_legacy_files() -> None:
    """A régi helyükről áthelyezi a beállításokat és az OCR-cache-t a .local mappába."""
    for old, new in _LEGACY_LOCATIONS.items():
        if not old.exists():
            continue
        try:
            if new.is_dir() and not any(new.iterdir()):
                new.rmdir()  # pl. egy tesztfuttatás már létrehozta üresen
            if not new.exists():
                new.parent.mkdir(parents=True, exist_ok=True)
                old.rename(new)
        except OSError:
            pass  # pl. zárolt fájl: a következő indításkor újra próbálkozunk
