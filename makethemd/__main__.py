import flet as ft

from makethemd.app import main
from makethemd.paths import ASSETS_DIR

ft.run(main, assets_dir=str(ASSETS_DIR))
