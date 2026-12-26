# -*- coding: utf-8 -*-
"""PictorSomni dans une fenêtre à part, ouverte par le bouton de Hub.

Le code est redemandé à chaque ouverture : « #hub » dit à la page de ne
rien retenir sur ce PC. Code de sortie 3 = flet-webview pas installé.
"""
import os
import sys

# Linux : seul le client « full » de Flet contient le WebView.
os.environ.setdefault("FLET_DESKTOP_FLAVOR", "full")

import flet as ft  # noqa: E402

import CONSTANTS  # noqa: E402

try:
    from flet_webview import WebView
except ImportError:
    sys.exit(3)

URL = "https://pictorsomni.taild63b02.ts.net:10000/#hub"


async def main(page: ft.Page):
    page.title = "PictorSomni"
    page.padding = 0
    page.bgcolor = CONSTANTS.COLOR_DARK
    page.window.width, page.window.height = 1280, 860
    page.add(WebView(url=URL, expand=True,
                     bgcolor=CONSTANTS.COLOR_DARK))
    await page.window.center()
    await page.window.to_front()


if __name__ == "__main__":
    ft.run(main)
