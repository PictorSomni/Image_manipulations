# -*- coding: utf-8 -*-
"""
Hub — Application unifiée (remplace à terme Dashboard + SidePanel).

Coquille adaptative construite sur le cerveau partagé de Data/ :
  - Rail gauche  : surfaces interchangeables (Fichiers, Liste, IA, Notes).
  - Centre       : la surface active remplit la fenêtre.
  - Rail droit   : Actions -> overlay plein écran.
  - Barre d'état : Terminal (centre), curseur Taille des vignettes (droite).

Voir docs/HUB_SPEC.md pour la vision complète. Étape 1 : coquille + surface
Fichiers minimale (parcourir + lister). Les autres surfaces sont des
placeholders structurés, remplis incrémentalement.

Lançable indépendamment ou depuis les anciennes apps.
"""


import asyncio
import shlex
import base64
import concurrent.futures
import datetime
import hashlib
import importlib.machinery
import importlib.util
import collections
import io
import json
import math
import colorsys
import os
import unicodedata
if os.environ.get("HUB_APP"):
    # Hub compilé : ne pas léguer PYTHONHOME/PYTHONPATH du Python embarqué
    # aux outils lancés avec le Python de la machine ("bad magic number").
    for _v in ("PYTHONHOME", "PYTHONPATH", "PYTHONNOUSERSITE"):
        os.environ.pop(_v, None)
import random
import re
import time
import platform
import subprocess
import sys
import shutil
import tempfile
import itertools
import threading
import webbrowser
import zipfile
from types import SimpleNamespace

if sys.platform.startswith("linux") and not os.environ.get("HUB_APP"):
    # Seul le client « full » de Flet affiche une page web (PictorSomni).
    os.environ.setdefault("FLET_DESKTOP_FLAVOR", "full")
import flet as ft
import flet.canvas as ftcv
try:
    from flet_webview import WebView
except ImportError:   # Hub compilé avant Flet 1.2
    WebView = None
from flet.messaging import flet_socket_server as _fss


def _thread_safe_send(orig, loop={}):
    """Flet 1.1.4 : page.update() depuis un thread met le message dans une
    asyncio.Queue sans réveiller la boucle, il ne part qu'au prochain
    clic (écrans vides, réponse IA bloquée — retour user). On la
    réveille. ponytail: à retirer si Flet corrige send_message."""
    def send(self, message):
        orig(self, message)  # encodé ici : différer = crash (dict modifié)
        try:
            loop["l"] = asyncio.get_running_loop()
        except RuntimeError:
            ev = loop.get("l")
            if ev is not None and not ev.is_closed():
                ev.call_soon_threadsafe(lambda: None)  # réveil seul
    return send


_fss.FletSocketServer.send_message = _thread_safe_send(
    _fss.FletSocketServer.send_message)
import flet_code_editor as fce
from PIL import Image as PILImage, ImageDraw as PILImageDraw, ImageOps as PILImageOps

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "Data"))
import CONSTANTS
import hub_theme
hub_theme.apply()   # avant tout module qui lit CONSTANTS.COLOR_*
import hub_toasts
import ui_helpers
import image_ops
import ai_ops
import thumb_cache
import auto_update
import notion_rest
import meta_ai
import credentials
import mtp_devices
import rss_feeds
import hub_sync
import hub_secours
import hub_notes
import hub_ia_chat
import hub_ia_gallery
import hub_actus
import hub_kanban
import hub_mails
import hub_depot
import hub_agenda
from ai_tools import (
    _backup_file, _folder_create_file, _md_dark, _copy_scored_photos,
    _format_ai_conversation, _MicRecorder, _gemini_transcribe_audio,
    _gemini_generate_image, _gemini_refine_image_prompt, _gemini_tts_stream,
    _gemini_live_tts_stream,
)


# ── Surfaces déclarées une fois : clé, libellé, icône ────────────────────
SURFACES = [
    ("files", "Fichiers", ft.Icons.PHOTO_LIBRARY_OUTLINED),
    # Même ordre que l'app mobile (retour user), Fichiers en tête.
    ("kanban", "Tâches",  ft.Icons.VIEW_KANBAN_OUTLINED),
    ("agenda", "Agenda",  ft.Icons.CALENDAR_MONTH_OUTLINED),
    ("briefing", "Briefing", ft.Icons.WB_SUNNY_OUTLINED),
    ("liste", "Liste",    ft.Icons.LIST_ALT_OUTLINED),
    ("ia",    "IA",       ft.Icons.SMART_TOY_OUTLINED),
    # Actus déplacé dans PictorSomni (app perso, 2026-12-14) : masqué.
    # ("actus", "Actus",    ft.Icons.RSS_FEED_OUTLINED),
    # Bloc-notes retiré du rail (retour user) : accessible en bandeau
    # depuis la barre du bas (notes_panel), plus en surface plein écran —
    # cf. bouton Notes de la statusbar.
]

PICTOR_URL = "https://pictorsomni.taild63b02.ts.net:10000/#hub"
PICTOR_FLAG = CONSTANTS.state_file(".hub_pictor")

# Hauteur de fenêtre en mode bandeau (strip mode) — juste assez pour la
# barre de titre. Même valeur que Dashboard.pyw (CONSTANTS.WDA_HEIGHT) :
# 64 tronquait les boutons tactiles (HUB_TITLEBAR_TAP_HEIGHT=48 + bordure)
# une fois la fenêtre réduite à cette hauteur (retour user).
STRIP_HEIGHT = CONSTANTS.WDA_HEIGHT

# Mêmes fichiers que Dashboard.pyw (racine du repo) : dossiers récents et
# favoris partagés, pas de nouvel emplacement vide pour l'utilisateur.
_APP_DIR = os.path.dirname(os.path.abspath(__file__))
_RECENT_FILE = CONSTANTS.state_file(".recent_folders.json")
_FAVORITES_FILE = CONSTANTS.state_file(".favorites.json")
_OPEN_TABS_FILE = CONSTANTS.state_file(".open_tabs.json")
# Présent = mode tactile (glisser-déposer coupé, le doigt fait défiler).
_TOUCH_MODE_FILE = CONSTANTS.state_file(".touch_mode")
_KANBAN_CACHE_FILE = CONSTANTS.state_file(".kanban_cache.json")
# Corbeille locale des tâches (retour user : historique Notion payant
# au-delà de quelques jours) — jamais purgée automatiquement.
_KANBAN_TRASH_FILE = CONSTANTS.state_file(".kanban_trash.json")
_KANBAN_TRASH_DAYS = 365  # purge auto au-delà (retour user)
# Ordre manuel des cartes (glisser-déposer) : l'API Notion n'expose pas
# l'ordre manuel d'une vue, donc gardé localement (liste de page_id).
_KANBAN_ORDER_FILE = CONSTANTS.state_file(".kanban_order.json")
_AGENDA_CACHE_FILE = CONSTANTS.state_file(".agenda_cache.json")
_KANBAN_SETTINGS_FILE = CONSTANTS.state_file(".kanban_settings.json")
_FORBIDDEN_IMAGE_PREFIXES = ("DSC", "IMG", "NZ6")
_FORBIDDEN_IMAGE_SUFFIXES = (".ini", ".db", ".json", ".txt", ".xml", ".html", ".htm", ".zip", ".md", ".pdf")


def _is_hidden_entry(entry):
    """Élément caché : nom en ".xxx" (Linux/macOS), attribut "caché"
    Windows, ou drapeau UF_HIDDEN macOS (ex. ~/Library)."""
    if entry.name.startswith("."):
        return True
    try:
        st = entry.stat(follow_symlinks=False)
    except OSError:
        return False
    return bool(getattr(st, "st_file_attributes", 0) & 0x2   # HIDDEN
                or getattr(st, "st_flags", 0) & 0x8000)      # UF_HIDDEN


# Persistance JSON partagée avec ai_tools.py (historique de conversation) :
# lecture tolérante, écriture atomique, échec rapporté au terminal intégré
# via le hook branché dans main(). Cf. CONSTANTS §13bis.
_load_json = CONSTANTS.load_json

# Copie sur le Pi (hub_sync) des caches Tâches/Agenda + corbeille et ordre
# des cartes (retour user : secours si Notion tombe, et corbeille/ordre
# identiques sur toutes les machines). Notion reste la source des cartes.
# ponytail: récupéré une fois au démarrage, dernier qui écrit gagne.
_HUB_SYNCED = {_KANBAN_CACHE_FILE: "kanban", _KANBAN_TRASH_FILE: "corbeille",
               _KANBAN_ORDER_FILE: "kanban_ordre",
               _AGENDA_CACHE_FILE: "agenda"}


def _save_json(path, data):
    ok = CONSTANTS.save_json(path, data)
    name = _HUB_SYNCED.get(path)
    if ok and name and hub_sync.available():
        def _push():
            try:
                if name == "corbeille":
                    _push_trash(data)
                else:
                    hub_sync.put(name, data)
            except Exception:
                pass  # Notion reste la source, prochaine écriture rattrape
        threading.Thread(target=_push, daemon=True).start()
    return ok


def _push_trash(local):
    """Corbeille : fusion avec celle du Pi au lieu de l'écraser."""
    live = [r["page_id"] for r in _load_json(_KANBAN_CACHE_FILE, [])]
    merged = hub_sync.merge_trash(local, hub_sync.get("corbeille"), live)
    hub_sync.put("corbeille", merged)
    if merged != local:
        CONSTANTS.save_json(_KANBAN_TRASH_FILE, merged)


def _hub_sync_pull_all():
    if not hub_sync.available():
        return

    def _pull(item):
        path, name = item
        try:
            data = hub_sync.get(name, timeout=3)
        except Exception:
            return
        if name == "corbeille":
            try:
                _push_trash(_load_json(path, []))
            except Exception:
                pass  # Pi lent ou hors ligne : prochaine synchro
            return
        if data is None:
            local = _load_json(path, None)
            if local is not None:
                _save_json(path, local)  # 1re fois : amorce le Pi
        elif data != _load_json(path, None):
            CONSTANTS.save_json(path, data)

    with concurrent.futures.ThreadPoolExecutor(len(_HUB_SYNCED)) as pool:
        list(pool.map(_pull, _HUB_SYNCED.items()))
_save_error_hook = CONSTANTS.save_error_hook


def _load_recent():
    # Pas de filtrage os.path.isdir() ici : cette fonction est appelée
    # depuis _add_recent() à CHAQUE navigation (donc sur le thread
    # principal, en synchrone) — vérifier l'existence de chaque dossier
    # récent y bloquait toute navigation, et l'ouverture du menu "Ouvrir",
    # plusieurs secondes dès qu'un des anciens dossiers pointe vers un
    # partage réseau/NAS temporairement injoignable (retour user). Le
    # nettoyage des entrées mortes se fait en arrière-plan côté menu
    # (_build_open_menu), pas ici.
    return [p for p in _load_json(_RECENT_FILE, []) if isinstance(p, str)]


def _save_recent(folders):
    return _save_json(_RECENT_FILE, folders[:10])


def _add_recent(path):
    recents = _load_recent()
    path = os.path.normpath(path)
    if path in recents:
        recents.remove(path)
    recents.insert(0, path)
    _save_recent(recents)


def _load_open_tabs():
    # Onglets multi-dossiers (retour user : les dossiers laissés ouverts
    # volontairement — en cours de travail — ne doivent pas se perdre à
    # chaque redémarrage/mise à jour de l'app). Tolérant comme les autres
    # lecteurs JSON de ce fichier : une entrée invalide ne casse pas le
    # chargement des autres.
    data = _load_json(_OPEN_TABS_FILE, {})
    if not isinstance(data, dict):
        return [], 0
    folders = [p for p in data.get("folders", []) if isinstance(p, str)]
    active = data.get("active", 0)
    return folders, active if isinstance(active, int) else 0


def _save_open_tabs(folders, active):
    return _save_json(_OPEN_TABS_FILE, {"folders": folders, "active": active})


def _load_favorites():
    result = []
    for item in _load_json(_FAVORITES_FILE, []):
        if isinstance(item, str):
            result.append({"path": item, "label": ""})
        elif isinstance(item, dict) and "path" in item:
            result.append({"path": item["path"],
                           "label": item.get("label", "")})
    return result


def _save_favorites(favorites):
    return _save_json(_FAVORITES_FILE, favorites)


# Même fichier que Dashboard.pyw:280 (open_with_config_file_path) : la
# liste de programmes "Ouvrir avec" est partagée entre les deux apps.
_OPEN_WITH_FILE = os.path.join(_APP_DIR, "open_with.json")


def _load_open_with_programs():
    return [p for p in _load_json(_OPEN_WITH_FILE, [])
            if isinstance(p, dict) and "label" in p and "exe" in p]


def _save_open_with_programs(programs):
    return _save_json(_OPEN_WITH_FILE, programs)


_ORDER_FILE = CONSTANTS.state_file(".order.json")


def _load_order():
    # photo (chemin absolu) -> {format: nombre} — plusieurs formats possibles
    # par photo (un client veut parfois la même image en plusieurs tailles).
    try:
        return {p: {fmt: int(n) for fmt, n in v.items() if int(n) > 0}
                for p, v in _load_json(_ORDER_FILE, {}).items()
                if isinstance(v, dict)}
    except Exception:
        return {}


def _save_order(order):
    return _save_json(_ORDER_FILE, order)


# Même fichier que Dashboard.pyw:310 (recadrage_auto_config_path) : le
# dernier format utilisé pour "Recadrage automatique" est partagé.
_CROP_AUTO_FILE = CONSTANTS.state_file(".recadrage_auto_config.json")


def _load_crop_auto_config():
    return _load_json(_CROP_AUTO_FILE, {})


def _save_crop_auto_config(config):
    return _save_json(_CROP_AUTO_FILE, config)


# Côté mesuré à la conversion d'un PDF : "court", "long" ou
# "origine" (taille inchangée).

_ORDER_BW_FILE = CONSTANTS.state_file(".order_bw.json")


def _load_order_bw():
    # photo (chemin absolu) -> True si la commande doit être tirée en N&B.
    # Fichier séparé de .order.json : {format: nombre} n'a pas de place
    # naturelle pour un booléen sans fausser _order_lines/_order_totals.
    try:
        return {p: bool(v)
                for p, v in _load_json(_ORDER_BW_FILE, {}).items() if v}
    except Exception:
        return {}


def _save_order_bw(order_bw):
    return _save_json(_ORDER_BW_FILE, order_bw)


_montage_module_cache = {}


def _load_montage_module():
    """Charge dynamiquement "Montage collage.py" (espace dans le nom, donc
    pas importable via `import` classique — même chargeur que
    test_montage_collage.py) pour réutiliser compute_layout/render_montage
    côté aperçu : l'aperçu affiché dans le dialogue et le rendu final du
    subprocess passent alors par exactement le même code de placement."""
    if "mod" not in _montage_module_cache:
        path = os.path.join(_APP_DIR, "Data", "Montage collage.py")
        spec = importlib.util.spec_from_loader(
            "montage_collage",
            importlib.machinery.SourceFileLoader("montage_collage", path))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _montage_module_cache["mod"] = module
    return _montage_module_cache["mod"]


def _lower_thread_priority():
    """Priorité basse pour un thread de fond (génération de miniatures) :
    la machine doit d'abord servir Hub (et le reste du système), les
    miniatures se remplissent avec le temps CPU restant — un dossier de
    plusieurs milliers de SVG (ex. un set d'émojis) ralentissait TOUTE la
    machine, pas seulement Hub (retour user). Best-effort : silencieux si
    l'API n'est pas dispo (permissions, plateforme non gérée...).
    """
    try:
        system = platform.system()
        if system == "Windows":
            import ctypes
            kernel32 = ctypes.windll.kernel32
            # GetCurrentThread() renvoie un HANDLE (64 bits sur Windows
            # x64) : sans ces restype/argtypes, ctypes le tronque en int
            # 32 bits et SetThreadPriority échoue silencieusement avec un
            # handle invalide.
            kernel32.GetCurrentThread.restype = ctypes.c_void_p
            kernel32.SetThreadPriority.argtypes = [ctypes.c_void_p, ctypes.c_int]
            THREAD_PRIORITY_LOWEST = -2
            handle = kernel32.GetCurrentThread()
            kernel32.SetThreadPriority(handle, THREAD_PRIORITY_LOWEST)
        elif system == "Darwin":
            # nice() est par PROCESSUS sur macOS (contrairement à Linux) —
            # l'appeler ici baisserait Hub entier, pas juste ce thread. La
            # QoS class est, elle, bien par thread (API Grand Central
            # Dispatch) : c'est l'équivalent correct côté macOS.
            import ctypes
            libc = ctypes.CDLL("/usr/lib/libSystem.dylib")
            QOS_CLASS_BACKGROUND = 0x09
            libc.pthread_set_qos_class_self_np(QOS_CLASS_BACKGROUND, 0)
        else:
            # Linux : chaque thread noyau a sa propre valeur nice, l'appel
            # n'affecte donc que le thread appelant.
            os.nice(10)
    except Exception:
        pass


# Champ texte avec le focus : Ctrl+C/V/X/A y restent du texte, pas des
# fichiers (retour user : notes, mails…). Tout ft.TextField le signale.
_TEXT_FOCUS = {}  # id -> champ
_TEXT_FOCUS_AT = {}  # id -> instant du focus
# Clic hors du champ : main() décide (clic dans Fichiers = rend le
# focus aux fichiers, retour user : Ctrl+C/V morts après un clic).
_TAP_OUTSIDE = {"fn": None}
_TextFieldInit = ft.TextField.__init__


def _with_press_pulse(cls, low=0.88):
    """Boutons qui « s'enfoncent » au clic, avant même que l'action
    finisse (retour user : réponse immédiate partout)."""
    init = cls.__init__

    def _init(self, *args, **kwargs):
        cb = kwargs.get("on_click")
        if cb is not None:
            def _click(e, cb=cb):
                self.scale = low
                try:
                    self.update()
                    self.page.run_task(_release)
                except Exception:
                    pass
                return cb(e)

            async def _release():
                await asyncio.sleep(0.09)
                self.scale = 1
                try:
                    self.update()
                except Exception:
                    pass
            if asyncio.iscoroutinefunction(cb):
                async def _aclick(e, cb=cb):
                    _click(e, cb=lambda _e: None)
                    return await cb(e)
                kwargs["on_click"] = _aclick
            else:
                kwargs["on_click"] = _click
            kwargs.setdefault("animate_scale", ft.Animation(
                110, ft.AnimationCurve.EASE_OUT))
        init(self, *args, **kwargs)
    cls.__init__ = _init


for _cls in (ft.IconButton, ft.Button, ft.FilledButton, ft.TextButton,
             ft.OutlinedButton, ft.FilledTonalButton):
    _with_press_pulse(_cls)


def _seg_contrast(cls=ft.CupertinoSlidingSegmentedButton):
    """Segment choisi : texte foncé en gras sur la pastille claire,
    partout (retour user : blanc sur bleu clair illisible)."""
    def before_update(self):
        for i, c in enumerate(self.controls or []):
            if isinstance(c, ft.Text):
                sel = i == self.selected_index
                c.color = (CONSTANTS.COLOR_DARK if sel
                           else CONSTANTS.COLOR_WHITE)
                c.weight = ft.FontWeight.W_700 if sel else None
    cls.before_update = before_update
    init = cls.__init__

    def _init(self, *args, **kwargs):
        user = kwargs.get("on_change")

        if asyncio.iscoroutinefunction(user):
            async def _on_change(e):
                await user(e)
                e.control.update()
        else:
            def _on_change(e):
                if user:
                    user(e)
                e.control.update()
        kwargs["on_change"] = _on_change
        init(self, *args, **kwargs)
    cls.__init__ = _init


_seg_contrast()


def _text_field_init(self, *args, **kwargs):
    on_focus, on_blur = kwargs.pop("on_focus", None), kwargs.pop(
        "on_blur", None)
    on_out = kwargs.pop("on_tap_outside", None)

    def _out(e, cb=on_out):
        if _TAP_OUTSIDE["fn"]:
            _TAP_OUTSIDE["fn"](self)
        if cb:
            cb(e)

    def _focus(e, cb=on_focus):
        _TEXT_FOCUS[id(self)] = self
        _TEXT_FOCUS_AT[id(self)] = time.monotonic()
        if cb:
            cb(e)

    def _blur(e, cb=on_blur):
        _TEXT_FOCUS.pop(id(self), None)
        if cb:
            cb(e)
    _TextFieldInit(self, *args, on_focus=_focus, on_blur=_blur,
                   on_tap_outside=_out, **kwargs)


# ponytail: un on_focus/on_blur réassigné après coup court-circuite ce
# suivi pour ce champ ; passer par le constructeur.
ft.TextField.__init__ = _text_field_init


def _TEXT_FOCUS_ONLY(field):
    return _text_focused() and all(
        f is field for f in _TEXT_FOCUS.values())


def _text_focused():
    """Un champ a-t-il encore le focus ? Un champ fermé ou masqué sans
    on_blur (volet mail refermé…) bloquait Ctrl+V à vie (retour user)."""
    for key, field in list(_TEXT_FOCUS.items()):
        c = field
        try:
            while c is not None and c.visible is not False:
                c = c.parent
            alive = c is None and field.page is not None
        except Exception:
            alive = False
        if not alive:
            _TEXT_FOCUS.pop(key, None)
    return bool(_TEXT_FOCUS)


def main(page: ft.Page):
    credentials.export_env()
    CONSTANTS.attach_error_copy_snackbar(page)

    def _run_task(fn, *args):
        # Remplace TOUS les _run_task() de ce fichier (retour user,
        # suite au crash CONSTANTS.py/Hub.pyw:1117 du 2026-08-28) :
        # _run_task() lève RuntimeError("attempt to fetch destroyed
        # session") si la fenêtre s'est fermée entre-temps — surtout
        # visible depuis un thread d'arrière-plan (copie, suppression,
        # miniatures...) qui continue de tourner après la fermeture.
        # Un seul point de garde plutôt qu'un try/except à chacun des
        # ~60 appels du fichier.
        try:
            return page.run_task(fn, *args)
        except Exception:
            return None
    # ─── Couleurs (rôles sémantiques, cf. CONSTANTS §3bis) ───────────────
    DARK       = CONSTANTS.COLOR_DARK
    BACKGROUND = CONSTANTS.COLOR_BACKGROUND
    GREY       = CONSTANTS.COLOR_GREY
    WHITE      = CONSTANTS.COLOR_WHITE
    ORANGE     = CONSTANTS.COLOR_ORANGE
    BLUE       = CONSTANTS.COLOR_BLUE
    YELLOW     = CONSTANTS.COLOR_YELLOW
    RED        = CONSTANTS.COLOR_RED
    VIOLET     = CONSTANTS.COLOR_VIOLET
    GREEN      = CONSTANTS.COLOR_GREEN
    HOVER_YELLOW = CONSTANTS.COLOR_HOVER_YELLOW
    BLUE_LIGHT = CONSTANTS.COLOR_BLUE_LIGHT
    BLUE_DARK  = CONSTANTS.COLOR_BLUE_DARK
    VIOLET_LIGHT = CONSTANTS.COLOR_PINK
    PINK       = CONSTANTS.COLOR_PINK
    MINT       = CONSTANTS.COLOR_MINT
    YELLOW_GREEN = CONSTANTS.COLOR_YELLOW_GREEN
    LIGHT_GREY = CONSTANTS.COLOR_LIGHT_GREY
    CARAMEL    = CONSTANTS.COLOR_CARAMEL
    MAGENTA    = CONSTANTS.COLOR_MAGENTA
    ICON_ACTION = CONSTANTS.ICON_ACTION
    # Base des états actifs (teinte foncée) : varie avec le thème.
    ACTIVE_BASE = hub_theme.hex_("#1a1e26")

    def _empty_state(icon, text, color=BLUE):
        """Écran vide accueillant : grosse icône pâle qui apparaît en
        douceur, plutôt qu'une ligne de texte (retour user)."""
        box = ft.Container(
            ft.Column([ft.Icon(icon, size=72,
                               color=ft.Colors.with_opacity(0.35, color)),
                       ft.Text(text, size=CONSTANTS.TEXT_LG,
                               color=ft.Colors.with_opacity(0.7, color))],
                      horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                      spacing=8, tight=True),
            alignment=ft.Alignment.CENTER, padding=ft.Padding(0, 60, 0, 60),
            scale=0.9, animate_scale=ft.Animation(
                350, ft.AnimationCurve.EASE_OUT_BACK))

        def _grow():
            time.sleep(0.05)
            box.scale = 1
            try:
                box.update()
            except Exception:
                pass
        threading.Thread(target=_grow, daemon=True).start()
        return box

    # Boutons du bas des dialogues, un seul style partout (retour user :
    # cohérence entre onglets). Ordre : danger à gauche, annuler, action
    # principale tout à droite.
    DLG_BTN_COLORS = {"primary": BLUE, "cancel": BLUE_DARK, "danger": RED}

    def _dialog(title=None, bar_color=None, **kwargs):
        """ft.AlertDialog avec barre colorée en haut (couleur de l'onglet
        actif), comme les onglets et les bandeaux (retour user)."""
        color = bar_color or SURFACE_ACCENT.get(state.get("surface"), BLUE)
        if isinstance(title, ft.Text):
            # Même taille de titre que les bandeaux et onglets.
            title.size = CONSTANTS.TEXT_LG
            title.color = color
            title.weight = ft.FontWeight.W_500
        if title is not None:
            title = ft.Column([
                ft.Container(height=6, bgcolor=color),
                ft.Container(title, padding=ft.Padding(24, 16, 24, 0)),
            ], spacing=0, tight=True,
               horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
            kwargs.setdefault("title_padding", 0)
        kwargs.setdefault("clip_behavior", ft.ClipBehavior.ANTI_ALIAS)
        # Halo Cinéma : bord fin et ombre teintée de la barre de titre.
        kwargs.setdefault("shape", ft.RoundedRectangleBorder(
            radius=CONSTANTS.BUTTON_RADIUS * 2,
            side=ft.BorderSide(1, ft.Colors.with_opacity(0.6, color))))
        kwargs.setdefault("shadow_color",
                          ft.Colors.with_opacity(0.45, color))
        kwargs.setdefault("elevation", 28)
        # Fermeture par clic extérieur / Échap : resynchronise le flou.
        user_dismiss = kwargs.pop("on_dismiss", None)

        def _on_dismiss(e):
            if user_dismiss:
                user_dismiss(e)
            page.update()
        return ft.AlertDialog(title=title, on_dismiss=_on_dismiss, **kwargs)

    def _surface_title(label, key):
        # Titre dans la couleur de la barre de l'onglet (retour user).
        return ft.Text(label, size=CONSTANTS.TEXT_LG,
                       color=SURFACE_ACCENT[key],
                       weight=ft.FontWeight.W_500, no_wrap=True)

    def _dlg_btn(label, kind="primary", color=None, **kwargs):
        # Coins légèrement arrondis (pas en pilule), comme les pastilles.
        # Thème Cinéma : primaire lumineux, les autres bordés.
        return ft.Button(label, style=ui_helpers.cine_button_style(
            color or DLG_BTN_COLORS[kind],
            # Couleur imposée = bouton secondaire bordé : un seul
            # principal par dialogue (retour user).
            primary=kind == "primary" and color is None),
            **kwargs)

    # Base Notion "Tâches" (page "Travail") — cf. surface Kanban plus bas.
    KANBAN_DATA_SOURCE = "collection://34f4c64b-5c00-4415-99cb-76234faecef1"
    KANBAN_ETATS = [
        ("À faire", BLUE), ("En cours / en attente", VIOLET),
        ("Terminé", GREEN), ("A commander", YELLOW), ("Commandé", ORANGE),
    ]
    # "Pas de projet" en premier (retour user) : nouvel état par défaut
    # côté Notion pour les tâches qui n'ont pas de volet projet — remplace
    # le "(vide)" générique, affiché comme les autres valeurs.
    KANBAN_PROJET_OPTIONS = ["Pas de projet", "Faire projet", "Projet envoyé",
                             "Projet validé", "Fichiers prêts"]
    KANBAN_PAYE_OPTIONS = ["Non payé", "Payé"]
    # Propriété Notion renommée "Prévenir ?" (retour user), défaut
    # "Viendra d'office". Couleurs = celles de Notion.
    KANBAN_PREVENU_OPTIONS = ["Appeler quand prêt", "Pas de messagerie",
                              "Viendra d'office", "Prévenu"]
    KANBAN_ETAT_COLORS = dict(KANBAN_ETATS)

    # Une couleur "primaire" par onglet du rail (retour user, même principe
    # que Terminal=GREEN / Notes=VIOLET / Actions=ORANGE en barre du
    # bas) — sert à la fois au surlignage de l'onglet actif et aux actions
    # principales de la surface correspondante.
    # Hauteur commune des barres de titre des onglets (retour user).
    TOOLBAR_H = 60

    SURFACE_ACCENT = {"files": BLUE, "liste": PINK, "kanban": MINT,
                      "ia": YELLOW, "actus": LIGHT_GREY,
                      "agenda": YELLOW_GREEN, "briefing": ORANGE,
                      "pictor": VIOLET}

    # Couleur par valeur, comme dans Notion (cf. _kanban_prop_menu).
    KANBAN_PROJET_COLORS = {"Pas de projet": LIGHT_GREY, "Faire projet": BLUE,
                            "Projet envoyé": YELLOW, "Projet validé": VIOLET,
                            "Fichiers prêts": VIOLET}
    KANBAN_PAYE_COLORS = {"Non payé": RED, "Payé": GREEN}
    KANBAN_PREVENU_COLORS = {"Appeler quand prêt": BLUE,
                             "Pas de messagerie": ORANGE,
                             "Viendra d'office": PINK,
                             "Prévenu": GREEN}

    # ─── Fenêtre ─────────────────────────────────────────────────────────
    page.title      = "Hub"
    page.theme_mode = ft.ThemeMode.DARK
    # Français de Belgique imposé (retour user : sur un Mac en anglais US,
    # le calendrier commençait le dimanche).
    page.locale_configuration = ft.LocaleConfiguration(
        supported_locales=[ft.Locale("fr", "BE")],
        current_locale=ft.Locale("fr", "BE"))
    # Même arrondi sur tous les boutons (retour user).
    _btn_style = ft.ButtonStyle(shape=ft.RoundedRectangleBorder(
        radius=CONSTANTS.BUTTON_RADIUS))
    # Liseré fin et léger : les boutons se lisent comme des boutons
    # (retour user).
    _btn_outlined = ft.ButtonStyle(
        shape=ft.RoundedRectangleBorder(radius=CONSTANTS.BUTTON_RADIUS),
        side=ft.BorderSide(1, ft.Colors.with_opacity(0.14, "#FFFFFF")))
    # Flou derrière tous les dialogues (retour user, même flou que
    # ui_helpers.busy_veil) : AlertDialog n'a pas de flou de barrière, donc
    # une couche floutée en fond d'overlay, synchronisée à chaque
    # page.update() selon qu'un dialogue est ouvert.
    # + voile 0.35 : avec la barrière des dialogues (noir 54 %) ≈ 0.7,
    # même noirceur que busy_veil (retour user).
    _dialog_blur = ft.Container(blur=14, visible=False,
                                bgcolor=ft.Colors.with_opacity(0.35, "black"),
                                left=0, top=0, right=0, bottom=0)
    page.overlay.append(_dialog_blur)
    # Une seule mise à jour Flet à la fois : deux fils qui comparent la page
    # en même temps envoyaient un état corrompu → colonnes vides, écran
    # figé jusqu'à la relance (retour user).
    _patch_lock = threading.RLock()
    _patch_control = page.session.patch_control

    def _patch_one_by_one(*args, **kwargs):
        with _patch_lock:
            return _patch_control(*args, **kwargs)
    page.session.patch_control = _patch_one_by_one
    _page_update = page.update

    def _update_with_blur(*controls):
        on = any(isinstance(o, ft.AlertDialog) and o.open
                 for o in page.overlay)
        if _dialog_blur.visible != on:
            _dialog_blur.visible = on
            if controls:
                controls = (*controls, _dialog_blur)
        try:
            _page_update(*controls)
        except RuntimeError:
            # ponytail: course Flet (un thread modifie un contrôle pendant
            # le diff, « dictionary changed size ») → on retente une fois.
            _page_update(*controls)
    object.__setattr__(page, "update", _update_with_blur)

    page.dark_theme = page.theme = hub_theme.theme_extras(ft.Theme(
        button_theme=ft.ButtonTheme(style=_btn_outlined),
        icon_button_theme=ft.IconButtonTheme(style=_btn_style),
        outlined_button_theme=ft.OutlinedButtonTheme(style=_btn_style),
        text_button_theme=ft.TextButtonTheme(style=_btn_style),
        filled_button_theme=ft.FilledButtonTheme(style=_btn_outlined),
        segmented_button_theme=ft.SegmentedButtonTheme(style=_btn_style)))
    page.bgcolor    = BACKGROUND
    hub_theme.backdrop(page)
    page.padding    = 0
    page.window.title_bar_hidden         = True
    page.window.title_bar_buttons_hidden = True
    page.window.width  = CONSTANTS.WINDOW_WIDTH
    page.window.height = CONSTANTS.WINDOW_HEIGHT
    # macOS ignore `maximized=True` tant que la fenêtre n'est pas encore
    # affichée -> False ici, True après coup (cf. _delayed_maximize plus
    # bas), même séquence que Dashboard.pyw:183-186/10874-10883.
    if platform.system() == "Darwin" and CONSTANTS.MAXIMIZED:
        page.window.maximized = False
    else:
        page.window.maximized = CONSTANTS.MAXIMIZED
    _run_task(page.window.to_front)

    # ─── État partagé ────────────────────────────────────────────────────
    _DEFAULT_THUMB_SIZE = 159    # 30% du curseur (min=90, max=320)
    _DEFAULT_FONT_SIZE = CONSTANTS.TERMINAL_FONT_SIZE
    state = {"surface": "files", "folder": None, "view": "grid",
             "thumb_size": _DEFAULT_THUMB_SIZE, "thumb_token": 0,
             "font_size": _DEFAULT_FONT_SIZE,   # taille de texte IA/Bloc-notes
             "sort": "date", "search": "", "only_selected": False,
             "last_selected": None, "thumb_fit": "contain",
             # Masque les éléments cachés (retour user : dossier perso du
             # Pi / macOS illisible avec tous les ".xxx"). Actif par
             # défaut, comme le Finder et l'Explorateur.
             "hide_hidden": True,
             # Tarif partagé avec Recadrage manuel.pyw et kiosk_flet.pyw
             # (propagé via TARIFF_TYPE au lancement) : un seul switch ici
             # au lieu d'un réglage dupliqué dans chaque outil.
             "tariff_mode": "PRINTS"}
    _strip_state = {"active": False, "saved_height": CONSTANTS.WINDOW_HEIGHT,
                    "was_maximized": False}
    content = {"dirs": [], "imgs": [], "other": [],
               "mtime": {}}   # non filtrés ; mtime rempli par _navigate

    async def _focus_dialog_field(field):
        # autofocus=True sur un TextField de dialogue ne marche pas de
        # façon fiable (le contrôle n'est pas encore monté côté client
        # quand page.update() rend la main) — même cause que le focus des
        # surfaces (_focus_active_surface plus bas), même remède. Délai
        # plus long que celui de _focus_active_surface (0.08s) : ouvrir un
        # dialogue depuis le panneau Actions passe par _close_actions(),
        # qui programme déjà un focus vers la barre de recherche — le
        # dialogue doit gagner cette course, pas la perdre (retour user).
        try:
            await asyncio.sleep(0.15)
            await field.focus()
            # Re-focus : un focus programmé ailleurs (barre de recherche)
            # peut arriver après, et la frappe filtrerait alors l'arrière-
            # plan (retour user).
            await asyncio.sleep(0.25)
            await field.focus()
        except Exception:
            pass
    # Liste (pas un set) — ordre de clic préservé, comme Dashboard.pyw
    # (selected_files) : "Renommer séquence" numérote dans cet ordre-là
    # quand une sélection est fournie (retour user).
    class _Selection(list):
        # Liste ordonnée + set miroir : « p in selected » en O(1) au lieu
        # de O(n) par tuile (audit : 2,25 M comparaisons sur 1500 photos).
        def __init__(self):
            super().__init__()
            self._set = set()

        def __contains__(self, item):
            return item in self._set

        def append(self, item):
            super().append(item)
            self._set.add(item)

        def remove(self, item):
            super().remove(item)
            self._set.discard(item)

        def clear(self):
            super().clear()
            self._set.clear()
    selected = _Selection()              # chemins sélectionnés (images + dossiers)
    clipboard = {"paths": [], "mode": None}   # mode: "copy" | "cut" | None
    # Sous-processus d'un outil lancé par _launch_tool (Montage,
    # Redimensionner, etc.) — pour le bouton STOP du terminal (retour
    # user : "je me suis trompé dans le réglage" en plein batch).
    running_proc = {"proc": None, "stopped": False}
    drives_state = {"list": []}          # [(nom, chemin), ...] — cache tenu à jour par _poll_removable_drives
    phones_state = {"list": []}          # [(description, id PnP), ...] — téléphones MTP, même sondage

    # ─── Onglets multi-dossiers ─────────────────────────────────────────
    # state/content/selected restent les MÊMES objets pendant toute la vie
    # de l'app (jamais réassignés, cf. commentaires ci-dessus) — les ~130
    # endroits qui les lisent/écrivent continuent donc de fonctionner sans
    # modification. Un onglet ne stocke QUE {"id", "folder", "selected"} :
    # jamais de copie de `content` (péremption si des fichiers changent
    # pendant qu'on est sur un autre onglet) — changer d'onglet rappelle
    # simplement _navigate(), qui rescane à chaque fois (déjà le
    # comportement actuel, bon marché).
    tabs = []                            # [{"id", "folder", "selected"}, ...]
    _next_tab_id = {"n": 0}
    state["tab_id"] = None               # identifiant stable, changé
                                          # UNIQUEMENT par la bascule
                                          # d'onglet, jamais par _navigate()
                                          # — cf. _tool_refresh(origin_tab_id)
                                          # plus bas, qui s'en sert pour
                                          # ignorer un rafraîchissement
                                          # différé si l'utilisateur a
                                          # changé d'onglet entre-temps.
    _next_tab_id["n"] += 1
    tabs.append({"id": _next_tab_id["n"], "folder": None, "selected": []})
    state["tab_id"] = _next_tab_id["n"]
    # Lu ICI, avant toute écriture : _render_folder_tabs() (plus bas dans
    # main()) sauvegarde l'état des onglets à chaque appel, y compris lors
    # de la construction initiale de l'UI — un _load_open_tabs() différé
    # jusqu'à _initial_navigate lirait donc le fichier déjà écrasé par le
    # seul onglet vide du tout début, avant d'avoir pu restaurer quoi que
    # ce soit (retour user : les onglets ouverts avant fermeture doivent
    # survivre à un redémarrage).
    _startup_tabs, _startup_tabs_active = _load_open_tabs()

    def _select_add(path):
        if path not in selected:
            selected.append(path)

    def _select_discard(path):
        if path in selected:
            selected.remove(path)

    def _select_update(paths):
        for p in paths:
            _select_add(p)
    # Compteur de suspension des raccourcis clavier (recherche/terminal
    # focus) — même principe que Dashboard.pyw (_suspend/_resume_keyboard_
    # shortcuts), via on_focus/on_blur plutôt qu'un appel manuel.
    _kb_suspend = {"count": 0}

    def _suspend_kb(event=None):
        _kb_suspend["count"] += 1

    def _resume_kb(event=None):
        _kb_suspend["count"] = max(0, _kb_suspend["count"] - 1)

    # Repère quel champ de recherche a le focus (cf. _focused_input plus
    # bas, même principe) pour qu'Échap puisse l'atteindre malgré
    # _kb_suspend — un champ recherche suspend les raccourcis globaux tant
    # qu'il a le focus, Échap doit donc être vérifié AVANT ce garde-fou
    # dans _on_global_key plutôt que d'ajouter un handler par champ (Flet
    # 0.85 n'expose pas d'event clavier par contrôle, cf. plus bas).
    def _focus_search(name):
        def _handler(event=None):
            _suspend_kb(event)
            _focused_input["name"] = name
        return _handler

    def _blur_search(event=None):
        _resume_kb(event)
        _focused_input["name"] = None

    # Historique des saisies façon shell (Terminal, chat IA) : Flèche haut
    # rappelle les entrées précédemment soumises, Flèche bas revient vers
    # les plus récentes puis vers un champ vide. `_focused_input["name"]`
    # suit quel champ a le focus car page.on_keyboard_event est global
    # (Flet 0.85 n'expose pas d'event clavier par contrôle).
    _input_history = {"terminal": [], "ai": []}
    _history_idx = {"terminal": None, "ai": None}
    _focused_input = {"name": None}

    def _history_add(name, text):
        text = text.strip()
        if not text:
            return
        hist = _input_history[name]
        if not hist or hist[-1] != text:
            hist.append(text)
        _history_idx[name] = None

    def _history_navigate(name, key, field):
        hist = _input_history[name]
        if not hist:
            return
        idx = _history_idx[name]
        if key in ("Arrow Up", "ArrowUp"):
            idx = len(hist) - 1 if idx is None else max(0, idx - 1)
        else:
            if idx is None:
                return
            idx = idx + 1 if idx + 1 < len(hist) else None
        _history_idx[name] = idx
        field.value = "" if idx is None else hist[idx]
        end = len(field.value)
        field.selection = ft.TextSelection(base_offset=end, extent_offset=end)
        field.update()
    class _ThumbLRU(collections.OrderedDict):
        # Plafonné (audit) : sinon la RAM grossit toute la journée.
        def __setitem__(self, key, value):
            super().__setitem__(key, value)
            self.move_to_end(key)
            if len(self) > 5000:
                self.popitem(last=False)
    thumb_mem = _ThumbLRU()              # cache mémoire path -> bytes miniature
    card_icon_refs = []                  # Icon des cartes dossier/fichier en
                                          # vue vignettes, pour un resize live
                                          # avec le curseur (cf. _card_icon_size)
    list_visual_refs = []                # (Container, Icon|None) des lignes
                                          # de la vue liste, même resize live
    ai_text_refs = []                    # Text/Markdown des bulles IA, pour
                                          # un resize live du curseur police
    grid_card_refs = {}                  # path -> Container carte vignette,
                                          # pour recolorer la bordure de
                                          # sélection sans reconstruire toute
                                          # la grille (cf. _set_selected)
    sel_checkbox_refs = {}                # path -> Checkbox de sélection
                                          # (liste ou vignette), pour décocher
                                          # sans reconstruire toute la vue
                                          # (cf. _clear_selection_visuals)
    # Mode commande : path -> {format: nombre} — une photo peut avoir
    # plusieurs formats commandés. Édition via un clic sur la vignette
    # (badge « N tailles ») qui ouvre un petit dialogue, pas de clic droit.
    order = _load_order()
    order_bw = _load_order_bw()
    order_mode = {"value": False}
    _ORDER_TARIFF = CONSTANTS.PRINTS

    # ═════════════════════════════════════════════════════════════════════
    #  Surface Fichiers (Explorateur) — liste ⇄ vignettes + sélection
    # ═════════════════════════════════════════════════════════════════════
    # Copie du champ de Dashboard.pyw:404-411 (label flottant natif Flet,
    # pas de height/dense/content_padding imposés) — accepte donc une
    # hauteur de ligne naturelle, potentiellement > CONSTANTS.HUB_TOOLBAR_H
    # (retour user : voulait explicitement ce style-là, pas une variante
    # compacte).
    async def _select_all_files_path():
        # focus() est async-only en Flet 0.85 (cf. FormFieldControl) : la
        # sélection ne prend qu'après le focus, d'où le passage par
        # _run_task depuis le handler on_focus (sync).
        await files_path.focus()
        files_path.selection = ft.TextSelection(
            base_offset=0, extent_offset=len(files_path.value or ""))
        files_path.update()

    def _on_files_path_focus(event=None):
        # Tout le chemin sélectionné au clic : couper/copier/coller en un
        # geste plutôt que de devoir resélectionner à la main à chaque
        # fois (retour user).
        _suspend_kb(event)
        _run_task(_select_all_files_path)

    files_path = ft.TextField(
        label="Dossier sélectionné",
        hint_text="Cliquez sur Parcourir... ou collez un chemin",
        expand=True, bgcolor=DARK,
        border=CONSTANTS.input_border(GREY), color=WHITE,
        on_focus=_on_files_path_focus, on_blur=_resume_kb,
    )
    # Vue liste : ListView + ListTile, primitives éprouvées de Dashboard.
    files_list = ft.ListView(expand=True, spacing=2, padding=8)
    # Vue vignettes : GridView natif Flet (max_extent gère les colonnes tout
    # seul — inutile de mesurer la largeur dispo et découper en Row à la main).
    files_grid = ft.GridView(expand=True, max_extent=state["thumb_size"] + 20,
                             child_aspect_ratio=state["thumb_size"] / (state["thumb_size"] + 50),
                             spacing=10, run_spacing=10, padding=8)
    # Conteneur échangeable (jamais de Stack ici : expand ne s'y propage pas
    # aux enfants -> zone effondrée, cf. incident précédent). On échange le
    # contenu, comme Dashboard.
    files_body = ft.Container(content=files_list, expand=True,
                              gradient=hub_theme.files_gradient())
    files_veil = ui_helpers.busy_veil("Lecture du dossier…", BLUE)
    # Saisie posée sur Fichiers seulement : le tiroir des mails reste net
    # et lisible pour recopier un nom (retour user).
    files_prompt_title = ft.Text("", size=16, color=WHITE,
                                 weight=ft.FontWeight.W_600)
    files_prompt_field = ft.TextField(
        width=320, bgcolor=DARK, color=WHITE,
        border=ft.OutlineInputBorder(side=ft.BorderSide(1, LIGHT_GREY)))
    files_prompt_ok = ft.FilledButton(
        "Créer", style=ft.ButtonStyle(bgcolor=BLUE, color=DARK))
    files_prompt_cancel = ft.TextButton("Annuler")
    files_prompt = ft.Container(
        ft.Container(ft.Column([
            files_prompt_title, files_prompt_field,
            ft.Row([files_prompt_cancel, files_prompt_ok],
                   alignment=ft.MainAxisAlignment.END)],
            tight=True, spacing=16),
            bgcolor=GREY, padding=24, border_radius=12, width=380),
        alignment=ft.Alignment.CENTER, visible=False, blur=14,
        bgcolor=ft.Colors.with_opacity(0.7, ft.Colors.BLACK),
        left=0, top=0, right=0, bottom=0, on_click=lambda e: None)

    def _files_prompt(title, hint, on_confirm):
        def _close(e=None):
            files_prompt.visible = False
            page.update()

        def _ok(e=None):
            value = (files_prompt_field.value or "").strip()
            _close()
            on_confirm(value)
        files_prompt_title.value = title
        files_prompt_field.value = ""
        files_prompt_field.hint_text = hint
        files_prompt_field.on_submit = _ok
        files_prompt_ok.on_click = _ok
        files_prompt_cancel.on_click = _close
        files_prompt.visible = True
        page.update()
        page.run_task(files_prompt_field.focus)

    def _update_sel_count():
        # Barre du bas (pas le header) : total d'abord, puis la sélection
        # en cours s'il y en a une (retour user). Comme "Tout sélectionner"
        # (_toggle_all) : ne compte que les fichiers, pas les sous-dossiers
        # (retour user).
        _dirs, imgs, other = _visible_entries()
        total = len(imgs) + len(other)
        n = len(selected)
        total_txt = f"{total} fichier{'s' if total > 1 else ''}"
        if n:
            status_left.value = (
                f"{total_txt}, {n} sélectionné{'s' if n > 1 else ''}")
        else:
            status_left.value = total_txt if total else ""
        _refresh_edit_buttons()

    def _flat_order():
        # Même ordre que _render() (dossiers d'abord, puis fichiers
        # fusionnés/triés) : sert de référentiel pour la plage clic droit.
        dirs, imgs, other = _visible_entries()
        return dirs + _merge_files_sorted(imgs, other)

    def _finish_selection_change(touched):
        # Commun à _set_selected et _select_range_to : notifie le
        # changement et resynchronise juste les cases/bordures touchées
        # (pas de _render() complet — cf. commentaire plus bas).
        _update_sel_count()
        if state["only_selected"]:
            # L'ensemble des éléments visibles change (filtre "ma
            # sélection") — un rendu complet reste nécessaire ici.
            _render()
            return
        # Sinon, pas de _render() complet : ça relancerait le chargeur de
        # miniatures pour toutes les images pas encore chargées à CHAQUE
        # coche, et la rafale de page.update() qui en résulte rend les
        # clics suivants sans effet tant que le dossier charge (retour
        # user — comme Dashboard.pyw, dont le on_checkbox_change ne
        # touche jamais au rendu complet). On ne met à jour que les cases
        # touchées (déjà synchronisée côté client pour `path`) et leur
        # bordure de carte en vue vignettes.
        status_left.update()
        for p in touched:
            is_sel = p in selected
            card = grid_card_refs.get(p)
            if card is not None:
                card.border = (ft.Border.all(2, BLUE) if is_sel
                              else ft.Border.all(1, GREY))
                try:
                    card.update()
                except RuntimeError:
                    pass  # réf. périmée, idem
            # La case cochée dans la visionneuse plein écran est un Checkbox
            # distinct de celui de la vignette (viewer_checkbox vs
            # sel_checkbox_refs) : sans cette synchro, la sélection faite en
            # plein écran ne se voyait pas au retour en mode vignettes (retour
            # user).
            cb = sel_checkbox_refs.get(p)
            if cb is not None and cb.value != is_sel:
                cb.value = is_sel
                try:
                    cb.update()
                except RuntimeError:
                    pass  # ponytail: réf. périmée (liste rendue à nouveau)

    def _set_selected(path, on):
        # Un clic sur une vignette/case ne fait pas toujours perdre le focus
        # clavier au champ recherche (auto-focus par _focus_active_surface
        # après chaque navigation) côté Flet desktop : sans ce reset, le
        # compteur de suspension reste bloqué > 0 et Ctrl+C/X/V/A ne
        # répondent plus après la moindre navigation (retour user).
        _kb_suspend["count"] = 0
        if on:
            _select_add(path)
            state["last_selected"] = path
        else:
            _select_discard(path)
        _finish_selection_change([path])

    def _select_range_to(path):
        # Clic DROIT directement sur la case (pas la ligne) : sélectionne
        # la plage entre le dernier élément coché et celui-ci, comme un
        # explorateur de fichiers classique. Substitut au Maj+clic
        # classique : Flet 0.85 ne remonte aucun key-down sur
        # page.on_keyboard_event quand Shift est pressé seul (confirmé par
        # un log de diagnostic resté vide, retour user) — aucun moyen de
        # savoir si Shift est tenu pendant un clic souris dans ce Flet.
        anchor = state["last_selected"]
        order = _flat_order()
        if not anchor or anchor not in order or path not in order:
            _set_selected(path, True)
            return
        i, j = order.index(anchor), order.index(path)
        lo, hi = (i, j) if i <= j else (j, i)
        touched = order[lo:hi + 1]
        _select_update(touched)
        state["last_selected"] = path
        _finish_selection_change(touched)

    def _with_range_ctx(checkbox, path):
        # Superpose le clic droit "sélectionner la plage" à la case, par
        # dessus le clic droit "panneau Actions" du reste de la ligne/carte
        # (_with_ctx_menu) — même idiome (GestureDetector scopé, pas toute
        # la ligne).
        return ft.GestureDetector(
            on_secondary_tap_up=lambda e, p=path: _select_range_to(p),
            content=checkbox)

    def _clear_selection_visuals():
        # Utilisé à la fermeture du panneau Actions : décoche/décolore
        # juste les éléments actuellement sélectionnés (case + bordure,
        # via les refs déjà maintenues par _set_selected/_render) au lieu
        # d'un _render() complet — sur un gros dossier, reconstruire
        # toutes les vignettes ne servait qu'à effacer une sélection,
        # plusieurs secondes de latence perceptible à chaque fermeture
        # du panneau (retour user).
        touched = []
        for path in selected:
            cb = sel_checkbox_refs.get(path)
            if cb is not None:
                cb.value = False
                touched.append(cb)
            card = grid_card_refs.get(path)
            if card is not None:
                card.border = ft.Border.all(1, GREY)
                touched.append(card)
        selected.clear()
        _update_sel_count()
        status_left.update()
        if touched:
            page.update(*touched)

    def _list_thumb_size():
        # Suit le curseur de taille de vignette (mode grille), ramené à une
        # échelle raisonnable pour une ligne de liste (retour user : lier
        # les deux tailles plutôt que garder LIST_THUMB_SIZE figé).
        return max(32, min(state["thumb_size"] * 0.28, 96))

    def _list_icon_box(icon, color):
        # Même empreinte (carré size x size) que la vignette de _img_tile,
        # pour que toutes les lignes de la vue liste aient la même hauteur,
        # miniature ou pas (retour user).
        size = _list_thumb_size()
        icon_ctl = ft.Icon(icon, color=color, size=size - 16)
        box = ft.Container(content=icon_ctl, width=size, height=size,
                           alignment=ft.Alignment.CENTER)
        list_visual_refs.append((box, icon_ctl))
        return box

    def _dir_tile(path):
        checkbox = ft.Checkbox(
            value=path in selected, active_color=BLUE,
            scale=CONSTANTS.HUB_TILE_CHECKBOX_SCALE,
            on_change=lambda e, p=path: _set_selected(p, e.control.value))
        sel_checkbox_refs[path] = checkbox
        return ft.ListTile(
            leading=_with_range_ctx(checkbox, path),
            title=ft.Row([
                _list_icon_box(ft.Icons.FOLDER, YELLOW),
                ft.Text(os.path.basename(path), size=CONSTANTS.TEXT_SM,
                       color=WHITE),
            ], spacing=8),
            on_click=lambda e, p=path: _navigate(p),
            hover_color=GREY, dense=True,
            content_padding=ft.Padding(left=8, top=2, right=8, bottom=2),
        )

    def _img_tile(path, pending):
        size = _list_thumb_size()
        thumb = thumb_mem.get(path)
        if thumb:
            fit = (ft.BoxFit.CONTAIN if state["thumb_fit"] == "contain"
                   else ft.BoxFit.COVER)
            visual = ft.Image(src=thumb, width=size, height=size, fit=fit,
                              border_radius=ft.BorderRadius.all(4))
        else:
            visual = ft.Container(content=_shimmer(), width=size,
                                  height=size, bgcolor=GREY,
                                  border_radius=ft.BorderRadius.all(4))
            pending[path] = visual
        list_visual_refs.append((visual, None))
        filename_text = ft.Text(os.path.basename(path),
                                size=CONSTANTS.TEXT_SM,
                                color=WHITE, expand=True, no_wrap=True,
                                overflow=ft.TextOverflow.ELLIPSIS)
        if order_mode["value"]:
            # Le badge va DANS le Row du titre (pas en `trailing` séparé) :
            # ListTile a fait s'effondrer le titre entier (miniature + nom
            # disparus) quand `trailing` portait le badge — cf. retour user.
            leading = None
            row_children = [visual, filename_text, _order_badge(path)]
        else:
            leading = ft.Checkbox(
                value=path in selected, active_color=BLUE,
                scale=CONSTANTS.HUB_TILE_CHECKBOX_SCALE,
                on_change=lambda e, p=path: _set_selected(p, e.control.value))
            sel_checkbox_refs[path] = leading
            leading = _with_range_ctx(leading, path)
            row_children = [visual, filename_text]
        return ft.ListTile(
            leading=leading,
            title=ft.Row(row_children, spacing=12,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER),
            on_click=lambda e, p=path: _open_viewer(p),
            hover_color=GREY, dense=True,
            content_padding=ft.Padding(left=8, top=2, right=8, bottom=2),
        )

    # ── Vue vignettes : carte GridView (cellule dimensionnée par max_extent /
    # child_aspect_ratio, pas de largeur manuelle) ────────────────────────
    def _card_icon_size():
        # Suit le curseur de taille de vignette pour que dossiers/fichiers
        # remplissent la cellule comme les miniatures d'image (retour user).
        return max(CONSTANTS.ICON_LG, min(state["thumb_size"] * 0.4, 140))

    def _dir_card(path):
        is_sel = path in selected
        checkbox = ft.Checkbox(
            value=is_sel, active_color=BLUE,
            scale=CONSTANTS.HUB_TILE_CHECKBOX_SCALE,
            on_change=lambda e, p=path: _set_selected(p, e.control.value))
        sel_checkbox_refs[path] = checkbox
        icon = ft.Icon(ft.Icons.FOLDER, color=YELLOW, size=_card_icon_size())
        card_icon_refs.append(icon)
        icon_zone = ft.Container(
            content=ft.Column([
                icon,
                ft.Text(os.path.basename(path), size=CONSTANTS.TEXT_SM,
                        color=WHITE, no_wrap=True,
                        overflow=ft.TextOverflow.ELLIPSIS,
                        tooltip=os.path.basename(path)),
            ], alignment=ft.MainAxisAlignment.CENTER,
               horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=6,
               expand=True),
            # `alignment=` est indispensable ici : un Container n'est pas un
            # parent flex, donc `expand=True` sur la Column enfant ne suffit
            # pas à la centrer — sans ça elle reste collée en haut à gauche
            # (retour user, capture d'écran à l'appui).
            alignment=ft.Alignment.CENTER,
            expand=True, ink=True, on_click=lambda e, p=path: _navigate(p))
        header = ft.Row([ft.Container(expand=True),
                         _with_range_ctx(checkbox, path)])
        return ft.Container(
            content=ft.Column([header, icon_zone], spacing=0, expand=True),
            padding=6, expand=True,
            border=ft.Border.all(2, BLUE) if is_sel else ft.Border.all(1, GREY),
            border_radius=8)

    # icône + couleur par extension, mêmes couples que Dashboard.pyw:7529-7550
    # (retour user : cohérence visuelle entre les deux explorateurs).
    _FILE_ICONS = {
        ".json": (ft.Icons.DATA_OBJECT_OUTLINED, VIOLET),
        ".txt": (ft.Icons.DESCRIPTION_OUTLINED, LIGHT_GREY),
        ".md": (ft.Icons.DESCRIPTION_OUTLINED, LIGHT_GREY),
        ".log": (ft.Icons.DESCRIPTION_OUTLINED, LIGHT_GREY),
        ".zip": (ft.Icons.FOLDER_ZIP_OUTLINED, ORANGE),
        ".pdf": (ft.Icons.PICTURE_AS_PDF_OUTLINED, RED),
        ".af": (ft.Icons.ADOBE, GREEN),
        ".afphoto": (ft.Icons.ADOBE, GREEN),
        ".afdesign": (ft.Icons.ADOBE, GREEN),
        ".afpub": (ft.Icons.ADOBE, GREEN),
        ".psd": (ft.Icons.ADOBE, GREEN),
        ".psb": (ft.Icons.ADOBE, GREEN),
        ".svg": (ft.Icons.ADOBE, GREEN),
        ".eps": (ft.Icons.ADOBE, GREEN),
        ".ai": (ft.Icons.ADOBE, GREEN),
    }

    def _file_icon(path):
        return _FILE_ICONS.get(os.path.splitext(path)[1].lower(),
                               (ft.Icons.INSERT_DRIVE_FILE_OUTLINED, LIGHT_GREY))

    def _open_file_default(path):
        try:
            system = platform.system()
            if system == "Windows":
                os.startfile(path)
            elif system == "Darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as exc:
            _log_to_terminal(f"[ERREUR] Ouverture : {exc}", RED)
            return
        # Bascule en mode ruban comme les autres ouvertures externes
        # (explorateur, impression, bluetooth, navigateur) — laisse la
        # fenêtre de l'appli externe passer devant sans que Hub prenne
        # toute la place.
        if not _strip_state["active"]:
            _toggle_strip()

    def _resolve_exe_path(exe):
        # Comme Dashboard.pyw:4858-4872 : les apps installées via
        # Microsoft Store (WindowsApps) ont un dossier versionné qui change
        # à chaque mise à jour automatique (ex. Affinity) — le chemin
        # enregistré dans open_with.json devient obsolète silencieusement.
        if not exe or os.path.isfile(exe):
            return exe
        if "WindowsApps" not in exe:
            return exe
        import re
        import glob as _glob
        pattern = re.sub(r"_\d+\.\d+\.\d+\.\d+_", "_*_", exe)
        matches = _glob.glob(pattern)
        return matches[0] if matches else exe

    def _open_files_with(prog, files):
        exe = prog.get("exe", "")
        if not exe:
            return
        try:
            resolved = _resolve_exe_path(exe)
            if resolved != exe:
                prog["exe"] = resolved
                programs = _load_open_with_programs()
                for p in programs:
                    if p.get("label") == prog.get("label") and p.get("exe") == exe:
                        p["exe"] = resolved
                        break
                _save_open_with_programs(programs)
                _log_to_terminal(
                    f"[INFO] Chemin mis à jour automatiquement pour {prog['label']}",
                    ORANGE)
            # Topaz Photo AI/Gigapixel et Luminar Neo basculent en mode
            # plugin restreint (export forcé) quand un fichier leur est
            # passé au lancement — comportement connu et accepté (retour
            # user : il a toujours une copie d'origine intacte via
            # Augmentation IA/Recadrage manuel, donc mieux vaut que la
            # photo s'ouvre à chaque fois plutôt que devoir la rouvrir à
            # la main en pleine journée de boutique).
            if platform.system() == "Darwin":
                cmd = ["open", "-a", resolved] + files
            else:
                cmd = [resolved] + files
            subprocess.Popen(cmd)
        except Exception as exc:
            _log_to_terminal(f"[ERREUR] {prog.get('label', exe)} : {exc}", RED)
            return
        if not _strip_state["active"]:
            _toggle_strip()

    # Extensions lisibles dans le Bloc-notes (coloration syntaxique), comme
    # Dashboard.pyw:1589-1597 — les autres s'ouvrent avec l'appli par défaut.
    # .json est exclu d'ici : il va dans la surface Liste (lecteur JSON),
    # pas le Bloc-notes brut — cf. _liste_open_path plus bas.
    _NOTEPAD_EXTS = CONSTANTS.NOTEPAD_EXTS | {".markdown"}

    def _json_is_list(path):
        try:
            with open(path, encoding="utf-8") as f:
                return isinstance(json.load(f), list)
        except Exception:
            return True  # JSON invalide : Liste affiche l'erreur précise

    def _open_file(path):
        ext = os.path.splitext(path)[1].lower()
        if ext == ".json" and _json_is_list(path):
            _liste_open_path(path)
        elif ext == ".json":
            # Pas une liste (historique IA, réglages…) : Bloc-notes, avec
            # coloration JSON, plutôt qu'une erreur dans Liste (retour user).
            _open_path_in_notes(path)
        elif ext == ".zip":
            # Clic = extraction, comme Dashboard.pyw:6080-6082 (retour user :
            # fonction absente de Hub jusqu'ici).
            _do_unzip([path])
        elif ext in _NOTEPAD_EXTS or (
                not ext and os.path.basename(path).startswith(".")):
            # Fichiers de config sans extension (.bashrc, .zshrc…) : texte
            # (splitext(".bashrc") donne une extension vide).
            _open_path_in_notes(path)
        else:
            _open_file_default(path)

    def _file_tile(path):
        # Case à cocher comme _dir_tile/_img_tile : la sélection (donc
        # copier/couper/coller) doit marcher sur N'IMPORTE QUEL fichier, pas
        # seulement les images — retour user (fichiers de production).
        checkbox = ft.Checkbox(
            value=path in selected, active_color=BLUE,
            scale=CONSTANTS.HUB_TILE_CHECKBOX_SCALE,
            on_change=lambda e, p=path: _set_selected(p, e.control.value))
        sel_checkbox_refs[path] = checkbox
        icon, icon_color = _file_icon(path)
        return ft.ListTile(
            leading=_with_range_ctx(checkbox, path),
            title=ft.Row([
                _list_icon_box(icon, icon_color),
                ft.Text(os.path.basename(path),
                       size=CONSTANTS.TEXT_SM, color=WHITE),
            ], spacing=8),
            on_click=lambda e, p=path: _open_file(p),
            hover_color=GREY, dense=True,
            content_padding=ft.Padding(left=8, top=2, right=8, bottom=2),
        )

    def _file_card(path):
        is_sel = path in selected
        checkbox = ft.Checkbox(
            value=is_sel, active_color=BLUE,
            scale=CONSTANTS.HUB_TILE_CHECKBOX_SCALE,
            on_change=lambda e, p=path: _set_selected(p, e.control.value))
        sel_checkbox_refs[path] = checkbox
        icon_name, icon_color = _file_icon(path)
        icon_ctl = ft.Icon(icon_name, color=icon_color, size=_card_icon_size())
        card_icon_refs.append(icon_ctl)
        icon_zone = ft.Container(
            content=ft.Column([
                icon_ctl,
                ft.Text(os.path.basename(path), size=CONSTANTS.TEXT_SM,
                        color=WHITE, no_wrap=True,
                        overflow=ft.TextOverflow.ELLIPSIS,
                        tooltip=os.path.basename(path)),
            ], alignment=ft.MainAxisAlignment.CENTER,
               horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=6,
               expand=True),
            alignment=ft.Alignment.CENTER,
            expand=True, ink=True, tooltip=os.path.basename(path),
            on_click=lambda e, p=path: _open_file(p))
        header = ft.Row([ft.Container(expand=True),
                         _with_range_ctx(checkbox, path)])
        return ft.Container(
            content=ft.Column([header, icon_zone], spacing=0, expand=True),
            padding=6, expand=True,
            border=ft.Border.all(2, BLUE) if is_sel else ft.Border.all(1, GREY),
            border_radius=8)

    def _shimmer():
        """Reflet en attendant la vignette (retour user ; Flet ≥ 1.1,
        planté en 1.0)."""
        return ft.Shimmer(content=ft.Container(bgcolor=GREY, expand=True),
                          base_color=GREY,
                          highlight_color=hub_theme.hex_("#7A84A0"),
                          period=1200)

    def _grid_card(path, pending):
        is_sel = path in selected
        thumb = thumb_mem.get(path)
        fit_contain = state["thumb_fit"] == "contain"
        if thumb:
            img = ft.Image(src=thumb,
                           fit=ft.BoxFit.CONTAIN if fit_contain else ft.BoxFit.COVER,
                           expand=True, border_radius=ft.BorderRadius.all(6))
        else:
            img = ft.Container(content=_shimmer(), bgcolor=GREY, border=None,
                               shadow=None,
                               expand=True,
                               border_radius=ft.BorderRadius.all(6))
            pending[path] = img
        # Zone image cliquable = ouvre la visionneuse ; case à cocher séparée
        # (widget dédié, comme leading=Checkbox dans un ListTile) = sélection.
        # bgcolor posé seulement en mode "entier" : comble les bandes vides
        # laissées par BoxFit.CONTAIN quand l'image ne remplit pas le carré
        # (retour user : montrer la miniature entière plutôt que recadrée).
        img_zone = ft.Container(content=img, expand=True, border_radius=6,
                                bgcolor=GREY if fit_contain else None,
                                border=None, shadow=None,
                                ink=True, tooltip=os.path.basename(path),
                                on_click=lambda e, p=path: _open_viewer(p))
        is_ordered = path in order
        label = ft.Text(os.path.basename(path), size=CONSTANTS.TEXT_SM,
                        color=WHITE, no_wrap=True,
                        overflow=ft.TextOverflow.ELLIPSIS,
                        tooltip=os.path.basename(path))
        if order_mode["value"]:
            # Badge commande sous le nom (pas de case à cocher sur l'image) —
            # clic = dialogue plusieurs tailles, jamais de clic droit.
            highlighted = is_ordered
            body = [img_zone, label, _order_badge(path)]
        else:
            checkbox = ft.Checkbox(
                value=is_sel, active_color=BLUE,
                scale=CONSTANTS.HUB_TILE_CHECKBOX_SCALE,
                on_change=lambda e, p=path: _set_selected(p, e.control.value))
            sel_checkbox_refs[path] = checkbox
            header = ft.Row([ft.Container(expand=True),
                             _with_range_ctx(checkbox, path)])
            highlighted = is_sel
            body = [header, img_zone, label]
        card = ft.Container(
            content=ft.Column(body, spacing=4, expand=True,
                              horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
            padding=6, expand=True,
            border=ft.Border.all(2, BLUE) if highlighted else ft.Border.all(1, GREY),
            border_radius=8)
        if not order_mode["value"]:
            grid_card_refs[path] = card
        return card

    def _sort_key(path):
        if state["sort"] == "date":
            # mtime lus dans le cache rempli au scan (_navigate, via
            # entry.stat() de os.scandir — gratuit sous Windows) : le tri
            # "Date" (défaut) refaisait un os.path.getmtime PAR FICHIER à
            # CHAQUE rendu — un stat réseau par fichier et par frappe de
            # recherche sur un dossier NAS (retour user : Hub poussif sur
            # le Diskstation).
            mtime = content["mtime"].get(path)
            if mtime is None:
                try:
                    mtime = os.path.getmtime(path)
                except OSError:
                    mtime = 0.0
                content["mtime"][path] = mtime
            return -mtime
        return os.path.basename(path).lower()

    def _merge_files_sorted(imgs, other):
        # Images + autres fichiers triés ENSEMBLE (pas juste chaque groupe
        # séparément) : "Tout sélectionner" doit suivre le même ordre que
        # l'affichage, sinon une sélection mixte images/autres décale
        # l'ordre par rapport à l'ordre visuel (retour user : numérotation
        # "Renommer séquence" fausse quand des fichiers "autres" sont mêlés
        # aux images).
        return sorted(imgs + other, key=_sort_key,
                      reverse=(state["sort"] == "name_desc"))

    def _visible_entries():
        query = state["search"].strip().lower()
        reverse = state["sort"] == "name_desc"
        dirs = [p for p in content["dirs"] if query in os.path.basename(p).lower()]
        imgs = [p for p in content["imgs"] if query in os.path.basename(p).lower()]
        other = [p for p in content["other"] if query in os.path.basename(p).lower()]
        dirs.sort(key=_sort_key, reverse=reverse)
        imgs.sort(key=_sort_key, reverse=reverse)
        other.sort(key=_sort_key, reverse=reverse)
        if state["only_selected"]:
            dirs = [p for p in dirs if p in selected]
            imgs = [p for p in imgs if p in selected]
            other = [p for p in other if p in selected]
        return dirs, imgs, other


    def _on_ctx_menu(path, event):
        # Clic droit -> panneau Actions. Si un ou plusieurs éléments sont
        # déjà sélectionnés, cette sélection est conservée telle quelle
        # (retour user) ; seul le cas "rien de sélectionné" auto-sélectionne
        # l'élément cliqué, sinon les actions du panneau (qui opèrent sur
        # `selected`) n'auraient rien sur quoi agir.
        if not selected:
            _set_selected(path, True)
        _open_actions(event)

    def _with_ctx_menu(control, path, is_dir):
        # GestureDetector scopé à la SEULE tuile (pas au conteneur
        # scrollable entier comme avant, cf. incident précédent) : n'absorbe
        # pas la molette/trackpad, contrairement au wrap sur tout
        # `files_body` qui interceptait aussi les ScrollEvent (retour user).
        # key unique par rendu : sans clé, le client recyclait parfois les
        # cartes du dossier précédent (vignettes fantômes jusqu'au
        # redémarrage, retour user). Jamais la même clé d'un rendu à
        # l'autre : Flet « gèle » les contrôles appariés par clé, et toute
        # modif ultérieure (sélection...) plantait (« Frozen controls »).
        # Position de la souris dans la tuile : Flet ne règle pas l'ancre
        # du glisser, la pastille est donc décalée d'autant (retour user).
        grab = {"x": 0, "y": 0}

        def _hover(e, g=grab):
            # Sinon Flet compare TOUTE la page à chaque mouvement de
            # souris (~0,5 s sur 600 photos) : les clics attendaient
            # derrière (retour user : 1 à 2 s avant l'action).
            ft.context.disable_auto_update()
            pos = getattr(e, "local_position", None)
            if pos is not None:
                g["x"], g["y"] = pos.x, pos.y
        tile = ft.GestureDetector(
            on_secondary_tap_up=lambda e, p=path: _on_ctx_menu(p, e),
            on_hover=_hover, content=control)
        # Glisser vers Tâches/IA/Mails/Imprimer ou un dossier (audit D1-D5).
        # Taille et décoration explicites : hors Material, Flutter
        # affichait le texte énorme et souligné de jaune.
        label = ft.Text("", size=18, style=ft.TextStyle(
            color=DARK, weight=ft.FontWeight.W_700,
            decoration=ft.TextDecoration.NONE))

        feedback = ft.Container(ft.Card(
            ft.Container(ft.Row([
                ft.Icon(ft.Icons.COPY_ALL, color=DARK, size=22), label],
                spacing=8, tight=True),
                padding=ft.Padding.symmetric(horizontal=16, vertical=10)),
            bgcolor=BLUE, elevation=8,
            shape=ft.RoundedRectangleBorder(radius=10)))

        def _start(e, p=path, t=label):
            # Compté au départ du glisser : la sélection a pu changer
            # depuis le rendu de la tuile (retour user).
            t.value = _drag_label(p)
            # Pastille collée au pointeur (légèrement en bas à droite).
            feedback.padding = ft.Padding(max(0, grab["x"] - 6),
                                          max(0, grab["y"] - 6), 0, 0)
            t.update()
            feedback.update()
        if os.path.exists(_TOUCH_MODE_FILE):
            # Mode tactile : pas de Draggable, le doigt fait défiler
            # (retour user, clients âgés). Copier/Couper/Coller restent.
            return tile
        drag = ft.Draggable(
            key=f"{state['render_gen']}|{path}", group="files", data=path,
            on_drag_start=_start,
            content=tile, content_feedback=feedback)
        if is_dir:
            return _files_drop(drag, lambda ps, d=path: _drop_move(ps, d))
        return drag

    def _drag_label(path):
        items = list(selected) if path in selected else [path]
        dirs = set(content["dirs"])   # pas d'isdir : lent sur le NAS
        d = sum(p in dirs for p in items)
        f = len(items) - d
        parts = ([f"{d} dossier{'s' if d > 1 else ''}"] if d else []) + (
            [f"{f} fichier{'s' if f > 1 else ''}"] if f else [])
        return " + ".join(parts)

    def _dragged(event):
        # Sélection si la tuile en fait partie, sinon la tuile seule ;
        # la sélection suit pour les actions qui la lisent (IA, Imprimer).
        path = event.src.data
        if path not in selected:
            selected.clear()
            selected.append(path)
            _update_sel_count()
        return list(selected)

    def _files_drop(control, action):
        def _accept(e):
            paths = _dragged(e)

            # Après la fin du glisser : un dialogue ouvert pendant le
            # dépôt laissait le voile flou bloqué (retour user).
            async def _later():
                await asyncio.sleep(0.3)
                action(paths)
            _run_task(_later)
        return ft.DragTarget(group="files", content=control,
                             on_accept=_accept)

    def _drop_move(paths, dest):
        paths = [p for p in paths if p != dest]
        if not paths:
            return

        def work():
            _copy_into(paths, dest, move=True)

            async def _r():
                _refresh_folder()
            _run_task(_r)
        _run_bg_action(f"Déplacement vers {os.path.basename(dest)}", work)

    def _on_bg_ctx_menu(event):
        # Clic droit sur le fond (pas sur une tuile) : agit sur la
        # sélection courante si elle existe. Ne sélectionne plus tout le
        # dossier automatiquement (retour user : pas pratique à l'usage,
        # utiliser le bouton "Tout sélectionner" à la place).
        if not selected:
            return
        _open_actions(event)

    def _bg_filler():
        # Comme _with_ctx_menu, mais pour le fond : un GestureDetector
        # scopé à un petit bloc (pas au conteneur scrollable entier, même
        # incident que ci-dessus) placé après le dernier élément, pour que
        # le clic droit fonctionne aussi sous la dernière ligne/carte.
        return ft.GestureDetector(
            on_secondary_tap_up=_on_bg_ctx_menu,
            content=ft.Container(height=160))

    def _render():
        # Mutation en place (.clear()+.extend()), jamais de réassignation de
        # .controls : Flet ne détecte pas toujours un remplacement wholesale
        # de la liste pour le diff de rendu (idiome Dashboard/SidePanel).
        dirs, imgs, other = _visible_entries()
        state["render_gen"] = state.get("render_gen", 0) + 1
        files_list.controls.clear()
        files_grid.controls.clear()
        card_icon_refs.clear()
        list_visual_refs.clear()
        grid_card_refs.clear()
        sel_checkbox_refs.clear()
        # Pousser la grille vide AVANT de la remplir : sinon Flet gardait
        # parfois les cartes de l'ancien dossier après les nouvelles
        # (retour user : « Allard… » sous la case vide).
        for ctl in (files_list, files_grid):
            try:
                if ctl.page:
                    ctl.update()
            except Exception:
                pass
        if not dirs and not imgs and not other:
            if state["only_selected"]:
                msg = ft.Icons.CHECK_BOX_OUTLINE_BLANK, "Aucune sélection"
            elif state["search"].strip():
                msg = ft.Icons.SEARCH_OFF, "Aucun résultat"
            else:
                msg = ft.Icons.FOLDER_OPEN, "Dossier vide"
            files_list.controls.append(_empty_state(*msg))
            files_list.controls.append(_bg_filler())
        else:
            # Images et autres fichiers mélangés puis re-triés ensemble
            # (pas rendus groupe par groupe) : le tri "Date" doit ordonner
            # tous les fichiers du dossier entre eux, pas juste chaque
            # type de fichier séparément (retour user). Les dossiers
            # restent en tête, comme dans tout explorateur de fichiers.
            img_set = set(imgs)
            files = _merge_files_sorted(imgs, other)
            pending = {}
            if state["view"] == "list":
                target, mk_dir = files_list, _dir_tile
                mk_file = (lambda p: _img_tile(p, pending) if p in img_set
                           else _file_tile(p))
            else:
                target, mk_dir = files_grid, _dir_card
                mk_file = (lambda p: _grid_card(p, pending) if p in img_set
                           else _file_card(p))
            jobs = ([(mk_dir, p) for p in dirs]
                    + [(mk_file, p) for p in files])
            # Gros dossier : les 60 premiers tout de suite, le reste par
            # paquets ensuite (retour user : rien ne s'affichait avant
            # que tout soit construit).
            # Paquets qui doublent (120, 240, 480…) : chaque update rediffe
            # toute la grille, 9 paquets fixes figeaient ~3 s sur 1 000
            # fichiers (retour user : dossiers lents).
            head, rest = jobs[:60], jobs[60:]
            target.controls.extend(
                _with_ctx_menu(f(p), p, f is mk_dir) for f, p in head)
            filler = _bg_filler()
            target.controls.append(filler)
            if rest:
                gen = state["render_gen"]

                def _more():
                    i, n = 0, 120
                    while i < len(rest):
                        time.sleep(0.05)
                        if state["render_gen"] != gen:
                            return
                        batch = [_with_ctx_menu(f(p), p, f is mk_dir)
                                 for f, p in rest[i:i + n]]
                        i, n = i + n, n * 2
                        if state["render_gen"] != gen:
                            return
                        target.controls[-1:-1] = batch
                        try:
                            target.update()
                        except Exception:
                            return
                    _start_thumb_loader(pending)
                threading.Thread(target=_more, daemon=True).start()
            else:
                _start_thumb_loader(pending)
        files_body.content = files_list if state["view"] == "list" else files_grid
        _update_view_seg()
        # Le total affiché dans le statut suit le filtre visible (recherche,
        # "afficher la sélection"…) : sans ce recalcul ici, vider la
        # recherche après un Ctrl+A laisse le statut figé sur l'ancien
        # total filtré (retour user).
        _update_sel_count()
        page.update()

    def _start_thumb_loader(pending):
        """Génère les miniatures manquantes en arrière-plan (token = annulation)."""
        # Token incrémenté AVANT le retour anticipé : un rendu sans vignette
        # à générer (tout en mémoire, recherche, switch liste/vignettes,
        # 2e _render() de _tool_refresh) doit lui aussi périmer le
        # chargeur précédent, sinon il patchait encore les vignettes de
        # l'ancien rendu, détachées de l'arbre (RangeError, retour user).
        state["thumb_token"] += 1
        if not pending:
            return
        token = state["thumb_token"]
        snapshot = list(pending.items())

        def _load():
            _lower_thread_priority()
            # Vignettes déjà en cache lues d'un coup et affichées avant
            # de générer les nouvelles (retour user : carte SD, NAS).
            cached = {}
            for folder in {os.path.dirname(p) for p, _h in snapshot}:
                cached.update(thumb_cache.get_cached(folder))
            snapshot.sort(key=lambda item: item[0] not in cached)
            # Un page.update() par miniature chargée noyait la boucle
            # d'événements sous des rafales de mises à jour sur les gros
            # dossiers (des centaines d'images) — l'app entière (clics,
            # scroll, menus...) devenait perceptiblement lente pendant le
            # chargement, pas seulement la sélection (retour user). Un seul
            # update() groupé toutes les ~100 ms suffit à faire apparaître
            # les miniatures au fil de l'eau sans jamais saturer le thread
            # principal, quel que soit le nombre de fichiers.
            #
            # page.update() SANS argument rediffuse toute la page (tout
            # l'arbre de contrôles, pas seulement les vignettes changées) —
            # sur un très gros dossier, ce diff complet répété ~10x/s
            # pendant toute la génération suffisait à saturer la boucle
            # d'événements : un clic (ex. entrer dans un sous-dossier)
            # pouvait rester en attente plusieurs minutes derrière la
            # rafale d'update() (retour user). page.update(*holders) ne
            # patche que les vignettes de ce batch, coût proportionnel au
            # batch et non à la taille du dossier.
            #
            # 2 workers en parallèle : Wand/PyMuPDF (SVG/PDF, de loin les
            # plus lents à générer) libèrent le GIL pendant le rendu, donc
            # ça accélère vraiment un dossier de centaines de vectoriels
            # sans saturer le CPU ni concurrencer le thread principal.
            # shutdown(wait=False, cancel_futures=True) : changer de
            # dossier abandonne aussitôt les tâches pas encore lancées au
            # lieu d'attendre que les 300 rendus se terminent (retour
            # user — jamais bloquer sur un dossier abandonné).
            # initializer=_lower_thread_priority : sur un dossier de
            # plusieurs milliers de SVG (ex. un set d'émojis), la
            # génération pouvait saturer le CPU de toute la machine, pas
            # seulement ralentir Hub — priorité basse pour que l'OS serve
            # Hub (et le reste du système) en premier (retour user).
            def _gen_thumb(path):
                # Compensation écran appliquée à la volée (jamais dans la
                # DB partagée .thumbcache.db : elle dépend du moniteur de
                # CETTE machine, le cache doit rester portable — Kiosk,
                # NAS...). Quelques ms par vignette, dans le pool basse
                # priorité.
                data = (cached.pop(path, None)
                        or thumb_cache.get_or_generate(path))
                if data is None:
                    return None
                return image_ops.compensate_jpeg_bytes(
                    data, quality=CONSTANTS.THUMB_CACHE_QUALITY)

            pool = concurrent.futures.ThreadPoolExecutor(
                max_workers=2, initializer=_lower_thread_priority)
            futures = {pool.submit(_gen_thumb, path): (path, holder)
                      for path, holder in snapshot}
            last_update = 0.0
            done = 0
            total = len(futures)
            batch = []
            try:
                for future in concurrent.futures.as_completed(futures):
                    if state["thumb_token"] != token:
                        return
                    path, holder = futures[future]
                    done += 1
                    data = future.result()
                    if data:
                        thumb_mem[path] = data
                        # Contrôles modifiés dans _safe_update (boucle
                        # principale), jamais ici : muter l'arbre depuis ce
                        # thread pendant qu'un page.update() le diffe côté
                        # boucle désynchronisait le client -> RangeError
                        # "Valid value range is empty: 0" à CHAQUE mise à
                        # jour suivante, jusqu'au redémarrage (retour user).
                        batch.append((holder, data))
                        now = time.monotonic()
                        if now - last_update >= 0.1 or done == total:
                            last_update = now
                            _run_task(_safe_update, batch, token)
                            batch = []
            finally:
                pool.shutdown(wait=False, cancel_futures=True)

        threading.Thread(target=_load, daemon=True).start()

    async def _safe_update(controls, token):
        # page.run_task ne fait que PLANIFIER l'appel : un changement de
        # dossier ou un switch liste/vignettes entre-temps a déjà vidé et
        # reconstruit files_list/files_grid (_render), rendant `controls`
        # obsolètes (détachés de l'arbre courant). Sans ce re-check du
        # token, page.update() sur ces contrôles fantômes provoquait côté
        # client un crash Flutter aléatoire ("RangeError (length): Invalid
        # value: Valid value range is empty: 0"), invisible côté Python
        # (retour user).
        if state["thumb_token"] != token:
            return
        # Fit lu en direct (pas figé au lancement du chargement) : sinon
        # les vignettes remplies pendant que le dossier charge ignorent le
        # switch "Miniatures entières" (retour user).
        fit = (ft.BoxFit.CONTAIN if state["thumb_fit"] == "contain"
               else ft.BoxFit.COVER)
        holders = []
        for holder, data in controls:
            holder.content = ft.Image(
                src=data, width=holder.width, height=holder.height,
                fit=fit, border_radius=ft.BorderRadius.all(6))
            if fit == ft.BoxFit.COVER:
                holder.bgcolor = None
            holders.append(holder)
        # Onglet Fichiers démonté (dossier chargé depuis Tâches) : patcher
        # ces vignettes hors arbre faisait planter le client (RangeError,
        # retour user). Le contenu est déjà posé, il partira au remontage.
        if state["surface"] != "files":
            return
        try:
            if holders:
                page.update(*holders)
        except Exception:
            pass

    def _run_bg_action(label, work):
        # Copier/coller/dupliquer/zipper/dézipper/supprimer pouvaient
        # geler toute la fenêtre le temps de l'opération (boucle
        # shutil/zipfile synchrone sur le thread de l'UI) — comme
        # _launch_tool pour les apps externes, on défère sur un thread et
        # on retourne tout de suite, avec la barre infinie + un message
        # dans le terminal pendant que ça tourne (retour user, même
        # rendu que app_progress_bar dans Dashboard.pyw).
        _log_to_terminal(f"[...] {label}…", ORANGE, clear=True)
        action_progress_bar.visible = True
        page.update()

        def _run():
            # Épinglé (_busy_start/_busy_end) plutôt qu'un _toggle_strip :
            # une opération comme "coller un gros dossier" ne loggue qu'une
            # fois avant un shutil.copytree bloquant de plusieurs minutes —
            # sans épinglage, le terminal s'auto-masquait avant la fin
            # réelle (retour user). _toggle_strip réduit toute la fenêtre
            # (et masque le terminal avec, puisqu'il fait partie de `body`)
            # : jamais le bon outil pour garder le terminal visible.
            # _busy_start/_busy_end touchent au terminal et à la barre :
            # appelés dans la boucle Flet, jamais depuis ce thread (même
            # désynchronisation du client que _safe_update, RangeError).
            _run_task(_busy_start_async)
            if paste_cancel["ev"] is not None:
                ev = paste_cancel["ev"]
                _run_task(toasts.busy_cancel, ev.set)
            try:
                work()
            finally:
                _run_task(_busy_end_async)

        threading.Thread(target=_run, daemon=True).start()

    async def _busy_start_async():
        _busy_start()

    async def _busy_end_async():
        action_progress_bar.visible = False
        _busy_end()

    # ═════════════════════════════════════════════════════════════════════
    #  Copier / Couper / Coller / Supprimer — presse-papiers interne à l'app
    #  (pas le presse-papiers système : simple, fiable, suffisant ici).
    #  Suppression : pas de dialogue de confirmation ni de sauvegarde
    #  (retour user) — suppression définitive.
    # ═════════════════════════════════════════════════════════════════════
    def _do_copy(paths):
        clipboard["paths"] = list(paths)
        clipboard["mode"] = "copy"
        _refresh_edit_buttons()
        page.update()
        _log_to_terminal(f"[OK] {len(clipboard['paths'])} élément(s) copié(s)", BLUE,
                        clear=True)

    def _do_cut(paths):
        clipboard["paths"] = list(paths)
        clipboard["mode"] = "cut"
        _refresh_edit_buttons()
        page.update()
        _log_to_terminal(
            f"[OK] {len(clipboard['paths'])} élément(s) coupé(s) — Ctrl+V pour coller",
            ORANGE, clear=True)

    class _PasteCancelled(Exception):
        pass

    paste_cancel = {"ev": None}

    def _unique_dest(folder, name):
        base, ext = os.path.splitext(name)
        dest = os.path.join(folder, name)
        n = 1
        while os.path.exists(dest):
            dest = os.path.join(folder, f"{base} ({n}){ext}")
            n += 1
        return dest

    def _do_paste(event=None):
        folder = state["folder"]
        if not folder or not clipboard["paths"]:
            return
        origin_tab_id = state["tab_id"]
        # Instantané avant de démarrer le thread : `clipboard` peut changer
        # entre-temps (un nouveau copier/couper pendant que celui-ci tourne
        # encore) — sans ça, la boucle lirait un état déjà remplacé.
        src_paths = list(clipboard["paths"])
        is_cut = clipboard["mode"] == "cut"
        action = "déplacé" if is_cut else "collé"
        if is_cut:
            clipboard["paths"] = []
            clipboard["mode"] = None
            _refresh_edit_buttons()

        def _ask_conflict(name):
            # Dialogue bloquant sur le thread de fond, ouvert sur le thread
            # UI — même pattern threading.Event() que
            # _ai_tool_organize_files/_ai_tool_run_terminal_command
            # (retour user : demander garder-les-deux/remplacer au lieu de
            # renommer silencieusement en cas de conflit de nom).
            choice_event = threading.Event()
            choice = {"value": "skip", "apply_all": False}
            apply_all_cb = ft.Checkbox(
                label="Appliquer à tous les conflits suivants", value=False)

            def _pick(value):
                def _handler(e=None):
                    choice["value"] = value
                    choice["apply_all"] = apply_all_cb.value
                    dlg.open = False
                    page.update()
                    choice_event.set()
                return _handler

            dlg = _dialog(
                modal=True,
                title=ft.Text("Élément déjà présent", size=CONSTANTS.TEXT_SM,
                              color=WHITE),
                content=ft.Column([
                    ft.Text(f'"{name}" existe déjà dans ce dossier.',
                           size=CONSTANTS.TEXT_SM, color=WHITE),
                    apply_all_cb,
                ], tight=True, width=420),
                actions=[
                    _dlg_btn("Ignorer", "cancel", on_click=_pick("skip")),
                    _dlg_btn("Garder les deux", "cancel", on_click=_pick("both")),
                    _dlg_btn("Remplacer", "primary",
                             on_click=_pick("replace")),
                ],
                actions_alignment=ft.MainAxisAlignment.END,
            )

            async def _open_dlg():
                ui_helpers.show_dialog(page, dlg)
            _run_task(_open_dlg)
            choice_event.wait(timeout=300)
            return choice["value"], choice["apply_all"]

        cancel = threading.Event()
        paste_cancel["ev"] = cancel
        prog = {"total": 0, "done": 0, "t0": 0.0, "last": 0.0}

        def _size(p):
            if not os.path.isdir(p):
                return os.path.getsize(p)
            return sum(os.path.getsize(os.path.join(r, f))
                       for r, _d, fs in os.walk(p) for f in fs)

        def _tick(n):
            # Vraie progression (retour user) : % + temps restant estimé
            # au débit moyen depuis le début, toutes les 0,5 s max.
            prog["done"] += n
            now = time.monotonic()
            if not prog["total"] or now - prog["last"] < 0.5:
                return
            prog["last"] = now
            f = min(prog["done"] / prog["total"], 1.0)
            msg = f"Copie · {f:.0%}"
            if f > 0.02:
                left = (now - prog["t0"]) * (1 - f) / f
                msg += (f" · {left:.0f} s restantes" if left < 90
                        else f" · {left / 60:.0f} min restantes")
            _run_task(toasts.busy_progress, f, msg)

        def _work():
            if not is_cut:
                try:
                    prog["total"] = sum(_size(p) for p in src_paths
                                        if os.path.exists(p))
                except OSError:
                    pass
                prog["t0"] = time.monotonic()
            pasted, skipped, errors = 0, 0, 0
            total = len(src_paths)
            forced_choice = None
            for i, src in enumerate(src_paths, 1):
                if cancel.is_set():
                    break
                if not os.path.exists(src):
                    continue
                name = os.path.basename(src)
                _log_to_terminal(f"[...] Copie {i}/{total} : {name}", ORANGE)
                dest = os.path.join(folder, name)
                if os.path.exists(dest):
                    resolved = forced_choice
                    if resolved is None:
                        resolved, apply_all = _ask_conflict(name)
                        if apply_all:
                            forced_choice = resolved
                    if resolved == "skip":
                        skipped += 1
                        _log_to_terminal(f"[IGNORÉ] {name}", LIGHT_GREY)
                        continue
                    if resolved == "both":
                        dest = _unique_dest(folder, name)
                    elif resolved == "replace":
                        try:
                            if os.path.isdir(dest):
                                shutil.rmtree(dest)
                            else:
                                os.remove(dest)
                        except Exception as exc:
                            errors += 1
                            _log_to_terminal(f"[ERREUR] {name} : {exc}", RED)
                            continue
                try:
                    if is_cut:
                        shutil.move(src, dest)
                    elif os.path.isdir(src):
                        shutil.copytree(src, dest,
                                        copy_function=_cancellable_copy)
                    else:
                        _cancellable_copy(src, dest)
                    pasted += 1
                except _PasteCancelled:
                    _log_to_terminal("[ATTENTION] Copie annulée", ORANGE)
                    # Fichier à moitié copié : on ne le laisse pas traîner.
                    try:
                        if os.path.isdir(dest):
                            shutil.rmtree(dest)
                        elif os.path.exists(dest):
                            os.remove(dest)
                    except OSError:
                        pass
                except Exception as exc:
                    errors += 1
                    _log_to_terminal(f"[ERREUR] {name} : {exc}", RED)
            if pasted:
                _log_to_terminal(f"[OK] {pasted} élément(s) {action}(s)", BLUE)
            if skipped:
                _log_to_terminal(
                    f"[INFO] {skipped} élément(s) ignoré(s)", LIGHT_GREY)
            if errors:
                _log_to_terminal(f"[ATTENTION] {errors} erreur(s)", ORANGE)
            paste_cancel["ev"] = None
            # Rafraîchir seulement si on regarde encore ce dossier : ne
            # jamais y ramener l'utilisateur (retour user).
            if state["folder"] == folder:
                _run_task(_tool_refresh, folder, None, origin_tab_id)

        def _cancellable_copy(src, dst):
            if cancel.is_set():
                raise _PasteCancelled
            with open(src, "rb") as fi, open(dst, "wb") as fo:
                while chunk := fi.read(4 << 20):
                    if cancel.is_set():
                        raise _PasteCancelled
                    fo.write(chunk)
                    _tick(len(chunk))
            shutil.copystat(src, dst)
            return dst

        _run_bg_action(f"Collage de {len(src_paths)} élément(s)", _work)

    # ═════════════════════════════════════════════════════════════════════
    #  Import depuis un téléphone (MTP, Windows uniquement) — cf.
    #  Data/mtp_devices.py. Copie directement dans le dossier Hub courant,
    #  pas besoin de passer par l'explorateur Windows (retour user :
    #  allers-retours tactiles pénibles entre Explorateur et Hub).
    # ═════════════════════════════════════════════════════════════════════
    #  RÈGLE : aucun appel MTP depuis le thread UI. COM s'initialise par
    #  thread et un pointeur d'interface n'est partageable qu'entre threads
    #  du même apartment ; mtp_devices met les threads de travail en MTA,
    #  mais le thread principal est en STA (comtypes l'initialise ainsi à
    #  l'import). Tout passer par des threads de travail garde donc tous
    #  les objets COM dans le même apartment. Le thread UI ne manipule que
    #  des chaînes : l'ID PnP et la description de l'appareil.
    def _format_size(n):
        if not n:
            return ""
        for unit in ("o", "Ko", "Mo", "Go"):
            if n < 1024 or unit == "Go":
                return f"{n:.0f} {unit}" if unit == "o" else f"{n:.1f} {unit}"
            n /= 1024

    def _open_mtp_import_dialog(pnp_id, description):
        # Navigation dossier par dossier plutôt qu'une liste à plat de tout
        # le téléphone : le premier essai listait 2385 photos d'un coup,
        # inexploitable au poste tactile (retour user 2026-08-07).
        status_text = ft.Text("Ouverture…", size=CONSTANTS.TEXT_SM,
                              color=WHITE)
        crumb_text = ft.Text("", size=CONSTANTS.TEXT_SM, color=LIGHT_GREY,
                             no_wrap=True, expand=True)
        up_btn = ft.IconButton(
            ft.Icons.ARROW_UPWARD, icon_color=BLUE,
            icon_size=CONSTANTS.ICON_SM, tooltip="Dossier parent",
            disabled=True)
        list_view = ft.ListView(height=360, spacing=2)
        import_btn = _dlg_btn("Importer", disabled=True)
        dlg = _dialog(
            title=ft.Text(description, size=CONSTANTS.TEXT_SM, color=WHITE),
            content=ft.Column([
                ft.Row([crumb_text, up_btn], spacing=4),
                status_text,
                list_view,
            ], tight=True, width=520),
            actions=[
                _dlg_btn("Annuler", "cancel",
                              on_click=lambda e: _close_mtp_dialog(dlg)),
                import_btn,
            ],
        )
        ui_helpers.show_dialog(page, dlg)

        # On coche des DOSSIERS, pas des photos : la sélection fine se fait
        # ensuite dans le panneau Fichiers, avec les vignettes, le plein
        # écran et tous les outils habituels — ce qui suppose de vrais
        # fichiers sur le disque (retour user 2026-08-07 : « je veux voir
        # les images », impossible sur une liste de noms). La sélection
        # survit à la navigation : on peut cocher Camera, remonter, cocher
        # Screenshots, et tout copier d'un coup.
        picked = {}
        # Pile des dossiers traversés, la racine de l'appareil en premier.
        trail = []
        # Dernier chargement demandé : un dossier lent qui répond après
        # qu'on en a ouvert un autre ne doit plus toucher à la liste.
        load_token = {"n": 0}

        def _apply(token, fn):
            # Contrôles modifiés dans la boucle Flet, jamais depuis le
            # thread de lecture (cf. _safe_update : un remplacement de
            # list_view.controls pendant un page.update() désynchronisait
            # le client, RangeError).
            async def _do():
                if token != load_token["n"]:
                    return
                fn()
                try:
                    page.update()
                except Exception:
                    pass
            _run_task(_do)

        def _set_status(token, message):
            def _do():
                status_text.value = message
            _apply(token, _do)

        def _refresh_import_btn():
            import_btn.disabled = not picked
            import_btn.content = (f"Copier ({len(picked)} dossier(s))" if picked
                               else "Copier")

        def _toggle(item, checkbox):
            # Appelée depuis on_change : Flet a DÉJÀ basculé checkbox.value
            # avant de déclencher l'événement. Le rebasculer ici annulerait
            # le clic (case qui refuse de se cocher).
            if checkbox.value:
                picked[item.object_id] = item
            else:
                picked.pop(item.object_id, None)
            _refresh_import_btn()
            page.update()

        def _load(item, label, descend):
            """Charge un dossier dans un thread : les appels WPD prennent
            de quelques dizaines de ms à plusieurs secondes selon le
            nombre d'objets, et figeraient l'UI Flet."""
            if descend:
                trail.append((label, item))
            elif len(trail) > 1:
                trail.pop()
            crumb_text.value = " › ".join(lbl for lbl, _ in trail)
            up_btn.disabled = len(trail) <= 1
            status_text.value = "Chargement…"
            list_view.controls.clear()
            page.update()
            load_token["n"] += 1
            current, token = trail[-1][1], load_token["n"]
            threading.Thread(target=lambda: _fill(current, token),
                             daemon=True).start()

        def _fill(current, token):
            if current is None:
                # Première ouverture : l'appareil est ouvert ici, dans un
                # thread de travail, et pas sur le thread UI (cf. la RÈGLE
                # plus haut). trail garde la racine pour les retours.
                try:
                    current = mtp_devices.MTPDevice(pnp_id).root()
                except Exception as exc:
                    _set_status(token, f"Erreur : {exc}")
                    return
                trail[0] = (trail[0][0], current)
            # PAS de "with" sur le pool : si le thread reste bloqué sur un
            # appel COM, la sortie du bloc attendrait sa fin
            # (shutdown(wait=True) implicite) et annulerait l'intérêt du
            # délai max. Le thread orphelin part à la fermeture de l'appli.
            pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
            future = pool.submit(mtp_devices.list_folder, current)
            try:
                # 90 s : marge large, uniquement pour éviter un blocage
                # définitif. Un dossier de 1600 photos se lit en moins
                # d'une seconde sur le Mi 10T de test.
                folders, files = future.result(timeout=90)
            except concurrent.futures.TimeoutError:
                _set_status(token, (
                    "Le téléphone ne répond pas (délai dépassé). Vérifie "
                    "qu'il est déverrouillé et que le transfert de "
                    "fichiers est bien autorisé, puis réessaie."))
                pool.shutdown(wait=False)
                return
            except Exception as exc:
                # Volontairement large : une exception non prévue ici
                # (signature COM, appareil débranché en cours de route...)
                # tuait le thread en silence et laissait le dialogue figé
                # sur "Recherche des photos..." pour toujours — c'était ça,
                # le "blocage" du premier essai réel (2026-08-07).
                _set_status(token, f"Erreur : {exc}")
                pool.shutdown(wait=False)
                return
            pool.shutdown(wait=False)

            rows = []
            for folder in folders:
                # Case = « copier ce dossier », clic sur la ligne = entrer
                # dedans. Les deux gestes sont distincts pour rester
                # utilisables au doigt.
                cb = ft.Checkbox(value=folder.object_id in picked,
                                 active_color=BLUE,
                                 on_change=lambda e, f=folder: _toggle(
                                     f, e.control))
                rows.append(ft.ListTile(
                    leading=cb,
                    title=ft.Text(folder.name, size=CONSTANTS.TEXT_SM,
                                  color=WHITE, no_wrap=True),
                    trailing=ft.Icon(ft.Icons.CHEVRON_RIGHT,
                                     color=LIGHT_GREY,
                                     size=CONSTANTS.ICON_SM),
                    dense=True,
                    on_click=lambda e, f=folder: _load(f, f.name, True),
                ))
            # Les photos sont listées pour voir ce que contient le dossier
            # avant de le cocher, mais sans case : on ne choisit pas photo
            # par photo ici.
            shown = 0
            for item in files:
                # Un dossier photo contient aussi des vidéos et des PDF
                # (Download surtout) : ils ne sont ni comptés ni copiés.
                if os.path.splitext(item.name)[1].lower() \
                        not in CONSTANTS.IMAGE_EXTS:
                    continue
                shown += 1
                if shown > 40:
                    continue
                details = [d for d in (
                    item.date.strftime("%d/%m/%Y") if item.date else "",
                    _format_size(item.size)) if d]
                rows.append(ft.ListTile(
                    leading=ft.Icon(ft.Icons.IMAGE_OUTLINED, color=GREY,
                                    size=CONSTANTS.ICON_SM),
                    title=ft.Text(item.name, size=CONSTANTS.TEXT_SM,
                                  color=LIGHT_GREY, no_wrap=True),
                    subtitle=ft.Text(" — ".join(details),
                                     size=CONSTANTS.TEXT_SM, color=GREY),
                    dense=True,
                ))
            if shown > 40:
                # Plafond d'affichage : rendre 1600 lignes fige Flet
                # plusieurs secondes, et ça ne sert à rien puisqu'on coche
                # le dossier entier.
                rows.append(ft.ListTile(
                    title=ft.Text(f"… et {shown - 40} autres photos",
                                  size=CONSTANTS.TEXT_SM, color=GREY,
                                  italic=True),
                    dense=True,
                ))
            parts = []
            if folders:
                parts.append(f"{len(folders)} dossier(s)")
            if shown:
                parts.append(f"{shown} photo(s)")

            def _show():
                list_view.controls = rows
                status_text.value = " — ".join(parts) or "Dossier vide"
                _refresh_import_btn()
                import_btn.on_click = lambda e: _confirm_mtp_import(
                    dlg, list(picked.values()))
            _apply(token, _show)

        up_btn.on_click = lambda e: _load(None, None, False)
        # La racine entre dans trail avec un item None : _fill l'ouvre
        # lui-même côté thread de travail.
        _load(None, description, True)

    def _close_mtp_dialog(dlg):
        dlg.open = False
        page.update()

    # Débit mesuré sur un Mi 10T en USB : ~33 Mo/s, soit 0,19 s pour une
    # photo de 6,3 Mo. Sert uniquement à annoncer une durée avant de lancer.
    _MTP_BYTES_PER_SEC = 33 * 1024 * 1024
    # Au-delà, on propose de n'en prendre qu'une partie : copier les 1637
    # photos de DCIM/Camera, c'est 9,9 Go et 5,3 min d'attente, alors qu'un
    # client vient en général imprimer ses photos récentes.
    _MTP_RECENT_COUNT = 200

    def _mtp_list_images(folders):
        """Liste les photos des dossiers donnés, les plus récentes en
        tête. Appelée depuis un thread de travail (appels MTP)."""
        items, total = [], 0
        seen = set()
        for folder in folders:
            # walk_files et pas list_folder : cocher DCIM doit prendre
            # Camera, Screenshots... sinon on ne copierait rien, ce
            # dossier ne contenant que des sous-dossiers sur Android.
            for item in mtp_devices.walk_files(folder):
                if item.object_id in seen:
                    continue
                if os.path.splitext(item.name)[1].lower() \
                        in CONSTANTS.IMAGE_EXTS:
                    seen.add(item.object_id)
                    items.append(item)
                    total += item.size or 0
        # Un seul tri global : cocher Camera + Screenshots doit donner
        # une suite chronologique, pas deux blocs accolés.
        items.sort(key=lambda f: (f.date is not None, f.date, f.name),
                   reverse=True)
        return items, total

    def _ask_mtp_copy(items, total, detail):
        if not items:
            _log_to_terminal(
                "[ATTENTION] Aucune photo trouvée", ORANGE, clear=True)
            return
        minutes = total / _MTP_BYTES_PER_SEC / 60
        duration = (f"{minutes:.0f} min" if minutes >= 1
                    else f"{total / _MTP_BYTES_PER_SEC:.0f} s")
        actions = [_dlg_btn(
            "Annuler", "cancel", on_click=lambda e: _close_mtp_dialog(ask_dlg))]
        if len(items) > _MTP_RECENT_COUNT:
            recent = items[:_MTP_RECENT_COUNT]
            recent_size = sum(i.size or 0 for i in recent)
            actions.append(_dlg_btn(
                f"Les {_MTP_RECENT_COUNT} plus récentes "
                f"({_format_size(recent_size)})",
                on_click=lambda e: (_close_mtp_dialog(ask_dlg),
                                    _start_mtp_copy(recent))))
        actions.append(_dlg_btn(
            f"Tout copier ({_format_size(total)}, {duration})",
            on_click=lambda e: (_close_mtp_dialog(ask_dlg),
                                _start_mtp_copy(items))))
        ask_dlg = _dialog(
            title=ft.Text("Copier depuis le téléphone",
                          size=CONSTANTS.TEXT_SM, color=WHITE),
            content=ft.Text(
                f"{len(items)} photo(s) {detail}, "
                f"{_format_size(total)} au total (~{duration}).\n\n"
                "Les photos sont copiées dans un dossier local, puis "
                "Hub s'ouvre dessus : tu y retrouves les vignettes, le "
                "plein écran, la sélection et le transfert vers TEMP.",
                color=WHITE),
            actions=actions,
        )
        ui_helpers.show_dialog(page, ask_dlg)

    def _confirm_mtp_import(dlg, folders):
        _close_mtp_dialog(dlg)
        if not folders:
            return

        def _work():
            try:
                items, total = _mtp_list_images(folders)
            except Exception as exc:
                _log_to_terminal(f"[ERREUR] {exc}", RED, clear=True)
                return
            _ask_mtp_copy(items, total,
                         f"dans {len(folders)} dossier(s)")

        _run_bg_action("Inventaire des photos du téléphone", _work)

    def _mtp_copy_all(pnp_id, description):
        # Bouton "Tout copier" sur la ligne du téléphone : évite la
        # navigation dossier par dossier quand on veut juste tout
        # rapatrier d'un coup (retour user — certaines machines montrent
        # encore des appareils MTP fantômes, autant limiter les allers-
        # retours dans l'arborescence en direct).
        def _work():
            try:
                root = mtp_devices.MTPDevice(pnp_id).root()
                items, total = _mtp_list_images([root])
            except Exception as exc:
                _log_to_terminal(f"[ERREUR] {exc}", RED, clear=True)
                return
            _ask_mtp_copy(items, total, f"sur {description}")

        _run_bg_action(f"Inventaire des photos de {description}", _work)

    def _start_mtp_copy(items):
        # Sous-dossier daté : deux imports successifs ne se mélangent pas,
        # et on retrouve celui du client précédent (même principe que le
        # sous-dossier daté de Transfert vers TEMP.py).
        dest = os.path.join(
            CONSTANTS.PHONE_IMPORT_FOLDER,
            datetime.datetime.now().strftime("%Y-%m-%d %Hh%M"))
        origin_tab_id = state["tab_id"]

        def _work():
            try:
                os.makedirs(dest, exist_ok=True)
            except OSError as exc:
                _log_to_terminal(
                    f"[ERREUR] Dossier d'import impossible : {exc}", RED)
                return
            # Navigation immédiate sur le dossier vide : les photos y
            # apparaissent au fur et à mesure, on peut commencer à
            # travailler sans attendre la fin (retour user : « il me faut
            # des feedback pour voir l'avancée »).
            _run_task(_tool_refresh, dest, None, origin_tab_id)
            done, errors, copied_bytes = 0, 0, 0
            total = len(items)
            for i, item in enumerate(items, 1):
                try:
                    item.download_to(dest)
                    done += 1
                    copied_bytes += item.size or 0
                except Exception as exc:
                    errors += 1
                    _log_to_terminal(f"[ERREUR] {item.name} : {exc}", RED)
                    continue
                _log_to_terminal(
                    f"[...] {i}/{total} — {item.name} "
                    f"({_format_size(copied_bytes)})", ORANGE)
                # Rafraîchit la grille toutes les 10 photos, mais JAMAIS si
                # une sélection est en cours : _tool_refresh passe par
                # _navigate, qui vide la sélection — ça effacerait le choix
                # en train d'être fait pendant la copie.
                if i % 10 == 0 and not selected:
                    _run_task(_tool_refresh, dest, None, origin_tab_id)
            if done:
                _log_to_terminal(
                    f"[OK] {done} photo(s) copiée(s) dans {dest}", BLUE)
            if errors:
                _log_to_terminal(
                    f"[ATTENTION] {errors} échec(s) — téléphone verrouillé "
                    "ou débranché en cours de copie ?", ORANGE)
            if not selected:
                _run_task(_tool_refresh, dest, None, origin_tab_id)

        _run_bg_action(
            f"Copie de {len(items)} photo(s) depuis le téléphone", _work)

    def _rmtree_with_progress(path, progress_text):
        # Décompte des sous-fichiers pendant la suppression d'un dossier
        # (retour user) — shutil.rmtree ne donne aucune progression, donc
        # on marche l'arbre nous-mêmes pour pouvoir logguer un pourcentage.
        sub_total = sum(len(files) for _root, _dirs, files in os.walk(path))
        if sub_total == 0:
            shutil.rmtree(path)
            return
        done = 0
        last_update = 0
        for root, dirs, files in os.walk(path, topdown=False):
            for f in files:
                try:
                    os.remove(os.path.join(root, f))
                except Exception:
                    pass
                done += 1
                now = time.time()
                if now - last_update >= 0.1 or done == sub_total:
                    last_update = now
                    pct = int(done * 100 / sub_total)
                    _terminal_set(
                        progress_text,
                        f"    ↳ {done}/{sub_total} sous-fichier(s) ({pct}%)")
            for d in dirs:
                try:
                    os.rmdir(os.path.join(root, d))
                except Exception:
                    pass
        # Le cache de miniatures (.thumbcache.db) peut être réécrit
        # pendant la suppression : le dossier restait avec ce seul
        # fichier caché (retour user, Projet_640px). On réessaie, puis
        # on signale l'échec au lieu d'afficher [OK].
        for _ in range(5):
            shutil.rmtree(path, ignore_errors=True)
            if not os.path.exists(path):
                return
            time.sleep(0.3)
        raise OSError("dossier toujours présent (fichier verrouillé ?)")

    def _do_delete(paths):
        folder = state["folder"]
        origin_tab_id = state["tab_id"]

        def _work():
            total = len(paths)
            for i, p in enumerate(paths, 1):
                name = os.path.basename(p)
                # Même détail ligne par ligne que le collage (retour
                # user) — sans ça, un gros lot ne donne aucun signe de
                # progression avant la fin.
                _log_to_terminal(f"[...] Suppression {i}/{total} : {name}",
                                 ORANGE)
                try:
                    # Plus de copie de sauvegarde avant suppression
                    # (retour user : lente sur les gros lots, inutile).
                    if os.path.isdir(p):
                        progress_text = ft.Text(
                            "", size=CONSTANTS.TERMINAL_FONT_SIZE,
                            color=BLUE, font_family="monospace")
                        _terminal_add(progress_text)
                        _rmtree_with_progress(p, progress_text)
                    else:
                        os.remove(p)
                    _select_discard(p)
                    _log_to_terminal(f"[OK] Supprimé : {name}", GREEN)
                except Exception as exc:
                    _log_to_terminal(f"[ERREUR] {name} : {exc}", RED)
            # Plus en attente d'envoi à l'IA (retour user).
            gone = {os.path.normcase(os.path.abspath(p)) for p in paths
                    if not os.path.exists(p)}
            for en in list(ai_pending_images):
                if os.path.normcase(os.path.abspath(en["path"])) in gone:
                    _ai_remove_image(en)
            _update_sel_count()
            _run_task(_tool_refresh, folder, None, origin_tab_id)

        _run_bg_action(f"Suppression de {len(paths)} élément(s)", _work)

    def _do_rotate(paths, degrees):
        # Reprend la logique de _rotate_current (viewer, ligne ~3157)
        # mais sur un lot de fichiers sélectionnés dans la grille plutôt
        # que sur la seule image ouverte dans le viewer — même écrasement
        # destructif de l'original (retour user), sans backup : la
        # rotation n'en a jamais fait ici (cf. _rotate_current).
        folder = state["folder"]
        origin_tab_id = state["tab_id"]

        def _work():
            total = len(paths)
            progress_text = ft.Text("", size=CONSTANTS.TERMINAL_FONT_SIZE,
                                    color=BLUE, font_family="monospace")
            _terminal_add(progress_text)

            rotated_n = 0
            last_update = 0
            for i, path in enumerate(paths, start=1):
                name = os.path.basename(path)
                now = time.time()
                if now - last_update >= 0.1 or i == total:
                    last_update = now
                    _terminal_set(progress_text, f"[{i}/{total}] {name}")
                ext = os.path.splitext(path)[1].lower()
                if ext not in CONSTANTS.ROTATABLE_EXTS:
                    continue
                try:
                    with PILImage.open(path) as im:
                        icc_profile = im.info.get("icc_profile")
                        rotated = im.rotate(degrees, expand=True)
                        if ext in (".jpg", ".jpeg"):
                            rotated = rotated.convert("RGB")
                    fmt = "JPEG" if ext in (".jpg", ".jpeg") else "PNG"
                    save_kwargs = ({"quality": 100, "subsampling": 0}
                                  if fmt == "JPEG" else {})
                    if icc_profile:
                        save_kwargs["icc_profile"] = icc_profile
                    rotated.save(path, fmt, **save_kwargs)
                    thumb_mem.pop(path, None)
                    rotated_n += 1
                except Exception as exc:
                    _log_to_terminal(
                        f"[ERREUR] {os.path.basename(path)} : {exc}", RED)
            if rotated_n:
                _log_to_terminal(f"[OK] {rotated_n} photo(s) pivotée(s)",
                                GREEN)
            _run_task(_tool_refresh, folder, None, origin_tab_id)

        _run_bg_action(f"Rotation de {len(paths)} élément(s)", _work)

    def _show_properties(paths):
        # Propriétés (retour user : tri du disque externe sans repasser
        # par Finder/Explorateur) : taille de chaque élément, du plus
        # gros au plus petit, calculée en fond (dossiers énormes).
        rows = ft.Column(spacing=6, scroll=ft.ScrollMode.AUTO, height=min(
            10 + 30 * len(paths), 420))
        total_t = ft.Text("Calcul…", size=CONSTANTS.TEXT_SM, color=WHITE,
                          weight=ft.FontWeight.W_600)
        dlg = _dialog(
            title=ft.Text("Propriétés"),
            content=ft.Column([total_t, ft.Divider(color=LIGHT_GREY), rows],
                              tight=True, width=520),
            actions=[_dlg_btn("Fermer", "cancel", on_click=lambda e: (
                setattr(dlg, "open", False), page.update()))])
        ui_helpers.show_dialog(page, dlg)

        def _n(k, word):
            return f"{k} {word}{'s' if k > 1 else ''}"

        def _dims(p):
            # Dimensions en px (retour user) ; vide si ce n'est pas une
            # image lisible par PIL.
            try:
                with PILImage.open(p) as im:
                    return f"{im.width}×{im.height} px"
            except Exception:
                return ""

        _EXIF_FR = {"Software": "Logiciel", "Make": "Marque",
                    "Model": "Appareil", "LensModel": "Objectif",
                    "DateTimeOriginal": "Prise le", "Artist": "Auteur",
                    "Copyright": "Copyright"}

        def _exif(p):
            # EXIF utiles seulement (retour user : savoir si le logiciel
            # / le GPS ont bien été retirés). XMP lu pour CreatorTool,
            # que Photoshop & co laissent souvent sans l'EXIF Software.
            from PIL import ExifTags
            try:
                with PILImage.open(p) as im:
                    ex = im.getexif()
                    tags = dict(ex)
                    tags.update(ex.get_ifd(ExifTags.IFD.Exif))
                    gps = bool(ex.get_ifd(ExifTags.IFD.GPSInfo))
                    xmp = im.info.get("xmp") or im.info.get(
                        "XML:com.adobe.xmp") or b""
            except Exception:
                return None
            out = [(fr, str(tags[k]).strip("\x00 ")[:80])
                   for k, name in ExifTags.TAGS.items()
                   if (fr := _EXIF_FR.get(name)) and tags.get(k)]
            if isinstance(xmp, str):
                xmp = xmp.encode("utf-8", "ignore")
            tool = re.search(rb'CreatorTool(?:="|>)([^"<]+)', xmp)
            if tool:
                out.append(("Logiciel (XMP)",
                            tool.group(1).decode("utf-8", "ignore")[:80]))
            if gps:
                out.append(("GPS", "Oui"))
            return out

        def _measure(p):
            if not os.path.isdir(p):
                return os.path.getsize(p), 1, 0
            size = files = dirs = 0
            for root, ds, fs in os.walk(p):
                dirs += len(ds)
                for f in fs:
                    try:
                        size += os.path.getsize(os.path.join(root, f))
                        files += 1
                    except OSError:
                        pass
            return size, files, dirs

        def _work():
            done, tf, td = [], 0, 0
            for p in paths:
                try:
                    size, nf, nd = _measure(p)
                except OSError:
                    continue
                tf, td = tf + nf, td + nd
                done.append((size, p, nf,
                             "" if os.path.isdir(p) else _dims(p)))
                done.sort(reverse=True)
                rows.controls = [ft.Row([
                    ft.Icon(ft.Icons.FOLDER if os.path.isdir(q)
                            else ft.Icons.INSERT_DRIVE_FILE_OUTLINED,
                            color=YELLOW if os.path.isdir(q) else BLUE,
                            size=CONSTANTS.ICON_SM),
                    ft.Text(os.path.basename(q.rstrip("/\\")) or q,
                            size=CONSTANTS.TEXT_SM, color=WHITE, expand=True,
                            no_wrap=True,
                            overflow=ft.TextOverflow.ELLIPSIS),
                    ft.Text(dm, size=CONSTANTS.TEXT_SM, color=VIOLET,
                            visible=bool(dm)),
                    ft.Text(_n(f, "fichier") if os.path.isdir(q) else
                            time.strftime("%d/%m/%Y", time.localtime(
                                os.path.getmtime(q))),
                            size=CONSTANTS.TEXT_SM, color=LIGHT_GREY),
                    ft.Text(_format_size(sz) or "0 o", width=90,
                            text_align=ft.TextAlign.RIGHT,
                            size=CONSTANTS.TEXT_SM, color=WHITE,
                            weight=ft.FontWeight.W_600),
                ], spacing=10) for sz, q, f, dm in done]
                total_t.value = (
                    f"{_format_size(sum(d[0] for d in done)) or '0 o'}"
                    f" · {_n(tf, 'fichier')}"
                    + (f" · {_n(td, 'dossier')}" if td else "")
                    + ("" if len(done) == len(paths) else " · calcul…"))
                _run_task(_refresh)
            if len(paths) == 1 and not os.path.isdir(paths[0]):
                ex = _exif(paths[0])
                if ex is not None:
                    rows.height = 420
                    rows.controls.append(ft.Text(
                        "EXIF" if ex else "Aucun EXIF",
                        size=CONSTANTS.TEXT_SM, weight=ft.FontWeight.W_600,
                        color=GREEN if not ex else VIOLET))
                    rows.controls += [ft.Row([
                        ft.Text(k, size=CONSTANTS.TEXT_SM, color=LIGHT_GREY,
                                width=170, no_wrap=True,
                                overflow=ft.TextOverflow.ELLIPSIS),
                        ft.Text(v, size=CONSTANTS.TEXT_SM, selectable=True,
                                expand=True, weight=ft.FontWeight.W_600,
                                color=YELLOW if k.startswith("Logiciel")
                                or k == "GPS" else WHITE),
                    ], spacing=10) for k, v in ex]
                    _run_task(_refresh)

        async def _refresh():
            page.update()

        threading.Thread(target=_work, daemon=True).start()

    def _do_zip(paths):
        folder = state["folder"]
        paths = [p for p in paths if os.path.exists(p)]
        if not folder or not paths:
            return
        origin_tab_id = state["tab_id"]
        name = (os.path.basename(folder) if len(paths) > 1
                else os.path.splitext(os.path.basename(paths[0]))[0])
        zip_path = _unique_dest(folder, f"{name}.zip")

        def _work():
            try:
                with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                    for p in paths:
                        if os.path.isdir(p):
                            base = os.path.dirname(p)
                            for root, _dirs, files in os.walk(p):
                                for f in files:
                                    full = os.path.join(root, f)
                                    zf.write(full, os.path.relpath(full, base))
                        else:
                            zf.write(p, os.path.basename(p))
                _log_to_terminal(
                    f"[OK] Archive créée : {os.path.basename(zip_path)}", YELLOW)
            except Exception as exc:
                _log_to_terminal(f"[ERREUR] Zip : {exc}", RED)
            _run_task(_tool_refresh, folder, None, origin_tab_id)

        _run_bg_action(f"Compression de {len(paths)} élément(s)", _work)

    def _extract_zip(zip_path):
        # Détection de dossier racine unique, comme Dashboard.pyw:5389-5405 :
        # si tout le contenu du zip est déjà sous un seul dossier, on
        # extrait directement à côté (pas de double niveau nom/nom/...).
        dest_dir = os.path.dirname(zip_path)
        zip_name = os.path.splitext(os.path.basename(zip_path))[0]
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = zf.namelist()
            top_levels = {n.split("/")[0] for n in names if n}
            if len(top_levels) == 1 and any("/" in n for n in names):
                extract_to = dest_dir
            else:
                extract_to = os.path.join(dest_dir, zip_name)
                os.makedirs(extract_to, exist_ok=True)
            zf.extractall(extract_to)

    def _confirm_delete_zips(zip_paths):
        names = "\n".join(os.path.basename(p) for p in zip_paths)
        ui_helpers.confirm_dialog(
            page, "Supprimer le(s) ZIP ?",
            lambda: _do_delete(zip_paths), _KEYPAD_COLORS,
            message=f"Voulez-vous supprimer :\n{names}",
            confirm_label="Supprimer", cancel_label="Conserver",
            confirm_color=RED)

    def _do_unzip(paths):
        # Décompresser (retour user : fonction absente de Hub, présente
        # dans Dashboard.pyw:5389-5441) — même logique de suppression du
        # ZIP source, gouvernée par CONSTANTS.DELETE_ZIP_AFTER_EXTRACT.
        zips = [p for p in paths if os.path.isfile(p)
               and os.path.splitext(p)[1].lower() == ".zip"]
        if not zips:
            return
        folder = state["folder"]

        def _work():
            extracted = []
            for zip_path in zips:
                try:
                    _extract_zip(zip_path)
                    extracted.append(zip_path)
                    _log_to_terminal(
                        f"[OK] Décompressé : {os.path.basename(zip_path)}", GREEN)
                except Exception as exc:
                    _log_to_terminal(
                        f"[ERREUR] Décompression {os.path.basename(zip_path)} : "
                        f"{exc}", RED)
            if not extracted:
                return
            if CONSTANTS.DELETE_ZIP_AFTER_EXTRACT:
                _do_delete(extracted)
            else:
                async def _show_confirm():
                    _navigate(folder)
                    _confirm_delete_zips(extracted)
                _run_task(_show_confirm)

        _run_bg_action(f"Décompression de {len(zips)} archive(s)", _work)

    def _copy_into(paths, dest_folder, move=False):
        name = os.path.basename(dest_folder)
        os.makedirs(dest_folder, exist_ok=True)
        copied = 0
        total = len(paths)
        for i, src in enumerate(paths, 1):
            if not os.path.isfile(src):
                continue
            _log_to_terminal(
                f"[...] {name} {i}/{total} : {os.path.basename(src)}",
                ORANGE)
            dest = _unique_dest(dest_folder, os.path.basename(src))
            try:
                (shutil.move if move else shutil.copy2)(src, dest)
                copied += 1
            except Exception as exc:
                _log_to_terminal(f"[ERREUR] {os.path.basename(src)} : {exc}", RED)
        if copied:
            verb = "déplacé(s)" if move else "copié(s)"
            _log_to_terminal(
                f"[OK] {copied} fichier(s) {verb} dans {name}/", BLUE)

    def _do_copy_to_selection(paths):
        folder = state["folder"]
        if not folder:
            return
        # Tout est DÉPLACÉ (retour user) : sélection -> SELECTION, reste
        # des fichiers -> AUTRES. Dossiers exclus, seulement les fichiers.
        chosen = set(paths)
        others = [p for p in content["imgs"] + content["other"]
                  if p not in chosen]
        selection_folder = os.path.join(folder, "SELECTION")
        # Sans sélection, tout va dans SELECTION : pas de AUTRES. Pas
        # `selected` ici : _close_actions l'a déjà vidé (AUTRES jamais créé,
        # retour user).
        with_others = bool(others) and paths != content["imgs"]

        # En arrière-plan comme coller/supprimer (retour user : l'UI
        # gelait pendant le déplacement de gros lots RAW/vidéos).
        def _work():
            _copy_into(paths, selection_folder, move=True)
            if with_others:
                _copy_into(others, os.path.join(folder, "AUTRES"),
                           move=True)

            async def _go():
                _navigate(selection_folder)

            _run_task(_go)

        _run_bg_action(f"Tri de {len(paths)} fichier(s)", _work)


    def _rename_item(paths):
        path = paths[0] if paths else None
        if not path or not os.path.exists(path):
            return
        parent = os.path.dirname(path)
        current_name = os.path.basename(path)
        stem, ext = os.path.splitext(current_name)
        name_field = ft.TextField(
            value=stem if ext else current_name,
            suffix=ft.Text(ext, color=GREY) if ext else None,
            autofocus=True, width=320, bgcolor=DARK,
            border=CONSTANTS.input_border(GREY),
            color=WHITE)

        fired = {"done": False}

        def _cancel(event):
            dlg.open = False
            page.update()

        def _confirm(event):
            if fired["done"]:
                return
            fired["done"] = True
            new_stem = (name_field.value or "").strip()
            dlg.open = False
            page.update()
            if not new_stem:
                return
            new_name = new_stem + ext
            if new_name == current_name:
                return
            new_path = os.path.join(parent, new_name)
            try:
                os.rename(path, new_path)
            except OSError as exc:
                _log_to_terminal(f"[ERREUR] Renommage : {exc}", RED, clear=True)
                return
            _log_to_terminal(f"[OK] Renommé : {current_name} → {new_name}", GREEN,
                            clear=True)
            _select_discard(path)
            _navigate(parent)

        name_field.on_submit = _confirm
        dlg = _dialog(
            title=ft.Text("Renommer", size=CONSTANTS.TEXT_SM, color=WHITE),
            content=name_field,
            actions=[
                _dlg_btn("Annuler", "cancel", on_click=_cancel),
                _dlg_btn("Renommer", "primary", on_click=_confirm),
            ],
        )
        ui_helpers.show_dialog(page, dlg)
        _run_task(_focus_dialog_field, name_field)

    _KEYPAD_COLORS = {"dark": DARK, "red": RED, "grey": GREY,
                      "green": GREEN, "white": WHITE}

    # ── Pavé numérique tactile en overlay (retour user : "plus lisible et
    # plus pratique" qu'un pavé intégré dans le dialogue, comme dans
    # Retouche photo.pyw) — un seul dialogue partagé par tous les champs
    # numériques du Hub plutôt qu'un pavé par dialogue.
    _keypad_state = {"fn": None, "refocus_field": None}
    # Fermer le popup redonne le focus au champ qui l'a ouvert, ce qui
    # redéclenche aussitôt son on_focus et rouvrirait le popup (retour
    # user, même bug que Retouche photo.pyw) — on ignore ce refocus
    # fantôme juste après validation.
    _keypad_suppress_focus = {"id": None}
    _keypad_value_field = ft.TextField(
        value="0", autofocus=True, text_align=ft.TextAlign.CENTER,
        bgcolor=DARK, color=WHITE, width=140,
        border=CONSTANTS.input_border(GREY),
        keyboard_type=ft.KeyboardType.NUMBER)

    def _apply_keypad_dialog(e=None):
        try:
            v = float((_keypad_value_field.value or "").replace(",", "."))
        except ValueError:
            return
        _keypad_dialog.open = False
        page.update()
        fn = _keypad_state["fn"]
        refocus_field = _keypad_state["refocus_field"]
        if refocus_field is not None:
            _keypad_suppress_focus["id"] = id(refocus_field)
        if fn is not None:
            fn(v)

    _keypad_value_field.on_submit = _apply_keypad_dialog
    _keypad_title = ft.Text("Valeur", size=CONSTANTS.TEXT_SM, color=WHITE)
    _keypad_dialog = _dialog(
        title=_keypad_title,
        content=ft.Column(
            [_keypad_value_field,
             ui_helpers.numeric_keypad(
                 page, _keypad_value_field, _KEYPAD_COLORS,
                 on_confirm=_apply_keypad_dialog, allow_decimal=True)],
            tight=True, spacing=CONSTANTS.SPACE_SM,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER))
    page.overlay.append(_keypad_dialog)

    def _attach_keypad(field, is_int=False, on_apply=None):
        """Attache le pavé numérique en overlay à `field` : le toucher
        ouvre le popup pré-rempli de sa valeur actuelle ; valider réécrit
        `field` et referme (et appelle `on_apply(v)` si fourni, ex. pour
        soumettre directement le dialogue parent comme le faisait avant
        le bouton ✓ du pavé intégré)."""
        def _open_editor(e):
            if _keypad_suppress_focus["id"] == id(field):
                _keypad_suppress_focus["id"] = None
                return
            try:
                current = float((field.value or "0").replace(",", "."))
            except ValueError:
                current = 0.0

            def _apply(v):
                field.value = str(int(v)) if is_int else str(v)
                field.update()
                if on_apply is not None:
                    on_apply(v)

            _keypad_value_field.value = (
                str(int(current)) if current.is_integer() else str(current))
            _keypad_state["fn"] = _apply
            _keypad_state["refocus_field"] = field
            _keypad_title.value = "Valeur"
            _keypad_value_field.hint_text = None
            _keypad_dialog.open = True
            page.update()
        field.on_focus = _open_editor

    def _set_print_count(paths):
        # Préfixe "NX_" lu par Recadrage automatique.py (mode fit) pour
        # savoir combien de copies d'une image tuiler sur le canevas —
        # cf. extract_copy_count_from_filename.
        # Sans sélection, tout le dossier : sert notamment à remettre
        # l'ensemble des photos à 0 d'un coup (retour user). Même idiome
        # que le bouton Imprimer — sélection, sinon dossier entier.
        targets = [p for p in (list(paths) or content["imgs"])
                   if os.path.exists(p)]
        if not targets:
            return
        parent = os.path.dirname(targets[0])
        match = re.match(r"^(\d+)[xX]_", os.path.basename(targets[0]))
        current_count = int(match.group(1)) if match else 1

        # Pavé numérique seul, sans dialogue intermédiaire (retour user).
        # Champ vide : on tape directement le nouveau nombre ; l'ancien
        # reste en filigrane, sur un seul fichier seulement.
        def _confirm(v):
            count = int(v)
            label = "sans préfixe" if count <= 0 else f"{count}X_"
            _log_to_terminal(
                f"Nombre d'impressions → {label} "
                f"({len(targets)} fichier(s))…", clear=True)
            # Renommages séquentiels : os.rename est quasi instantané en
            # local, ça ne se voit pas même sur un gros dossier. À passer
            # dans un thread si un jour ça sert sur un partage réseau lent.
            renamed = 0
            for path in targets:
                current_name = os.path.basename(path)
                # 0 (ou moins) = pas de préfixe du tout ; 1 garde bien
                # "1X_", qui n'est pas la même chose qu'un nom nu : le
                # préfixe dit « tirage commandé, en 1 exemplaire »,
                # l'absence de préfixe dit « pas de tirage » (retour user).
                hit = re.match(r"^(\d+)[xX]_", current_name)
                clean_name = current_name[hit.end():] if hit else current_name
                new_name = (clean_name if count <= 0
                            else f"{count}X_{clean_name}")
                if new_name == current_name:
                    continue
                try:
                    os.rename(path, os.path.join(
                        os.path.dirname(path), new_name))
                except OSError as exc:
                    _log_to_terminal(f"[ERREUR] {current_name} : {exc}", RED)
                    continue
                _select_discard(path)
                renamed += 1
            _log_to_terminal(
                f"[OK] Nombre d'impressions : {renamed} fichier(s) "
                f"renommé(s) en {label}", GREEN)
            _navigate(parent)

        _keypad_title.value = "Nombre d'impressions"
        _keypad_value_field.value = ""
        _keypad_value_field.hint_text = (
            str(current_count) if len(targets) == 1 else None)
        _keypad_state["fn"] = _confirm
        _keypad_state["refocus_field"] = None
        _keypad_dialog.open = True
        page.update()
        _run_task(_focus_dialog_field, _keypad_value_field)

    def _folder_unit_price(format_name, total_count):
        """Même tarif dégressif que Recadrage manuel.pyw::_unit_price /
        kiosk_flet.pyw::_get_unit_price (CONSTANTS.STUDIOS / CONSTANTS.PRINTS),
        piloté par state["tariff_mode"]. `None` si le format (nom du
        sous-dossier) n'est pas tarifé."""
        return CONSTANTS.unit_price(format_name, total_count,
                                    state["tariff_mode"])

    def _update_commande_file(event=None):
        """(Re)génère commande.txt à la racine du dossier ouvert à partir
        des préfixes NX_ déjà présents dans ses sous-dossiers (un
        sous-dossier = un format) — même logique que
        Recadrage manuel.pyw::_write_commande_file. Permet de recalculer
        la commande après avoir changé le nombre d'impressions de
        plusieurs photos via _set_print_count, sans rouvrir cet outil
        (retour user)."""
        folder = state["folder"]
        if not folder:
            return
        commande_path = os.path.join(folder, "commande.txt")
        if not os.path.isfile(commande_path):
            # Lancé depuis un sous-dossier de format ouvert dans Hub (ex.
            # "10x15") : commande.txt est en réalité dans le dossier parent
            # -> on remonte d'un cran avant d'abandonner (retour user).
            parent = os.path.dirname(folder)
            parent_commande = os.path.join(parent, "commande.txt")
            if parent and os.path.isfile(parent_commande):
                folder = parent
                commande_path = parent_commande
            else:
                _log_to_terminal("[ERREUR] Pas de commande.txt dans ce dossier", RED)
                return

        def _fmt_eur(value):
            return f"{value:.2f}".replace(".", ",") + "€"

        try:
            subfolders = sorted(
                d for d in os.listdir(folder)
                if os.path.isdir(os.path.join(folder, d)))
            lines = []
            grand_total_price = 0.0
            any_priced = False
            for sub in subfolders:
                sub_path = os.path.join(folder, sub)
                rows = []
                subtotal_qty = 0
                for name in sorted(os.listdir(sub_path)):
                    # \W* : tolère un caractère invisible en tête de nom
                    # (retour user : 13 impressions, commande à 11 — un
                    # fichier NX_ ignoré sans rien dire).
                    match = re.match(r'^\W*(\d+)\s*[xX×хХ]_', name)
                    if not match:
                        if (not name.startswith(".") and
                                os.path.splitext(name)[1].lower()
                                in CONSTANTS.IMAGE_EXTS):
                            _log_to_terminal(
                                f"[WARN] {sub}/{name!r} ignoré "
                                "(pas de préfixe NX_)", ORANGE)
                        continue
                    copies = int(match.group(1))
                    rows.append((copies, name[match.end():]))
                    subtotal_qty += copies
                if not rows:
                    continue
                lines.append(f"[{sub}]")
                for copies, clean_name in rows:
                    lines.append(f"{copies}X {clean_name}")
                lines.append("-------------------------------------")
                unit = _folder_unit_price(sub, subtotal_qty)
                if unit is None:
                    lines.append(f"{subtotal_qty} photo(s) (non tarifé)")
                else:
                    sub_price = round(subtotal_qty * unit, 2)
                    grand_total_price += sub_price
                    any_priced = True
                    lines.append(
                        f"{subtotal_qty} photo(s) = {_fmt_eur(sub_price)}")
                lines.append("")
            if state["tariff_mode"] == "PRINTS" and any_priced:
                grand_total_price += CONSTANTS.ORDER_SETUP_FEE
                lines.append("+ Frais d'amorçage = "
                             f"{_fmt_eur(CONSTANTS.ORDER_SETUP_FEE)}")
            lines.append("======================")
            lines.append(f"TOTAL = {_fmt_eur(grand_total_price)}")
            with open(commande_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines))
        except OSError as exc:
            _log_to_terminal(f"[ERREUR] commande.txt : {exc}", RED)
            return
        _log_to_terminal("[OK] commande.txt mis à jour", GREEN)
        # Bloc-notes ouvert sur ce commande.txt : le recharger, sinon il
        # garde l'ancienne version à l'écran — et l'autosave risquait de
        # la réécrire par-dessus le recalcul (retour user : 11 affichés
        # au lieu de 13, alors que le fichier sur disque était bon).
        if (os.path.normcase(os.path.abspath(note_target.get("path") or ""))
                == os.path.normcase(os.path.abspath(commande_path))):
            _notes_load()
            page.update()


    def _add_open_with_program(event=None):
        label_field = ft.TextField(hint_text="Nom (ex. Photoshop)", autofocus=True,
                                   width=280, bgcolor=DARK,
                                   border=CONSTANTS.input_border(BLUE),
                                   color=WHITE, text_size=CONSTANTS.TEXT_SM,
                                   height=CONSTANTS.HUB_DIALOG_FIELD_HEIGHT,
                                   content_padding=ft.Padding(8, 4, 8, 4))
        exe_field = ft.TextField(hint_text="Chemin de l'exécutable", width=280,
                                 bgcolor=DARK,
                                 border=CONSTANTS.input_border(BLUE),
                                 color=WHITE,
                                 text_size=CONSTANTS.TEXT_SM,
                                 height=CONSTANTS.HUB_DIALOG_FIELD_HEIGHT,
                                 content_padding=ft.Padding(8, 4, 8, 4))

        def _cancel(event):
            dlg.open = False
            page.update()

        def _confirm(event):
            label = (label_field.value or "").strip()
            exe = (exe_field.value or "").strip()
            if not label or not exe:
                return
            programs = _load_open_with_programs()
            programs.append({"label": label, "exe": exe})
            _save_open_with_programs(programs)
            dlg.open = False
            page.update()

        exe_field.on_submit = _confirm  # ENTER valide (retour user)

        dlg = _dialog(
            title=ft.Text("Ajouter un programme", size=CONSTANTS.TEXT_SM, color=WHITE),
            content=ft.Column([label_field, exe_field], spacing=8, tight=True,
                              width=280),
            actions=[
                _dlg_btn("Annuler", "cancel", on_click=_cancel),
                _dlg_btn("Ajouter", "primary", on_click=_confirm),
            ],
        )
        ui_helpers.show_dialog(page, dlg)
        _run_task(_focus_dialog_field, label_field)

    # ─── Onglets multi-dossiers (suite) ─────────────────────────────────
    def _find_tab(tab_id):
        return next((t for t in tabs if t["id"] == tab_id), None)

    def _snapshot_active_tab():
        """Recopie le dossier + la sélection courants dans l'entrée de
        l'onglet actif avant de basculer ailleurs — sans ça, revenir sur
        cet onglet plus tard perdrait la navigation faite pendant qu'il
        était affiché."""
        tab = _find_tab(state["tab_id"])
        if tab is not None:
            tab["folder"] = state["folder"]
            tab["selected"] = list(selected)

    def _tab_label_text(tab):
        # Onglet actif : label dérivé de state["folder"] (toujours à
        # jour, y compris pendant une navigation en profondeur dans le
        # même onglet) ; onglet inactif : dernière valeur mémorisée par
        # _snapshot_active_tab().
        is_active = tab["id"] == state["tab_id"]
        folder = state["folder"] if is_active else tab["folder"]
        if not folder:
            return "Nouvel onglet"
        return os.path.basename(folder.rstrip(os.sep))

    def _render_tab_bar(row, tabs_list, active_id, label_fn, select_fn,
                        close_fn, new_fn):
        # Générique : sert la barre d'onglets du panneau Fichiers ET,
        # en Phase 2, celle du panneau droit (Total Commander) — mêmes
        # contrôles, juste des listes/handlers différents.
        row.controls.clear()
        for tab in tabs_list:
            is_active = tab["id"] == active_id
            label = ft.Text(
                label_fn(tab), size=CONSTANTS.TEXT_SM,
                no_wrap=True,
                max_lines=1, overflow=ft.TextOverflow.ELLIPSIS, width=140)
            close_btn = ft.IconButton(
                ft.Icons.CLOSE, icon_size=14, icon_color=LIGHT_GREY,
                tooltip="Fermer l'onglet", visible=len(tabs_list) > 1,
                on_click=lambda e, tid=tab["id"]: close_fn(tid),
                style=ft.ButtonStyle(padding=0), width=22, height=22)
            box = ft.Container(
                content=ft.Row(
                    [label, close_btn], spacing=2, tight=True,
                    vertical_alignment=ft.CrossAxisAlignment.CENTER),
                padding=ft.Padding(10, 6, 4, 6), ink=True,
                on_click=lambda e, tid=tab["id"]: select_fn(tid))
            # Actif néon, inactifs neutres (retour user).
            ui_helpers.neon_tab(box, label, is_active)
            row.controls.append(box)
        row.controls.append(ft.IconButton(
            ft.Icons.ADD, icon_size=16, icon_color=BLUE,
            tooltip="Nouvel onglet", on_click=new_fn))
        try:
            row.update()
        except Exception:
            pass

    def _save_tabs_state():
        # Persisté à chaque changement (nouvel onglet, fermeture,
        # bascule, ou simple navigation dans l'onglet actif — cf. l'appel
        # à _render_folder_tabs() en fin de _navigate()) : pas besoin
        # d'un hook dédié à la fermeture de l'app, l'état sur disque est
        # déjà à jour en continu (retour user : retrouver au démarrage
        # les dossiers laissés ouverts avant un arrêt/redémarrage).
        folders = [state["folder"] if tab["id"] == state["tab_id"]
                  else tab["folder"] for tab in tabs]
        active_idx = next(
            (i for i, t in enumerate(tabs) if t["id"] == state["tab_id"]), 0)
        _save_open_tabs([f or "" for f in folders], active_idx)

    def _render_folder_tabs():
        _render_tab_bar(folder_tabs_row, tabs, state["tab_id"],
                        _tab_label_text, _select_folder_tab,
                        _close_folder_tab, _new_folder_tab)
        _save_tabs_state()

    def _restore_tab(tab_id):
        """Active l'onglet `tab_id` : rescane son dossier (content n'est
        jamais mis en cache par onglet, cf. commentaire de tête) et
        ré-applique sa sélection mémorisée, filtrée aux chemins qui
        existent encore sur disque."""
        tab = _find_tab(tab_id)
        if tab is None:
            return
        state["tab_id"] = tab_id
        selected.clear()
        if tab["folder"]:
            _navigate(tab["folder"])
        else:
            content["dirs"], content["imgs"], content["other"] = [], [], []
            content["mtime"] = {}
            state["folder"] = None
            files_path.value = ""
        _select_update(p for p in tab["selected"] if os.path.exists(p))
        _update_sel_count()
        _render()
        _render_folder_tabs()

    def _select_folder_tab(tab_id, event=None):
        if tab_id == state["tab_id"]:
            return
        _snapshot_active_tab()
        _restore_tab(tab_id)

    def _new_folder_tab(event=None):
        _snapshot_active_tab()
        _next_tab_id["n"] += 1
        tab_id = _next_tab_id["n"]
        tabs.append({"id": tab_id, "folder": None, "selected": []})
        _restore_tab(tab_id)
        _toggle_open_menu()

    def _open_folder_new_tab(paths):
        if len(paths) != 1 or not os.path.isdir(paths[0]):
            return
        path = paths[0]
        _snapshot_active_tab()
        _next_tab_id["n"] += 1
        tab_id = _next_tab_id["n"]
        tabs.append({"id": tab_id, "folder": None, "selected": []})
        _restore_tab(tab_id)
        _navigate(path)

    def _close_folder_tab(tab_id, event=None):
        if len(tabs) <= 1:
            return   # toujours >= 1 onglet
        idx = next((i for i, t in enumerate(tabs) if t["id"] == tab_id), None)
        if idx is None:
            return
        if tab_id == state["tab_id"]:
            # Bascule sur le voisin AVANT de retirer l'onglet fermé de la
            # liste — jamais de tab_id actif orphelin entre les deux.
            neighbor = tabs[idx + 1] if idx + 1 < len(tabs) else tabs[idx - 1]
            _restore_tab(neighbor["id"])
        tabs[:] = [t for t in tabs if t["id"] != tab_id]
        _render_folder_tabs()

    def _scan_async(*args):
        # Un fil par lecture, pas un pool : deux lectures bloquées sur le
        # NAS empêchaient d'ouvrir même un dossier local (retour user).
        fut = concurrent.futures.Future()

        def _work():
            try:
                fut.set_result(_scan_folder(*args))
            except Exception as exc:
                fut.set_exception(exc)
        threading.Thread(target=_work, daemon=True).start()
        return fut

    def _scan_folder(path, hide_hidden):
        # Thread-safe : aucune touche à l'UI (lu hors thread si lent).
        entries = list(os.scandir(path))
        exts = (CONSTANTS.IMAGE_EXTS | CONSTANTS.HUB_VECTOR_EXTS
                | CONSTANTS.RAW_EXTS | CONSTANTS.VIDEO_EXTS)
        dirs, imgs, other = [], [], []
        mtimes = {}
        for e in entries:
            if CONSTANTS.is_os_junk(e.name, e.is_dir()):
                continue
            if hide_hidden and _is_hidden_entry(e):
                continue
            try:
                # entry.stat() vient du scandir déjà fait (gratuit sous
                # Windows) — alimente le cache mtime lu par _sort_key.
                mtimes[e.path] = e.stat().st_mtime
            except OSError:
                pass
            if e.is_dir():
                dirs.append(e.path)
            elif os.path.splitext(e.name)[1].lower() in exts:
                imgs.append(e.path)
            else:
                other.append(e.path)
        return dirs, imgs, other, mtimes

    def _exists(test, path):
        """`os.path.isdir`/`isfile` sans figer Hub : un partage réseau
        bloqué arrêtait tous les onglets. Sans réponse en 0,15 s, on dit
        oui, la lecture qui suit affichera l'erreur."""
        found = [True]
        t = threading.Thread(
            target=lambda: found.__setitem__(0, test(path)), daemon=True)
        t.start()
        t.join(0.15)
        return found[0]

    def _navigate(path):
        path = os.path.normpath(path)
        if not _exists(os.path.isdir, path):
            return
        state["folder"] = path
        state["thumb_token"] += 1        # annule un chargement en cours
        files_path.value = path
        _add_recent(path)
        create_file_btn.disabled = False
        create_list_btn.disabled = False
        selected.clear()
        # Une recherche périmée après une action (suppression, déplacement,
        # outil lancé sur les résultats...) masquerait le contenu rechargé :
        # _navigate() est le point de passage commun à toute action sur
        # fichiers (cf. _do_delete/_do_paste/_tool_refresh...), donc on y
        # réinitialise la recherche plutôt qu'à chaque site d'appel.
        _search_debounce["token"] += 1   # annule un rendu de frappe en attente
        state["search"] = ""
        search_field.value = ""
        # Jeton propre à la navigation : celui des miniatures bouge à
        # chaque rendu (onglet, liste…) et le dossier lu était jeté,
        # voile « Lecture du dossier » sans fin (retour user).
        token = state["nav_token"] = state.get("nav_token", 0) + 1
        fut = _scan_async(path, state["hide_hidden"])
        try:
            # Dossier normal : rendu synchrone comme avant. NAS/SD lente :
            # Hub ne se fige plus (audit), on finit quand le scan revient.
            res = fut.result(timeout=0.15)
        except concurrent.futures.TimeoutError:
            ui_helpers.set_busy_veil(files_veil, True)
            page.update()

            async def _finish():
                try:
                    r = await asyncio.wrap_future(fut)
                except OSError as exc:
                    r = exc
                if state["nav_token"] == token:
                    _navigate_done(path, r)
            _run_task(_finish)
            return
        except OSError as exc:
            res = exc
        _navigate_done(path, res)

    _cascade_ready = [False]

    def _navigate_done(path, res):
        ui_helpers.set_busy_veil(files_veil, False)
        if isinstance(res, OSError):
            exc = res
            content["dirs"], content["imgs"], content["other"] = [], [], []
            files_list.controls.clear()
            files_list.controls.append(ft.Text(str(exc), color=WHITE))
            files_body.content = files_list
            _render_folder_tabs()
            page.update()
            return
        dirs, imgs, other, mtimes = res
        content["mtime"] = mtimes
        content["dirs"] = sorted(dirs, key=lambda p: os.path.basename(p).lower())
        content["imgs"] = sorted(imgs, key=lambda p: os.path.basename(p).lower())
        content["other"] = sorted(other, key=lambda p: os.path.basename(p).lower())
        _update_sel_count()
        anim = _cascade_ready[0] and state.get("surface") == "files"
        if anim:   # voile pendant le rendu, levé par la cascade
            files_body.animate_opacity = ft.Animation(0)
            files_body.opacity = 0
        _render()
        _render_folder_tabs()
        # Changement d'onglet dossier : les fichiers arrivent en cascade
        # au lieu de clignoter (retour user). Pas au 1er chargement : le
        # démarrage fait déjà boutons puis fichiers.
        if anim:
            try:
                _cascade_in(list((files_grid if files_grid.visible
                                  else files_list).controls),
                            unveil=[files_body])
            except Exception:   # animation seulement
                files_body.opacity = 1
                page.update()
        _cascade_ready[0] = True
        _run_task(_focus_files_grid)

    async def _focus_files_grid():
        # Après une navigation, le clavier va à la grille, pas au Terminal
        # ni au Bloc-notes : Ctrl+V doit coller tout de suite dans le
        # dossier ouvert (retour user). Flet n'a pas de blur() : on retire
        # le focus des champs en le donnant à un bouton de la barre.
        await asyncio.sleep(0.08)
        _kb_suspend["count"] = 0
        _focused_input["name"] = None
        if state["surface"] != "files":
            # Navigation lancée par l'IA depuis l'onglet IA : donner le
            # focus à un bouton masqué peut faire tomber le client Flet
            # (redémarrage pendant un travail de Muse, retour user).
            return
        try:
            await parent_folder_btn.focus()
        except Exception:
            pass

    def _on_files_path_submit(event):
        raw = (files_path.value or "").strip().strip('"').strip("'")
        if raw and _exists(os.path.isdir, raw):
            files_path.error = None
            _navigate(raw)
        else:
            files_path.error = "Dossier introuvable"
            files_path.value = state["folder"] or ""
        files_path.update()

    def _on_files_path_blur(event):
        _resume_kb(event)
        files_path.error = None
        files_path.value = state["folder"] or ""
        files_path.update()

    files_path.on_submit = _on_files_path_submit
    files_path.on_blur = _on_files_path_blur

    async def _pick_folder(event):
        folder = await ft.FilePicker().get_directory_path(
            dialog_title="Dossier d'images",
            initial_directory=state["folder"] or None)
        if folder:
            _navigate(folder)

    def _toggle_all(event):
        # Opère sur les éléments visibles (recherche / "afficher ma
        # sélection" appliqués), pas tout le dossier. Dès qu'il y a une
        # sélection (même partielle), le premier appui l'efface d'abord ;
        # il faut rappuyer (sélection vide) pour tout sélectionner —
        # évite d'écraser une sélection partielle par accident (retour user).
        if selected:
            selected.clear()
            _log_to_terminal("[OK] Sélection effacée", GREEN)
        else:
            # Uniquement les fichiers (images + autres), pas les
            # sous-dossiers (retour user).
            _dirs, imgs, other = _visible_entries()
            _select_update(_merge_files_sorted(imgs, other))
            _log_to_terminal(f"[OK] {len(selected)} élément(s) sélectionné(s)", BLUE)
        _update_sel_count()
        _render()

    def _invert(event):
        current = set(selected)
        new = [p for p in content["dirs"] + content["imgs"] + content["other"]
              if p not in current]
        selected.clear()
        _select_update(new)
        _update_sel_count()
        _render()
        _log_to_terminal(
            f"[OK] Sélection inversée — {len(selected)} élément(s) sélectionné(s)",
            BLUE)

    def _file_date(path):
        mtime = content["mtime"].get(path)
        if mtime is None:
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                return None
        return datetime.date.fromtimestamp(mtime)

    def _select_same_date(event=None):
        """Comme Dashboard.pyw:6553-6577 (select_same_date) : sélectionne
        tous les fichiers du dossier pris à la même date (mtime) que le
        dernier fichier sélectionné — additif, ne supprime rien."""
        ref_path = state["last_selected"]
        if not ref_path or ref_path not in selected:
            _log_to_terminal(
                "[ATTENTION] Aucun fichier sélectionné comme référence", ORANGE)
            return
        ref_date = _file_date(ref_path)
        if ref_date is None:
            _log_to_terminal(
                "[ERREUR] Impossible de lire la date du fichier de référence", RED)
            return
        added = 0
        for fpath in content["imgs"] + content["other"]:
            if fpath in selected:
                continue
            if _file_date(fpath) == ref_date:
                _select_add(fpath)
                added += 1
        _update_sel_count()
        _render()
        _log_to_terminal(
            f"[OK] {len(selected)} fichier(s) du {ref_date.strftime('%d/%m/%Y')} "
            f"sélectionné(s) (+{added} ajouté(s))", BLUE)

    # Filtre d'affichage en un seul contrôle (retour user) : éléments
    # cachés masqués / tout afficher / sélection uniquement.
    VIEW_FILTERS = [("Masquer cachés", True, False),
                    ("Tout afficher", False, False),
                    ("Sélection", True, True)]

    def _on_view_filter_change(event):
        _label, hide, only_sel = VIEW_FILTERS[view_filter.selected_index]
        _style_view_filter()
        hide_changed = hide != state["hide_hidden"]
        state["hide_hidden"], state["only_selected"] = hide, only_sel
        if hide_changed and state["folder"]:
            # Le rescan vide la sélection : on la remet telle quelle
            # (retour user : sélection d'une cliente perdue en changeant
            # de filtre).
            keep = list(selected)
            _navigate(state["folder"])
            _select_update(keep)
            _update_sel_count()
            _render()
        else:
            _render()

    def _style_view_filter():
        # Le curseur natif fait la pastille active : toute la largeur du
        # segment, glisse d'un choix à l'autre.
        view_filter.thumb_color = ui_helpers.mix(BLUE, ACTIVE_BASE, 0.3)
        view_filter.bgcolor = hub_theme.hex_("#1E222A")
        for k, c in enumerate(view_filter_cells):
            on = k == view_filter.selected_index
            c.content.color = (ui_helpers.mix(BLUE, "#FFFFFF", 0.6) if on
                               else LIGHT_GREY)
            c.content.weight = ft.FontWeight.W_600 if on else None

    def _toggle_tariff(event):
        state["tariff_mode"] = "PRINTS" if event.control.value else "STUDIOS"
        event.control.label = ("Tarif Impression" if event.control.value
                                else "Tarif Studio")
        page.update()

    def _toggle_order_mode(event):
        # Bascule inline (case à cocher <-> badge commande sur chaque
        # vignette) — pas de clic droit, pas de menu déroulant caché.
        order_mode["value"] = not order_mode["value"]
        order_mode_btn.style = ft.ButtonStyle(
            bgcolor=ORANGE if order_mode["value"] else GREY)
        order_mode_icon.color = (
            DARK if order_mode["value"] else ORANGE)
        # "Créer le dossier de commande" n'a de sens qu'en mode commande —
        # masqué le reste du temps (retour user).
        create_order_btn.visible = order_mode["value"]
        if not order_mode["value"]:
            # Retour au mode normal : la sélection (cases à cocher) ET la
            # commande en cours (formats/tirages par photo) repartent de
            # zéro — sinon les tailles restaient en place même en changeant
            # de dossier, puisque `order` est persisté indépendamment du
            # dossier affiché (retour user).
            selected.clear()
            _update_sel_count()
            order.clear()
            order_bw.clear()
            _save_order(order)
            _save_order_bw(order_bw)
        _render()

    def _mini_btn(icon, on_click):
        return ft.Container(
            content=ft.Icon(icon, size=CONSTANTS.ICON_SM, color=ICON_ACTION),
            width=CONSTANTS.HUB_TOOLBAR_H, height=CONSTANTS.HUB_TOOLBAR_H,
            border_radius=CONSTANTS.BUTTON_RADIUS, bgcolor=GREY,
            alignment=ft.Alignment.CENTER, ink=True, on_click=on_click)

    def _refresh_viewer_order(path):
        # Le bandeau bas de la visionneuse a son propre badge (pas de
        # rebuild complet à chaque clic) : on ne le rafraîchit que si c'est
        # bien la photo affichée qui vient de changer.
        if (viewer_overlay in page.overlay and viewer_state["paths"]
                and viewer_state["paths"][viewer_state["index"]] == path):
            _update_viewer()

    def _edit_order_for_photo(path):
        # Un dialogue (page.overlay) plutôt qu'un Dropdown imbriqué dans la
        # grille défilante : un Dropdown niché dans un GridView voit son
        # panneau d'options tronqué (signalé par l'utilisateur — « je ne
        # vois pas toutes les tailles »). Toutes les tailles PRINTS listées
        # d'un coup, un stepper par taille -> plusieurs tailles par photo.
        entry = order.get(path, {})
        counters = {}

        def _apply(fmt, delta):
            e = order.setdefault(path, {})
            new_count = max(0, e.get(fmt, 0) + delta)
            if new_count:
                e[fmt] = new_count
            else:
                e.pop(fmt, None)
            if not e:
                order.pop(path, None)
            counters[fmt].value = str(new_count)
            _save_order(order)
            page.update()
            _render()
            _refresh_viewer_order(path)

        rows = []
        for fmt in _ORDER_TARIFF:
            count_text = ft.Text(str(entry.get(fmt, 0)), size=CONSTANTS.TEXT_SM,
                                 color=WHITE, width=26, text_align=ft.TextAlign.CENTER)
            counters[fmt] = count_text
            rows.append(ft.Row([
                ft.Text(fmt, size=CONSTANTS.TEXT_SM, color=WHITE, width=76),
                _mini_btn(ft.Icons.REMOVE, lambda e, f=fmt: _apply(f, -1)),
                count_text,
                _mini_btn(ft.Icons.ADD, lambda e, f=fmt: _apply(f, 1)),
            ], spacing=10, vertical_alignment=ft.CrossAxisAlignment.CENTER))

        def _toggle_bw(e):
            if e.control.value:
                order_bw[path] = True
            else:
                order_bw.pop(path, None)
            _save_order_bw(order_bw)
            _render()
            _refresh_viewer_order(path)

        def _close(event):
            dlg.open = False
            page.update()

        bw_switch = ft.Checkbox(
            label="Noir & blanc", value=order_bw.get(path, False),
            active_color=VIOLET, on_change=_toggle_bw)

        dlg = _dialog(
            title=ft.Text(os.path.basename(path), size=CONSTANTS.TEXT_SM, color=WHITE, no_wrap=True),
            content=ft.Column(rows + [ft.Divider(height=1), bw_switch], spacing=10,
                              tight=True, scroll=ft.ScrollMode.AUTO,
                              height=min(400, len(rows) * 48 + 70), width=250),
            actions=[_dlg_btn("Fermer", "cancel", on_click=_close)],
        )
        ui_helpers.show_dialog(page, dlg)

    def _order_badge(path):
        entry = order.get(path, {})
        n = len(entry)
        label = f"{n} taille{'s' if n > 1 else ''}" if n else "+ Commande"
        if order_bw.get(path):
            label += " · N&B"
        return ft.Container(
            content=ft.Row([
                ft.Icon(ft.Icons.RECEIPT_LONG_OUTLINED, size=CONSTANTS.ICON_SM,
                        color=ICON_ACTION),
                ft.Text(label, size=CONSTANTS.TEXT_SM, color=WHITE),
            ], spacing=6, tight=True, alignment=ft.MainAxisAlignment.CENTER),
            padding=ft.Padding(12, 8, 12, 8), border_radius=8, bgcolor=GREY,
            ink=True, on_click=lambda e, p=path: _edit_order_for_photo(p),
            alignment=ft.Alignment.CENTER)

    def _apply_thumb_size(value):
        # Pas de _render() ici : les cartes existantes (Image/Container en
        # expand=True) se redimensionnent toutes seules quand max_extent
        # change -> juste reflow, aucune reconstruction. Un _render() complet
        # à chaque tick du curseur provoquait le clignotement signalé.
        # Les icônes dossier/fichier (Icon, pas de BoxFit) et les tuiles de
        # la vue liste (taille figée) ne suivent pas ce reflow automatique ->
        # resize manuel via card_icon_refs/list_visual_refs (retour user).
        size = int(value)
        if size == state["thumb_size"]:
            return
        state["thumb_size"] = size
        files_grid.max_extent = size + 20
        files_grid.child_aspect_ratio = size / (size + 50)
        for icon in card_icon_refs:
            icon.size = _card_icon_size()
        if state["view"] == "grid":
            files_grid.update()
        list_size = _list_thumb_size()
        for box, icon_ctl in list_visual_refs:
            box.width = list_size
            box.height = list_size
            if icon_ctl is not None:
                icon_ctl.size = list_size - 16
        if state["view"] == "list":
            files_list.update()

    def _apply_font_size(value):
        # Même curseur que les vignettes (statusbar), reconfiguré en mode
        # "taille de texte" sur les onglets IA/Bloc-notes (cf. statusbar
        # plus bas) — pas de widget dupliqué, juste un réglage qui change
        # de cible selon l'onglet actif (retour user).
        size = int(value)
        if size == state["font_size"]:
            return
        state["font_size"] = size
        notes_field.text_style = ft.TextStyle(font_family="monospace", size=size)
        if notes_panel.visible and not notes_is_preview["value"]:
            notes_field.update()
        notes_preview.md_style_sheet = ft.MarkdownStyleSheet(
            p_text_style=ft.TextStyle(size=size))
        if notes_panel.visible and notes_is_preview["value"]:
            notes_preview.update()
        for ctrl, offset in ai_text_refs:
            if isinstance(ctrl, ft.Markdown):
                ctrl.md_style_sheet = ft.MarkdownStyleSheet(
                    p_text_style=ft.TextStyle(size=size + offset,
                                              color=WHITE))
            else:
                ctrl.size = size + offset
        if state["surface"] == "ia":
            page.update()  # réponse de Claude (ai_chat_view n'est plus affiché)

    # Format commun des boutons d'icône des barres d'outils (retour user).
    SQUARE_BTN = dict(
        style=ft.ButtonStyle(bgcolor=GREY, padding=0),
        width=CONSTANTS.HUB_TOOLBAR_H, height=CONSTANTS.HUB_TOOLBAR_H)

    def _bar_icon_btn(icon, color, on_click, tooltip, **kwargs):
        # Bouton icône de la barre Fichiers : pastille grise, icône
        # colorée, hauteur commune. Ce style était recopié à l'identique
        # sur 5 boutons (parent, rafraîchir, nouveau dossier, nouveau
        # fichier, dossier de commande) — d'où un create_order_btn resté
        # sans pastille au milieu de ses voisins. Un seul endroit à
        # toucher au prochain ajustement.
        return ft.IconButton(
            icon=icon, icon_color=color, icon_size=CONSTANTS.ICON_SM,
            # Carré commun à tous les boutons d'icône (retour user).
            style=ft.ButtonStyle(bgcolor=GREY, padding=0),
            width=CONSTANTS.HUB_TOOLBAR_H, height=CONSTANTS.HUB_TOOLBAR_H,
            on_click=on_click,
            tooltip=tooltip, **kwargs)

    def _seg_btn(icon, text, on_click, color=None):
        # Icône seule, libellé en infobulle : cette barre débordait dès que
        # la fenêtre passait en demi-écran (retour user). Les intitulés
        # ("Tout sélectionner", "Afficher la sélection"…) sont longs alors
        # que les icônes sont sans ambiguïté une fois la barre connue.
        #
        # `color=None` (par défaut) : l'Icon hérite de ButtonStyle.color, ce
        # qui permet à un bouton bascule de recolorer tout
        # le bouton (fond + icône) en une seule affectation selon l'état
        # actif/inactif — ne pas fixer `color` dans ce cas. Un `color`
        # explicite (ex. VIOLET) sert aux boutons non-toggle.
        return ft.TextButton(
            content=ft.Icon(icon, size=CONSTANTS.ICON_SM, color=color),
            style=ft.ButtonStyle(bgcolor=GREY, color=WHITE, padding=0),
            width=CONSTANTS.HUB_TOOLBAR_H, height=CONSTANTS.HUB_TOOLBAR_H,
            on_click=on_click,
            tooltip=text,
        )

    # Icône du segment sélectionné (posée sur le thumb BLUE) en DARK pour
    # rester lisible ; les segments non sélectionnés restent en WHITE.
    _view_seg_icons = []

    def _update_view_seg():
        index = 0 if state["view"] == "grid" else 1
        view_seg.selected_index = index
        for i, icon in enumerate(_view_seg_icons):
            icon.color = _seg_icon_color(i == index)
        view_seg.update()

    def _on_view_seg_change(event):
        state["view"] = "grid" if event.control.selected_index == 0 else "list"
        _update_view_seg()
        _render()

    def _seg_icon_color(on):
        # Mobile : même pastille discrète que le segmenté « Masquer cachés ».
        if hub_theme.MOBILE:
            return (ui_helpers.mix(BLUE, "#FFFFFF", 0.6) if on
                    else LIGHT_GREY)
        return DARK if on else WHITE

    def _seg_label(icon):
        icon_ctrl = ft.Icon(icon, size=CONSTANTS.ICON_SM, color=WHITE)
        _view_seg_icons.append(icon_ctrl)
        return ft.Row([icon_ctrl], spacing=4, tight=True)

    view_seg = ft.CupertinoSlidingSegmentedButton(
        selected_index=0,
        controls=[
            _seg_label(ft.Icons.GRID_VIEW),
            _seg_label(ft.Icons.VIEW_LIST),
        ],
        bgcolor=hub_theme.hex_("#1E222A") if hub_theme.MOBILE else DARK,
        thumb_color=(ui_helpers.mix(BLUE, ACTIVE_BASE, 0.3)
                     if hub_theme.MOBILE else BLUE),
        padding=ft.Padding(4, 6, 4, 6),
        on_change=_on_view_seg_change,
    )
    for _i, _ic in enumerate(_view_seg_icons):
        _ic.color = _seg_icon_color(_i == 0)
    # Container : le widget Cupertino a sa propre hauteur intrinsèque et
    # ignore `height=` posé directement sur lui (même souci que sort_btn/
    # search_field ci-dessus) — le Container extérieur impose CONSTANTS.HUB_TOOLBAR_H.
    view_seg_wrap = ft.Container(
        content=view_seg, height=CONSTANTS.HUB_TOOLBAR_H, alignment=ft.Alignment(0, 0))

    def _set_search(value):
        state["search"] = value or ""
        _render()

    # Debounce (~250 ms) : _render() reconstruit toute la vue et relance
    # le chargeur de miniatures — le faire à chaque caractère rendait la
    # frappe poussive sur les gros dossiers. Le rendu ne part qu'une fois
    # la frappe stabilisée ; le token invalide les rendus en attente
    # (nouvelle frappe, effacement, navigation).
    _search_debounce = {"token": 0}

    def _on_search_change(event):
        _search_debounce["token"] += 1
        token = _search_debounce["token"]
        value = event.control.value

        async def _apply():
            await asyncio.sleep(0.25)
            if _search_debounce["token"] == token:
                _set_search(value)

        _run_task(_apply)

    def _clear_search(event=None):
        _search_debounce["token"] += 1
        state["search"] = ""
        search_field.value = ""
        if state["only_selected"]:   # retour sur « Masquer cachés »
            view_filter.selected_index = 0
            state["only_selected"] = False
            _style_view_filter()
        _render()

    # Copie exacte de Dashboard.pyw:724-745 : height=45 + content_padding
    # réduit + prefix_icon fonctionnent très bien tels quels dans Dashboard -
    # le bouton d'effacement y est un IconButton SÉPARÉ à côté du champ
    # (Row), jamais un `suffix=` posé sur le TextField. C'est ce `suffix=`
    # (tenté dans une version précédente de Hub) qui plaquait le hint vers
    # le bas : à corriger, revenir à cette structure plutôt que retoucher
    # le padding/prefix.
    search_field = ft.TextField(
        hint_text="Rechercher…", on_change=_on_search_change,
        on_submit=_clear_search,
        height=45, bgcolor=DARK, border=CONSTANTS.input_border(BLUE),
        color=WHITE, text_size=CONSTANTS.TEXT_SM,
        content_padding=ft.Padding(8, 2, 8, 2),
        prefix_icon=ft.Icons.SEARCH,
        expand=True,
        on_focus=_focus_search("files_search"), on_blur=_blur_search,
    )
    search_close_btn = ft.IconButton(
        ft.Icons.CLOSE, **SQUARE_BTN, icon_size=CONSTANTS.ICON_SM,
        icon_color=LIGHT_GREY, tooltip="Effacer la recherche", on_click=_clear_search)
    search_field_wrap = ft.Row(
        [search_field, search_close_btn], spacing=4, expand=True,
        vertical_alignment=ft.CrossAxisAlignment.CENTER)

    _SORT_SHORT = {"name_asc": "Nom ↑", "name_desc": "Nom ↓", "date": "Date ↓"}

    def _set_sort(mode):
        def _apply(event):
            state["sort"] = mode
            sort_label.value = _SORT_SHORT[mode]
            _render()
        return _apply

    # Sans le préfixe « Trier : » — l'icône SORT à côté le dit déjà, et
    # cette barre manque de place en demi-écran (retour user).
    sort_label = ft.Text(_SORT_SHORT['date'], size=CONSTANTS.TEXT_SM,
                         color=WHITE)
    # Container extérieur : PopupMenuButton ajoute sa propre marge/chrome
    # Material autour de `content`, ce qui rendait le bouton plus grand que
    # les CONSTANTS.HUB_TOOLBAR_H voisins malgré le Container interne déjà à la bonne
    # taille — le Container extérieur force la taille réellement mesurée
    # dans la Row (cf. même souci que prefix_icon sur search_field).
    sort_btn = ft.Container(
        height=CONSTANTS.HUB_TOOLBAR_H,
        content=ft.PopupMenuButton(
            content=ft.Container(
                content=ft.Row([
                    ft.Icon(ft.Icons.SORT, size=CONSTANTS.ICON_SM, color=YELLOW,
                            tooltip="Trier les fichiers"),
                    sort_label,
                    ft.Icon(ft.Icons.ARROW_DROP_DOWN, size=CONSTANTS.ICON_SM, color=WHITE),
                ], spacing=4, tight=True),
                bgcolor=(hub_theme.hex_("#1E222A") if hub_theme.MOBILE
                         else GREY),
                border_radius=8, height=CONSTANTS.HUB_TOOLBAR_H,
                alignment=ft.Alignment(0, 0),
                padding=ft.Padding(12, 0, 8, 0)),
            items=[
                ft.PopupMenuItem(content=ft.Text("Nom (A→Z)"), on_click=_set_sort("name_asc")),
                ft.PopupMenuItem(content=ft.Text("Nom (Z→A)"), on_click=_set_sort("name_desc")),
                ft.PopupMenuItem(content=ft.Text("Date (récent d'abord)"),
                                 on_click=_set_sort("date")),
            ],
        ),
    )

    # ═════════════════════════════════════════════════════════════════════
    #  Visionneuse plein écran — overlay unique réutilisable, ouvert(e) sur
    #  page.overlay (hors de l'arbre de mise en page normal -> aucun des
    #  soucis d'expand/Stack imbriqué rencontrés dans la surface Fichiers).
    # ═════════════════════════════════════════════════════════════════════
    viewer_state = {"paths": [], "index": 0, "win_start": 0,
                    "split": False, "shown": False}

    def _viewer_refresh():
        """Met à jour la visionneuse seule : comparer toute la page
        coûte ~0,3 s par appel sur un gros dossier (retour user : photo
        longue à s'ouvrir). Rien tant qu'elle n'est pas affichée."""
        if viewer_state["shown"]:
            page.update(viewer_overlay)
    # Dézoomer sous "ajustée à l'écran" (InteractiveViewer.min_scale) ne
    # marche pas à la souris ici : la PageView qui permet de glisser
    # d'une photo à l'autre intercepte le défilement de la molette avant
    # qu'il n'atteigne l'InteractiveViewer imbriqué (comportement Flutter
    # connu, pas de réglage exposé côté Flet pour l'en empêcher) — retour
    # user, remonté après le fix InteractiveViewer.min_scale/
    # trackpad_scroll_causes_scale, qui ne suffisait pas. Boutons +/-
    # explicites en repli fiable : appliquent un zoom via la propriété
    # `scale` de l'image elle-même, indépendante de l'InteractiveViewer.
    viewer_zoom = {"level": 1.0}
    _VIEWER_ZOOM_MIN, _VIEWER_ZOOM_MAX, _VIEWER_ZOOM_STEP = 0.2, 3.0, 0.2
    _prev_keyboard = {"fn": None}
    # path -> bytes tournés cette session : le chemin fichier ne change pas
    # après rotation, donc Flet pourrait réafficher l'ancienne image en cache
    # si on repasse par le chemin brut au lieu des bytes à jour.
    viewer_rotated_bytes = {}

    # Page PDF actuellement affichée par fichier (retour user : un PDF
    # multi-pages ne montrait toujours que la 1re page) — dict plutôt que
    # champ unique dans viewer_state pour que revenir sur un PDF déjà
    # feuilleté retrouve sa page, sans code de reset à ajouter à chaque
    # point de navigation entre fichiers.
    viewer_pdf_page = {}
    _pdf_page_count_cache = {}
    _pdf_page_render_cache = {}
    _PDF_PAGE_CACHE_MAX = 8

    def _pdf_page_count(path):
        if not path.lower().endswith(".pdf"):
            return 1
        if path not in _pdf_page_count_cache:
            try:
                import pymupdf as fitz  # "fitz" est un alias déprécié
                with fitz.open(path) as doc:
                    _pdf_page_count_cache[path] = doc.page_count
            except Exception:
                _pdf_page_count_cache[path] = 1
        return _pdf_page_count_cache[path]

    def _render_pdf_page(path, page_num):
        """JPEG (bytes) de la page `page_num` d'un PDF, corrigé écran comme
        les miniatures thumb_cache — rendu direct, hors thumb_cache (qui ne
        connaît que la page 0, utilisée pour les miniatures de la grille)."""
        key = (path, page_num)
        if key in _pdf_page_render_cache:
            return _pdf_page_render_cache[key]
        try:
            import pymupdf as fitz  # "fitz" est un alias déprécié
            with fitz.open(path) as doc:
                pg = doc[page_num]
                longest = max(pg.rect.width, pg.rect.height) or 1
                zoom = min(4.0, max(0.5, 3200 / longest))
                pix = pg.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
                img = PILImage.frombytes(
                    "RGB", (pix.width, pix.height), pix.samples)
            buf = io.BytesIO()
            image_ops.compensate_for_display(img).save(
                buf, "JPEG", quality=90)
            data = buf.getvalue()
        except Exception:
            return None
        _pdf_page_render_cache[key] = data
        while len(_pdf_page_render_cache) > _PDF_PAGE_CACHE_MAX:
            _pdf_page_render_cache.pop(next(iter(_pdf_page_render_cache)))
        return data

    # Swipe tactile (retour user, comme Dashboard.pyw:5678) : PageView natif
    # Flet si disponible (buggy sur Linux d'après Dashboard) — une page par
    # image, chargées à la volée (_load_pages_around) pour ne pas décoder
    # tout un dossier d'un coup. Sinon, fallback = ancien système à image
    # unique + boutons/clavier, inchangé.
    _HAS_PAGE_VIEW = hasattr(ft, "PageView") and platform.system() != "Linux"
    page_image_controls = {}  # index -> ft.Image, seulement en mode PageView
    pages_loaded = set()

    _BLANK_GIF = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGBgAAAABQABpfZFQAAAAABJRU5ErkJggg=="
    viewer_img = ft.Image(src=_BLANK_GIF, fit=ft.BoxFit.CONTAIN, expand=True,
                          gapless_playback=True)
    viewer_filename = ft.Text("", size=CONSTANTS.TEXT_SM, color=WHITE,
                              weight=ft.FontWeight.W_500)
    viewer_meta = ft.Text("", size=CONSTANTS.TEXT_SM, color=WHITE)
    viewer_counter = ft.Text("", size=CONSTANTS.TEXT_SM, color=WHITE)
    viewer_pdf_page_text = ft.Text("", size=CONSTANTS.TEXT_SM, color=WHITE)
    viewer_pdf_page_row = ft.Row([
        ft.IconButton(icon=ft.Icons.KEYBOARD_ARROW_LEFT, icon_color=WHITE,
                     icon_size=CONSTANTS.ICON_SM, tooltip="Page précédente (↑)",
                     on_click=lambda e: _pdf_page_nav(-1)),
        viewer_pdf_page_text,
        ft.IconButton(icon=ft.Icons.KEYBOARD_ARROW_RIGHT, icon_color=WHITE,
                     icon_size=CONSTANTS.ICON_SM, tooltip="Page suivante (↓)",
                     on_click=lambda e: _pdf_page_nav(1)),
    ], spacing=0, tight=True, alignment=ft.MainAxisAlignment.CENTER)
    viewer_pdf_page_row.visible = False
    viewer_checkbox = ft.Checkbox(
        value=False, active_color=BLUE,
        on_change=lambda e: (viewer_state.get("sel") or (
            None, _set_selected))[1](
            viewer_state["paths"][viewer_state["index"]], e.control.value))

    viewer_order_slot = ft.Container(visible=False)

    def _viewer_meta_text(path):
        # Dimensions de l'octet actuellement affiché (pivoté ou non — pas
        # celles du fichier original si une rotation en mémoire est active),
        # taille du fichier sur disque en Mo. PIL n'ouvre que l'en-tête pour
        # `.size`, pas de décodage complet : coût négligeable à chaque nav.
        dims = None
        try:
            if path in viewer_rotated_bytes:
                with PILImage.open(io.BytesIO(viewer_rotated_bytes[path])) as im:
                    dims = im.size
            else:
                with PILImage.open(path) as im:
                    dims = im.size
        except Exception:
            dims = None
        try:
            size_mo = os.path.getsize(path) / (1024 * 1024)
        except OSError:
            size_mo = None
        parts = []
        if dims:
            parts.append(f"{dims[0]}×{dims[1]} px")
        if size_mo is not None:
            parts.append(f"{size_mo:.1f} Mo")
        return "  •  ".join(parts)

    def _resolve_viewer_src_veiled(path):
        """Image affichée (pas les voisines préchargées) : voile si le
        rendu (RAW, PDF, vectoriel…) dépasse 300 ms."""
        with ui_helpers.slow_veil(page, viewer_load_veil):
            return _resolve_viewer_src(path)

    def _resolve_viewer_src(path):
        # Flutter ne sait pas afficher un .svg/.pdf par chemin (Image.file
        # ne rend que les formats raster) — on passe par thumb_cache pour
        # obtenir un PNG/JPEG rendu, en cache dès le deuxième affichage.
        if path in viewer_rotated_bytes:
            return viewer_rotated_bytes[path]
        ext = os.path.splitext(path)[1].lower()
        if ext == ".pdf":
            page_num = viewer_pdf_page.get(path, 0)
            if page_num:
                rendered_page = _render_pdf_page(path, page_num)
                if rendered_page:
                    return rendered_page
            # Page 0 : passe par thumb_cache (déjà en cache dès la
            # miniature de la grille, pas besoin de re-rendre via fitz).
            rendered = thumb_cache.get_or_generate(path, size_px=1600)
            if rendered:
                return image_ops.compensate_jpeg_bytes(rendered)
            return path
        if ext in CONSTANTS.RAW_EXTS:
            # Plus grand que les vectoriels : sert à trier/juger la netteté.
            rendered = thumb_cache.get_or_generate(path, size_px=2560,
                                                   quality=90)
            if rendered:
                return image_ops.compensate_jpeg_bytes(rendered)
            return path
        if ext in CONSTANTS.HUB_VECTOR_EXTS | CONSTANTS.VIDEO_EXTS:
            rendered = thumb_cache.get_or_generate(path, size_px=1600)
            if rendered:
                return image_ops.compensate_jpeg_bytes(rendered)
            return path
        # Fichier absent (renommé/réécrit entre-temps) : Flet retombait sur
        # assets/<nom> -> PathNotFoundException côté client (retour user).
        if not _exists(os.path.isfile, path):
            return _BLANK_GIF
        return path

    async def _load_viewer_meta(path):
        # Hors boucle principale : sur un partage réseau bloqué, lire
        # l'en-tête ici figeait tout Hub (retour user).
        viewer_meta.value = ""
        text = await asyncio.to_thread(_viewer_meta_text, path)
        paths, idx = viewer_state["paths"], viewer_state["index"]
        if 0 <= idx < len(paths) and paths[idx] == path:
            viewer_meta.value = text
            _viewer_refresh()

    def _update_overlay_bar():
        idx, paths = viewer_state["index"], viewer_state["paths"]
        path = paths[idx]
        if _HAS_PAGE_VIEW:
            _run_task(_load_full_res, idx)
        viewer_filename.value = os.path.basename(path)
        _run_task(_load_viewer_meta, path)
        viewer_counter.value = f"{idx + 1} / {len(paths)}"
        sel = viewer_state.get("sel")
        viewer_checkbox.value = (sel[0](path) if sel else path in selected)
        viewer_order_slot.visible = order_mode["value"]
        viewer_order_slot.content = (
            _order_badge(path) if order_mode["value"] else None)
        _update_pdf_page_ui(path)
        _viewer_refresh()

    def _update_pdf_page_ui(path):
        count = _pdf_page_count(path)
        viewer_pdf_page_row.visible = count > 1
        if count > 1:
            viewer_pdf_page_text.value = (
                f"Page {viewer_pdf_page.get(path, 0) + 1} / {count}")

    def _pdf_page_nav(delta):
        if not viewer_state["paths"]:
            return
        idx = viewer_state["index"]
        path = viewer_state["paths"][idx]
        new_page = viewer_pdf_page.get(path, 0) + delta
        if not (0 <= new_page < _pdf_page_count(path)):
            return
        viewer_pdf_page[path] = new_page
        if _HAS_PAGE_VIEW:
            pages_loaded.discard(idx)
            _load_image_for_index(idx)
        else:
            viewer_img.src = _resolve_viewer_src_veiled(path)
        _update_pdf_page_ui(path)
        _viewer_refresh()

    # Bytes corrigés pour l'affichage (conversion ICC -> sRGB + compensation
    # écran, cf. image_ops) : petit LRU en mémoire — un JPEG plein format
    # corrigé pèse plusieurs Mo, inutile d'en garder plus que la fenêtre de
    # navigation immédiate.
    _viewer_color_cache = {}
    _VIEWER_COLOR_CACHE_MAX = 8

    def _viewer_corrected_bytes(path, full=False):
        """JPEG corrigé pour l'affichage, ou None si rien à corriger
        (image sRGB sans profil sur écran sRGB). `full` : tous les
        pixels, None si l'aperçu les a déjà."""
        try:
            with PILImage.open(path) as img:
                icc_profile = img.info.get("icc_profile")
                # Aperçu à 3000 px max, rapide ; _load_full_res envoie
                # ensuite tous les pixels pour zoomer (retour user).
                if full and max(img.size) <= 3000:
                    return None
                if not full:
                    img.draft(img.mode, (3000, 3000))
                img = PILImageOps.exif_transpose(img)
                if not full:
                    img.thumbnail((3000, 3000))
                needs_icc = bool(icc_profile) or img.mode == "CMYK"
                if (not needs_icc
                        and image_ops.get_display_transform() is None):
                    return None
                converted = (image_ops.convert_to_srgb(img, icc_profile)
                             if needs_icc else img)
                changed = converted is not img
                compensated = image_ops.compensate_for_display(converted)
                changed = changed or compensated is not converted
                if not changed:
                    return None
                buffer = io.BytesIO()
                compensated.convert("RGB").save(buffer, "JPEG", quality=90)
                return buffer.getvalue()
        except Exception:
            return None

    # Seule la photo affichée est en pleine résolution : la précédente
    # reprend son aperçu, pour ne pas remplir la mémoire.
    viewer_full = {"ctrl": None, "preview": None, "data": None}

    def _viewer_full_bytes(path):
        ext = os.path.splitext(path)[1].lower()
        if ext in CONSTANTS.RAW_EXTS:
            try:
                img = thumb_cache._render_raw(path)
                if max(img.size) <= 2560:
                    return None
                buf = io.BytesIO()
                image_ops.compensate_for_display(img).convert("RGB").save(
                    buf, "JPEG", quality=92)
                return buf.getvalue()
            except Exception:
                return None
        if ext in CONSTANTS.HUB_VECTOR_EXTS | CONSTANTS.VIDEO_EXTS:
            return None
        return _viewer_corrected_bytes(path, full=True)

    async def _load_full_res(idx):
        # Délai : rien à calculer pour les photos qu'on ne fait que passer.
        await asyncio.sleep(0.6)
        paths, ctrl = viewer_state["paths"], page_image_controls.get(idx)

        def _current():
            return (viewer_state["shown"] and viewer_state["index"] == idx
                    and viewer_state["paths"] is paths and ctrl is not None
                    and page_image_controls.get(idx) is ctrl
                    and paths[idx] not in viewer_rotated_bytes
                    and viewer_full["ctrl"] is not ctrl)
        if not _current():
            return
        data = await asyncio.to_thread(_viewer_full_bytes, paths[idx])
        if data is None or not _current():
            return
        old = viewer_full["ctrl"]
        # Pas si elle a changé depuis (rotation).
        if old is not None and old.src is viewer_full["data"]:
            old.src = viewer_full["preview"]
        viewer_full.update(ctrl=ctrl, preview=ctrl.src, data=data)
        ctrl.src = data
        _viewer_refresh()

    def _start_viewer_color_fix(idx, path, ctrl):
        # L'image s'affiche d'abord par chemin (instantané, Flutter décode)
        # puis les bytes corrigés remplacent la texture dès qu'ils sont
        # prêts — pas de latence perceptible à la navigation, mais les
        # couleurs deviennent identiques à Aperçu/Photos (retour user :
        # aperçus plus saturés sur écran large gamut, P3/CMJN délavés).
        if path in viewer_rotated_bytes:
            return
        if os.path.splitext(path)[1].lower() in (
                CONSTANTS.HUB_VECTOR_EXTS | CONSTANTS.RAW_EXTS
                | CONSTANTS.VIDEO_EXTS):
            return

        def _work():
            data = _viewer_color_cache.get(path)
            if data is None:
                data = _viewer_corrected_bytes(path)
                if data is None:
                    return
                _viewer_color_cache[path] = data
                while len(_viewer_color_cache) > _VIEWER_COLOR_CACHE_MAX:
                    _viewer_color_cache.pop(next(iter(_viewer_color_cache)))
            paths_now = viewer_state["paths"]
            if (page_image_controls.get(idx) is ctrl
                    and 0 <= idx < len(paths_now)
                    and paths_now[idx] == path
                    and path not in viewer_rotated_bytes):
                # Modifié dans la boucle principale, pas dans ce thread
                # (cf. _safe_update : désynchronisation du client).
                async def _apply():
                    if viewer_full["ctrl"] is ctrl:
                        viewer_full["preview"] = data
                        return
                    ctrl.src = data
                    if not viewer_state["shown"]:
                        return   # fermée entre-temps : plus dans la page
                    try:
                        page.update(ctrl)
                    except Exception:
                        pass
                _run_task(_apply)

        threading.Thread(target=_work, daemon=True).start()

    def _viewer_reload(idx):
        """« Could not decompress image » (lecture SD partielle, JPEG
        exotique) : relecture via PIL, envoyée en JPEG propre."""
        ctrl = page_image_controls.get(idx)
        paths = viewer_state["paths"]
        if ctrl is None or not 0 <= idx < len(paths):
            return
        try:
            with PILImage.open(paths[idx]) as im:
                im = PILImageOps.exif_transpose(im).convert("RGB")
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=92)
            ctrl.src = buf.getvalue()
        except Exception as exc:
            _log_to_terminal(f"[Visionneuse] Illisible : {exc}", RED)
            return
        _viewer_refresh()

    def _load_image_for_index(idx):
        # Ne recharge jamais une page déjà chargée : la rotation en mémoire
        # (viewer_rotated_bytes) invalide explicitement l'index via
        # pages_loaded.discard() avant de rappeler cette fonction.
        paths = viewer_state["paths"]
        ctrl = page_image_controls.get(idx)
        if not (0 <= idx < len(paths)) or ctrl is None or idx in pages_loaded:
            return
        ctrl.src = (_resolve_viewer_src_veiled(paths[idx])
                    if idx == viewer_state["index"]
                    else _resolve_viewer_src(paths[idx]))
        pages_loaded.add(idx)
        if viewer_full["ctrl"] is ctrl:   # rechargée (retouche…)
            viewer_full.update(ctrl=None, preview=None, data=None)
        _start_viewer_color_fix(idx, paths[idx], ctrl)
        try:
            _viewer_refresh()
        except Exception:
            pass

    def _load_pages_around(center):
        for offset in (0, 1, -1, 2, -2):
            _load_image_for_index(center + offset)

    def _current_viewer_img_ctrl():
        idx = viewer_state["index"]
        return (page_image_controls.get(idx) if _HAS_PAGE_VIEW
               else viewer_img)

    def _apply_viewer_zoom():
        ctrl = _current_viewer_img_ctrl()
        if ctrl is not None:
            ctrl.scale = viewer_zoom["level"]
            # page.update(), pas ctrl.update() : RuntimeError si `ctrl`
            # n'est pas monté à cet instant précis (page hors fenêtre
            # glissante côté PageView) — même piège déjà vu sur le pavé
            # numérique (ui_helpers._validate).
            _viewer_refresh()

    def _viewer_zoom_by(delta):
        def _click(event=None):
            viewer_zoom["level"] = round(max(
                _VIEWER_ZOOM_MIN, min(_VIEWER_ZOOM_MAX,
                                      viewer_zoom["level"] + delta)), 2)
            _apply_viewer_zoom()
        return _click

    def _viewer_zoom_reset():
        # Un cran dézoomé par défaut : les bords ne passent plus sous les
        # barres du visionneur (retour user).
        viewer_zoom["level"] = round(1.0 - _VIEWER_ZOOM_STEP, 2)
        _apply_viewer_zoom()

    async def _load_neighbours(idx):
        # Après la photo demandée : sur une carte SD, les 5 lues en même
        # temps se ralentissaient entre elles.
        await asyncio.sleep(0.4)
        if viewer_state["shown"] and viewer_state["index"] == idx:
            _load_pages_around(idx)

    def _update_viewer():
        idx = viewer_state["index"]
        if _HAS_PAGE_VIEW:
            pages_loaded.discard(idx)
            _load_image_for_index(idx)
            _run_task(_load_neighbours, idx)
        else:
            viewer_img.src = _resolve_viewer_src_veiled(
                viewer_state["paths"][idx])
        # Après le chargement : un contrôle réutilisé (fenêtre glissante)
        # peut garder un zoom d'une visite précédente, à remettre à 1.0
        # en changeant de photo.
        _viewer_zoom_reset()
        _update_overlay_bar()

    async def _viewer_animate_page(delta):
        if delta < 0:
            await images_page_view.previous_page(
                animation_curve=ft.AnimationCurve.EASE_IN_OUT_CUBIC_EMPHASIZED,
                animation_duration=ft.Duration(milliseconds=300))
        else:
            await images_page_view.next_page(
                animation_curve=ft.AnimationCurve.EASE_IN_OUT_CUBIC_EMPHASIZED,
                animation_duration=ft.Duration(milliseconds=300))

    async def _shift_window_deferred():
        # Décalé d'un tick (pas d'appel synchrone direct) : muter
        # `images_page_view.controls`/`selected_index` DANS le callback
        # on_change du PageView lui-même — donc pendant que son propre
        # PageController est encore en train de conclure le changement
        # de page côté client — peut lui faire lire un itemCount
        # transitoire à 0 (RangeError "Valid value range is empty: 0",
        # retour user : plantage de la visionneuse en plein écran).
        await asyncio.sleep(0)
        _maybe_shift_viewer_window()

    def _on_viewer_page_change(e):
        _close_drawers()
        viewer_state["index"] = (viewer_state["win_start"]
                                 + e.control.selected_index)
        _load_pages_around(viewer_state["index"])
        _viewer_zoom_reset()
        _update_overlay_bar()
        _run_task(_shift_window_deferred)

    def _viewer_nav(delta):
        new_idx = viewer_state["index"] + delta
        if not (0 <= new_idx < len(viewer_state["paths"])):
            return
        _close_drawers()
        if _HAS_PAGE_VIEW:
            _run_task(_viewer_animate_page, delta)
        else:
            viewer_state["index"] = new_idx
            _update_viewer()

    def _close_viewer(event=None):
        viewer_state["shown"] = False
        page.on_keyboard_event = _prev_keyboard["fn"]
        viewer_state["split"] = False
        _close_drawers()
        if viewer_overlay in page.overlay:
            page.overlay.remove(viewer_overlay)
        page.update()
        _run_task(_focus_active_surface)

    def _viewer_on_key(event):
        ft.context.disable_auto_update()   # cf. _viewer_refresh
        if event.key == "Escape":
            _close_viewer()
        elif event.key == "Arrow Left":
            _viewer_nav(-1)
        elif event.key == "Arrow Right":
            _viewer_nav(1)
        elif event.key == "Arrow Up":
            _pdf_page_nav(-1)
        elif event.key == "Arrow Down":
            _pdf_page_nav(1)

    def _rotate_current(direction):
        # Écrase l'original (retour user : la miniature de la grille doit
        # refléter la rotation, contrairement aux tiroirs Retoucher/
        # Recadrer qui restent non-destructifs). Fait en SYNCHRONE (pas de
        # thread) : deux clics rapprochés (rotation à 180°) doivent
        # s'accumuler l'un sur l'autre — un thread en arrière-plan permettait
        # au 2e clic de relire le fichier avant que le 1er ait fini
        # d'écrire, donc de repartir de l'orientation d'origine à chaque
        # fois au lieu d'accumuler, et risquait une écriture concurrente sur
        # le même fichier.
        path = viewer_state["paths"][viewer_state["index"]]
        ext = os.path.splitext(path)[1].lower()
        if ext not in CONSTANTS.ROTATABLE_EXTS:
            return
        try:
            with PILImage.open(path) as im:
                icc_profile = im.info.get("icc_profile")
                rotated = im.rotate(90 if direction == "left" else -90, expand=True)
                if ext in (".jpg", ".jpeg"):
                    rotated = rotated.convert("RGB")
        except Exception:
            return
        fmt = "JPEG" if ext in (".jpg", ".jpeg") else "PNG"
        save_kwargs = {"quality": 100, "subsampling": 0} if fmt == "JPEG" else {}
        if icc_profile:
            # Sans ça, la rotation réenregistrait le fichier SANS son
            # profil (une photo Display P3 devenait délavée partout après
            # rotation) — le profil suit l'image, inchangé.
            save_kwargs["icc_profile"] = icc_profile
        # Bytes d'AFFICHAGE corrigés (ICC -> sRGB + compensation écran,
        # comme _viewer_corrected_bytes) — le fichier écrit sur disque,
        # lui, garde ses pixels et son profil d'origine.
        display_img = image_ops.compensate_for_display(
            image_ops.convert_to_srgb(rotated, icc_profile))
        buf = io.BytesIO()
        display_img.convert("RGB").save(buf, "JPEG", quality=90)
        viewer_rotated_bytes[path] = buf.getvalue()
        idx = viewer_state["index"]   # aperçu immédiat
        if _HAS_PAGE_VIEW:
            ctrl = page_image_controls.get(idx)
            if ctrl is not None:
                ctrl.src = viewer_rotated_bytes[path]
                pages_loaded.add(idx)
        else:
            viewer_img.src = viewer_rotated_bytes[path]
        page.update()

        try:
            rotated.save(path, fmt, **save_kwargs)
        except Exception as exc:
            _log_to_terminal(f"[ERREUR] Rotation : {exc}", RED)
            return
        _log_to_terminal(f"Rotation enregistrée : {path}", GREEN)
        # La miniature en cache (mémoire + SQLite) doit être régénérée
        # puisque le fichier a changé sous le même nom (cf. thumb_cache.
        # get_or_generate, qui compare la taille en octets) — sans purger
        # thumb_mem ici, la grille garderait l'ancienne vignette en mémoire
        # jusqu'au redémarrage de Hub.
        thumb_mem.pop(path, None)
        if state["folder"]:
            _run_task(_ai_navigate_async, state["folder"])

    def _viewer_btn(icon, tip, cb):
        return ft.IconButton(icon=icon, icon_color=WHITE, icon_size=CONSTANTS.ICON_LG,
                             tooltip=tip, on_click=cb)

    def _viewer_print_current():
        # Ferme d'abord la visionneuse (retour user) : sinon _print_paths
        # bascule en mode ruban PAR-DESSUS le plein écran, sans moyen d'en
        # sortir au tactile — seul Échap le permettait.
        path = viewer_state["paths"][viewer_state["index"]]
        _close_viewer()
        _print_paths([path])

    # Pastilles flottantes semi-transparentes (façon Dashboard.pyw:5928-6052 —
    # overlay_bar_color/top_bar/close_btn_top/navigation_bar), jamais une
    # barre pleine largeur : celle-ci masquait une partie de l'image (retour
    # user) parce qu'elle courait de `left=8` à `right=8` sur toute la
    # largeur du viewport.
    _VIEWER_BAR_BG = ft.Colors.with_opacity(0.72, GREY)

    viewer_title_pill = ft.Container(
        content=ft.Column([
            ft.Row([viewer_filename, viewer_meta], spacing=10, tight=True,
                  alignment=ft.MainAxisAlignment.CENTER),
            viewer_counter,
            viewer_pdf_page_row,
        ], spacing=0, tight=True,
           horizontal_alignment=ft.CrossAxisAlignment.CENTER),
        bgcolor=_VIEWER_BAR_BG, padding=ft.Padding(18, 6, 18, 6),
        border_radius=12,
    )
    split_btn = _viewer_btn(ft.Icons.VERTICAL_SPLIT, "Moitié d'écran",
                            lambda e: _toggle_viewer_split())
    viewer_close_pill = ft.Container(
        content=ft.Row([
            split_btn,
            _viewer_btn(ft.Icons.CLOSE, "Fermer (Échap)", _close_viewer),
        ], spacing=0, tight=True),
        bgcolor=_VIEWER_BAR_BG, border_radius=20,
    )
    viewer_bottom_bar = ft.Container(
        content=ft.Row([
            viewer_checkbox,
            ft.VerticalDivider(width=1, color=LIGHT_GREY),
            _viewer_btn(ft.Icons.ARROW_BACK_IOS_ROUNDED, "Précédente (←)",
                       lambda e: _viewer_nav(-1)),
            _viewer_btn(ft.Icons.ROTATE_LEFT, "Pivoter à gauche",
                       lambda e: _rotate_current("left")),
            _viewer_btn(ft.Icons.ROTATE_RIGHT, "Pivoter à droite",
                       lambda e: _rotate_current("right")),
            _viewer_btn(ft.Icons.ARROW_FORWARD_IOS_ROUNDED, "Suivante (→)",
                       lambda e: _viewer_nav(1)),
            ft.VerticalDivider(width=1, color=LIGHT_GREY),
            # En repli fiable à la molette (cf. viewer_zoom plus haut) :
            # sous "ajustée à l'écran", pour voir l'image entière ou
            # estimer une taille d'impression (retour user).
            _viewer_btn(ft.Icons.ZOOM_OUT, "Dézoomer",
                       _viewer_zoom_by(-_VIEWER_ZOOM_STEP)),
            _viewer_btn(ft.Icons.ZOOM_IN, "Zoomer",
                       _viewer_zoom_by(_VIEWER_ZOOM_STEP)),
            _viewer_btn(ft.Icons.ZOOM_OUT_MAP, "Ajuster à l'écran",
                       lambda e: _viewer_zoom_reset()),
            ft.VerticalDivider(width=1, color=LIGHT_GREY),
            # Imprime le fichier actuellement affiché (image ou PDF) —
            # réutilise _print_paths, partagé avec le bouton Imprimer de
            # la barre d'actions et le menu clic-droit.
            _viewer_btn(ft.Icons.PRINT_OUTLINED, "Imprimer",
                       lambda e: _viewer_print_current()),
            viewer_order_slot,
        ], spacing=6, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
        bgcolor=_VIEWER_BAR_BG, padding=ft.Padding(8, 6, 8, 6), border_radius=16,
    )
    def _build_viewer_page(img_ctrl, win_w, win_h):
        # Pan/zoom natif Flet (même widget que le viewer plein écran de
        # Dashboard.pyw:5567-5578) : `width`/`height` explicites (pas
        # `expand`) -> l'InteractiveViewer a un viewport concret, sinon
        # `constrained=True` le dimensionne sur le rectangle CONTAIN de
        # l'image (déjà lettrboxée) au lieu du plein écran, et zoomer
        # agrandit l'image DANS ce rectangle fixe au lieu du canevas
        # lui-même (retour user, captures à l'appui).
        # min_scale=1.0 empêchait de dézoomer sous la taille "ajustée à
        # l'écran" — impossible de voir l'image entière (parties sous
        # les barres d'interface) ni de la rapetisser pour estimer un
        # format d'impression (retour user). 0.2 laisse réduire l'image
        # jusqu'à 1/5 de sa taille ajustée.
        return ft.InteractiveViewer(
            content=img_ctrl, min_scale=0.2, max_scale=6.0,
            pan_enabled=True, scale_enabled=True, constrained=True,
            # Sans ça, le défilement d'un TRACKPAD (2 doigts) est traité
            # comme un déplacement (pan), pas un zoom, par Flutter — la
            # molette d'une souris physique zoome déjà par défaut, mais
            # au trackpad, impossible de dézoomer (retour user).
            trackpad_scroll_causes_scale=True,
            width=win_w, height=win_h, clip_behavior=ft.ClipBehavior.HARD_EDGE)

    # Fenêtre glissante de pages : construire un contrôle par photo du
    # dossier faisait payer l'ouverture de la visionneuse (et chaque
    # page.update()) proportionnellement à la taille du dossier — sur des
    # centaines de photos, plusieurs secondes avant la première image
    # (retour user). Seules ~2×_VIEWER_WIN_HALF pages existent à la fois ;
    # la fenêtre se décale par reconstruction quand on approche du bord,
    # bien avant les pages réellement chargées (±2 par _load_pages_around).
    _VIEWER_WIN_HALF = 25
    _VIEWER_WIN_MARGIN = 8

    def _viewer_window_bounds(center, total):
        start = max(0, center - _VIEWER_WIN_HALF)
        end = min(total, center + _VIEWER_WIN_HALF + 1)
        return start, end

    def _build_page_containers(paths, start, end):
        # Une page par image de la fenêtre (retour user : swipe tactile
        # façon Dashboard) — seul le contenu autour de l'index courant est
        # réellement chargé (_load_pages_around), les autres pages restent
        # sur le gif blanc tant qu'on ne navigue pas jusqu'à elles.
        # page_image_controls est indexé par index GLOBAL dans `paths`.
        page_image_controls.clear()
        pages_loaded.clear()
        win_w = _viewer_width()
        win_h = page.window.height or 860
        containers = []
        for global_idx in range(start, end):
            img_ctrl = ft.Image(
                src=_BLANK_GIF, fit=ft.BoxFit.CONTAIN, expand=True,
                gapless_playback=True,
                error_content=_dlg_btn(
                    "Recharger", color=RED,
                    on_click=lambda e, i=global_idx: _viewer_reload(i)))
            page_image_controls[global_idx] = img_ctrl
            containers.append(ft.Container(
                content=_build_viewer_page(img_ctrl, win_w, win_h),
                expand=True, alignment=ft.Alignment.CENTER, bgcolor=DARK))
        return containers

    def _maybe_shift_viewer_window():
        paths = viewer_state["paths"]
        total = len(paths)
        if total <= 2 * _VIEWER_WIN_HALF + 1:
            return
        idx = viewer_state["index"]
        start = viewer_state["win_start"]
        end = start + len(images_page_view.controls)
        near_left = idx - start < _VIEWER_WIN_MARGIN and start > 0
        near_right = end - idx <= _VIEWER_WIN_MARGIN and end < total
        if not (near_left or near_right):
            return
        new_start, new_end = _viewer_window_bounds(idx, total)
        # Comparer aussi la fin : ouvert sur la 1re photo, la fenêtre
        # commence à 0 et ne fait que s'allonger — ne tester que le début
        # bloquait la navigation à la 26e photo (retour user).
        if (new_start, new_end) == (start, end):
            return
        viewer_state["win_start"] = new_start
        images_page_view.controls = _build_page_containers(
            paths, new_start, new_end)
        images_page_view.selected_index = idx - new_start
        # Pages autour de l'index rechargées AVANT le page.update() : la
        # photo courante ne repasse jamais par le gif blanc.
        _load_pages_around(idx)
        _viewer_refresh()

    if _HAS_PAGE_VIEW:
        images_page_view = ft.PageView(
            controls=[], expand=True, horizontal=True,
            on_change=_on_viewer_page_change)
    else:
        # Fallback : une seule image visible à la fois (navigation par
        # boutons/clavier) — le système déjà en place avant le swipe.
        images_page_view = _build_viewer_page(
            viewer_img, page.window.width or 1280, page.window.height or 860)

    # Conteneurs positionnés nommés (pas `expand=True`) pour pouvoir réduire
    # dynamiquement `right` quand un tiroir est ouvert — évite qu'il ne
    # masque une partie de l'image (retour utilisateur).
    viewer_image_wrap = ft.Container(content=images_page_view, bgcolor=DARK,
                                     alignment=ft.Alignment.CENTER,
                                     left=0, top=0, bottom=0, right=0)
    viewer_top_bar_wrap = ft.Container(content=viewer_title_pill, top=8,
                                       left=0, right=0,
                                       alignment=ft.Alignment.CENTER)
    viewer_close_wrap = ft.Container(content=viewer_close_pill, top=8, right=8)
    viewer_bottom_bar_wrap = ft.Container(content=viewer_bottom_bar,
                                          bottom=16, left=0, right=0,
                                          alignment=ft.Alignment.CENTER)
    viewer_load_veil = ui_helpers.busy_veil("Chargement de l'image…", BLUE)
    viewer_overlay = ft.Stack([
        viewer_image_wrap, viewer_load_veil, viewer_top_bar_wrap,
        viewer_close_wrap, viewer_bottom_bar_wrap,
    ], expand=True)

    def _split_left():
        # Mode moitié d'écran : la visionneuse n'occupe que la moitié
        # droite, la gauche (vide dans le Stack) laisse passer clics et
        # saisie vers l'interface (ex. créer une tâche depuis une image).
        if not viewer_state["split"]:
            return 0
        return (page.window.width or 1280) // 2

    def _viewer_width():
        return ((page.window.width or 1280) - _split_left()
                - (viewer_image_wrap.right or 0))

    def _set_drawer_space(width):
        left = _split_left()
        for wrap in (viewer_image_wrap, viewer_top_bar_wrap,
                     viewer_bottom_bar_wrap, viewer_load_veil):
            wrap.left = left
            wrap.right = width
        viewer_close_wrap.right = 8 + width
        images_page_view.width = _viewer_width()
        images_page_view.height = page.window.height or 860

    def _toggle_viewer_split(event=None):
        viewer_state["split"] = not viewer_state["split"]
        split_btn.icon = (ft.Icons.FULLSCREEN if viewer_state["split"]
                          else ft.Icons.VERTICAL_SPLIT)
        _set_drawer_space(viewer_image_wrap.right or 0)
        # Clavier rendu à l'interface en moitié d'écran : les flèches
        # tapées dans un champ ne doivent pas changer d'image.
        page.on_keyboard_event = (_prev_keyboard["fn"]
                                  if viewer_state["split"]
                                  else _viewer_on_key)
        if _HAS_PAGE_VIEW:
            idx = viewer_state["index"]
            start = viewer_state["win_start"]
            end = start + len(images_page_view.controls)
            images_page_view.controls = _build_page_containers(
                viewer_state["paths"], start, end)
            images_page_view.selected_index = idx - start
            _load_pages_around(idx)
        page.update()

    def _viewer_split_front(dlg):
        # Dialogue ouvert pendant la moitié d'écran : calé à gauche et
        # visionneuse remise au-dessus, l'image reste visible à côté.
        if not (viewer_state["split"] and viewer_overlay in page.overlay):
            return
        # Centré dans la moitié gauche (marge droite = largeur de la
        # visionneuse) et sans voile sombre, qui assombrissait l'image.
        dlg.alignment = ft.Alignment.CENTER
        dlg.inset_padding = ft.Padding(20, 40, 20 + _viewer_width(), 40)
        dlg.barrier_color = ft.Colors.TRANSPARENT
        page.overlay.remove(viewer_overlay)
        page.overlay.append(viewer_overlay)
        page.update()


    # ═════════════════════════════════════════════════════════════════════
    #  Édition — Recadrage manuel.pyw (retouche + recadrage, tous les outils)
    #  et retouche_ia.py (inpainting / extension / upscale) lancés comme
    #  outils externes dédiés plutôt que des tiroirs dupliquant leur UI dans
    #  Hub : les tiroirs ne couvraient jamais correctement tout l'écran
    #  (retour user + captures), et ces deux apps ont déjà tous les outils.
    #  `_launch_tool` est défini plus loin dans main() : référence différée
    #  via closure, même principe que `create_order_btn` plus haut.
    # ═════════════════════════════════════════════════════════════════════
    def _launch_editor_for_current(script_name):
        def _run(event=None):
            if not viewer_state["paths"]:
                return
            path = viewer_state["paths"][viewer_state["index"]]
            env = {"FOLDER_PATH": os.path.dirname(path),
                   "SELECTED_FILES": os.path.basename(path)}
            _launch_tool(script_name, extra_env=env)
        return _run

    def _close_drawers():
        # Sans tiroir in-app, plus rien à masquer : ne reste que le reset de
        # la taille du viewport (utile après navigation/resize).
        _set_drawer_space(0)

    viewer_bottom_bar.content.controls.insert(
        -1, _viewer_btn(ft.Icons.CROP_FREE,
                       "Retoucher / recadrer (Recadrage manuel.pyw)",
                       _launch_editor_for_current("Recadrage manuel.pyw")))
    viewer_bottom_bar.content.controls.insert(
        -1, _viewer_btn(ft.Icons.TUNE, "Retouche photo",
                       _launch_editor_for_current("Retouche photo.pyw")))

    def _open_viewer(start_path, paths=None, sel=None):
        # sel : (est_coché(p), cocher(p, on)) — sélection propre à
        # l'appelant (galerie IA) au lieu de celle des Fichiers.
        viewer_state["sel"] = sel
        # Vidéo : lecteur système (lecture intégrée = flet-video + libmpv,
        # pas justifié). Dans la visionneuse, elle apparaît en image fixe.
        if (os.path.splitext(start_path)[1].lower()
                in CONSTANTS.VIDEO_EXTS):
            _open_file_default(start_path)
            return
        if paths:  # liste fournie (galerie IA)
            pass
        elif selected and start_path in selected:
            paths = [p for p in content["imgs"] if p in selected]
        elif start_path in content["imgs"]:
            paths = content["imgs"]
        else:
            paths = [start_path]
        viewer_state["paths"] = paths
        viewer_state["index"] = paths.index(start_path)
        if _HAS_PAGE_VIEW:
            start, end = _viewer_window_bounds(viewer_state["index"],
                                               len(paths))
            viewer_state["win_start"] = start
            # PageView neuf à chaque ouverture : l'ancien gardait côté
            # client la page de la visionneuse précédente, donc rouvrir
            # sur moins de photos -> RangeError "Only valid value is 0: 1"
            # (retour user, Mac du magasin).
            nonlocal images_page_view
            images_page_view = ft.PageView(
                controls=_build_page_containers(paths, start, end),
                selected_index=viewer_state["index"] - start,
                expand=True, horizontal=True,
                on_change=_on_viewer_page_change)
            viewer_image_wrap.content = images_page_view
        _close_drawers()
        viewer_state["shown"] = False
        _update_viewer()
        # Toujours au-dessus (ex. ouverte depuis la fiche d'une tâche).
        if viewer_overlay in page.overlay:
            page.overlay.remove(viewer_overlay)
        page.overlay.append(viewer_overlay)
        # Rouverte par-dessus elle-même (double clic) : ne pas mémoriser
        # son propre handler, sinon Échap ne rendait plus la main à Hub.
        if page.on_keyboard_event is not _viewer_on_key:
            _prev_keyboard["fn"] = page.on_keyboard_event
        page.on_keyboard_event = _viewer_on_key
        page.update(page._overlay)   # pas la grille derrière
        viewer_state["shown"] = True
        # Correction couleur finie pendant l'envoi ci-dessus : la montrer.
        _viewer_refresh()

    # ═════════════════════════════════════════════════════════════════════
    #  Menu "Ouvrir ▾" — favoris + récents + parcourir, tout au même endroit
    #  (spec §5). Overlay maison (mêmes primitives que la visionneuse) plutôt
    #  qu'un PopupMenuButton : évite l'incertitude d'un IconButton imbriqué
    #  dans un item de menu natif.
    # ═════════════════════════════════════════════════════════════════════
    def _menu_section_label(text):
        return ft.Container(
            content=ft.Text(text.upper(), size=CONSTANTS.TEXT_SM, color=GREY,
                            weight=ft.FontWeight.BOLD),
            padding=ft.Padding(10, 6, 10, 2))

    def _open_from_menu(path):
        _close_open_menu()
        _navigate(path)

    def _fav_row(fav):
        path = fav["path"]
        name = fav["label"] or os.path.basename(path) or path
        return ft.ListTile(
            leading=ft.Icon(ft.Icons.STAR, color=YELLOW, size=CONSTANTS.ICON_SM),
            title=ft.Text(name, size=CONSTANTS.TEXT_SM, color=WHITE, no_wrap=True),
            trailing=ft.IconButton(
                ft.Icons.CLOSE, icon_color=RED, icon_size=CONSTANTS.ICON_SM,
                tooltip="Retirer des favoris",
                on_click=lambda e, p=path: _remove_favorite(p)),
            on_click=lambda e, p=path: _open_from_menu(p),
            hover_color=GREY, dense=True,
            content_padding=ft.Padding(left=10, top=0, right=4, bottom=0),
        )

    def _recent_row(path):
        return ft.ListTile(
            leading=ft.Icon(ft.Icons.HISTORY, color=WHITE, size=CONSTANTS.ICON_SM),
            title=ft.Text(os.path.basename(path) or path, size=CONSTANTS.TEXT_SM,
                          color=WHITE, no_wrap=True),
            on_click=lambda e, p=path: _open_from_menu(p),
            hover_color=GREY, dense=True,
            content_padding=ft.Padding(left=10, top=0, right=8, bottom=0),
        )

    def _get_removable_drives():
        # Même logique que Dashboard.pyw:7159 (_get_removable_drives) :
        # détection cross-plateforme sans dépendance externe.
        drives = []
        try:
            if platform.system() == "Darwin":
                macos_system_volumes = {
                    "Macintosh HD", "Macintosh HD - Data",
                    "com.apple.TimeMachine.localsnapshots",
                    "Recovery", "Preboot", "VM", "Update",
                }
                for entry in os.scandir("/Volumes"):
                    if (entry.is_dir() and os.path.ismount(entry.path)
                            and entry.name not in macos_system_volumes
                            and not entry.name.startswith(".")):
                        drives.append((entry.name, entry.path))
            elif platform.system() == "Windows":
                import ctypes
                from concurrent.futures import ThreadPoolExecutor
                DRIVE_TYPE_REMOVABLE, DRIVE_TYPE_CDROM = 2, 5
                letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"

                def _check_letter(letter):
                    path = f"{letter}:\\"
                    drive_type = ctypes.windll.kernel32.GetDriveTypeW(path)
                    if (drive_type in (DRIVE_TYPE_REMOVABLE, DRIVE_TYPE_CDROM)
                            and os.path.exists(path)):
                        label_buffer = ctypes.create_unicode_buffer(261)
                        ctypes.windll.kernel32.GetVolumeInformationW(
                            path, label_buffer, 261, None, None,
                            None, None, 0)
                        label = label_buffer.value or letter
                        return (f"{label} ({letter}:)", path)
                    return None

                # Une lettre par thread : un lecteur multi-cartes avec un
                # slot vide peut bloquer plusieurs secondes sur
                # GetVolumeInformationW/os.path.exists (matériel interrogé
                # pour de vrai) — en série, ces délais s'additionnaient
                # lettre par lettre avant que le périphérique réellement
                # branché n'apparaisse (retour user : trop lent pour
                # accéder à une carte SD/clé USB avec un client en attente).
                with ThreadPoolExecutor(max_workers=len(letters)) as pool:
                    for result in pool.map(_check_letter, letters):
                        if result:
                            drives.append(result)
            else:  # Linux
                for base in ("/media", "/run/media"):
                    if not os.path.isdir(base):
                        continue
                    for entry in os.scandir(base):
                        if not entry.is_dir():
                            continue
                        if os.path.ismount(entry.path):
                            drives.append((entry.name, entry.path))
                        else:
                            try:
                                for sub in os.scandir(entry.path):
                                    if sub.is_dir() and os.path.ismount(sub.path):
                                        drives.append((sub.name, sub.path))
                            except PermissionError:
                                pass
        except Exception:
            pass
        return drives

    def _poll_removable_drives():
        # Comme Dashboard.pyw:7498 (_poll_removable_drives) : un scan
        # toutes les 3 s pendant toute la session, pour que le menu Ouvrir
        # lise une liste déjà à jour au lieu de scanner à chaque ouverture
        # (retour user : accès immédiat à une carte SD/clé USB avec un
        # client en attente). Les périphériques tout juste branchés
        # passent en tête de liste, les autres gardent leur ordre.
        prev_drives = []
        ordered_drives = []

        def _poll_phones():
            # Les téléphones MTP n'ont pas de lettre de lecteur : ils ne
            # peuvent pas passer par _get_removable_drives. Sondés ici pour
            # apparaître dans le même volet "Périphériques" du menu Ouvrir
            # (retour user 2026-08-07 : le bouton était perdu dans
            # Actions). list_devices() ouvre et referme chaque appareil
            # pour filtrer les emplacements de lecteur de cartes vides
            # (retour user 2026-08-15) : plus que ~50 ms si un vrai
            # téléphone est branché, mais reste sur un thread de travail,
            # donc apartment COM correct (cf. la RÈGLE dans la section
            # MTP), et sans impact sur l'UI.
            try:
                phones_state["list"] = [
                    (d.description, d.id) for d in mtp_devices.list_devices()]
            except Exception:
                phones_state["list"] = []

        # Premier sondage tout de suite : le scan initial des lecteurs, lui,
        # est fait en synchrone au démarrage, mais il doit rester hors du
        # thread principal pour les téléphones.
        _poll_phones()
        while True:
            time.sleep(3)
            try:
                drives = _get_removable_drives()
                if drives != prev_drives:
                    new_drives = [d for d in drives if d not in prev_drives]
                    existing_drives = [d for d in ordered_drives if d in drives]
                    ordered_drives = new_drives + existing_drives
                    prev_drives = drives
                    drives_state["list"] = ordered_drives
            except Exception:
                pass
            _poll_phones()

    def _eject_drive(path):
        # Même logique que Dashboard.pyw:7376 (_eject_drive).
        # Terminal vidé d'abord (retour user) : après une copie, le message
        # d'éjection se perdait derrière le défilement des fichiers copiés.
        _clear_terminal()
        _log_to_terminal(f"[...] Éjection en cours : {path}", VIOLET)

        def _run():
            sys_name = platform.system()
            for attempt in range(1, 4):
                try:
                    if sys_name == "Windows":
                        drive_letter = os.path.splitdrive(path)[0]
                        ps_cmd = (
                            f"(New-Object -comObject Shell.Application)"
                            f".Namespace(17).ParseName('{drive_letter}')"
                            f".InvokeVerb('Eject')")
                        subprocess.run(
                            ["powershell", "-Command", ps_cmd],
                            creationflags=subprocess.CREATE_NO_WINDOW,
                            timeout=10)
                        time.sleep(1.5)
                        if not os.path.exists(path):
                            _log_to_terminal(f"[OK] Éjecté : {path}", VIOLET)
                            return
                    elif sys_name == "Darwin":
                        result = subprocess.run(
                            ["diskutil", "eject", path],
                            capture_output=True, text=True, timeout=10)
                        if result.returncode == 0:
                            _log_to_terminal(f"[OK] Éjecté : {path}", VIOLET)
                            return
                    else:
                        result = subprocess.run(
                            ["umount", path],
                            capture_output=True, text=True, timeout=10)
                        if result.returncode == 0:
                            _log_to_terminal(f"[OK] Éjecté : {path}", VIOLET)
                            return
                except subprocess.TimeoutExpired:
                    pass
                except Exception as exc:
                    _log_to_terminal(f"[ERREUR] Éjection impossible : {exc}", RED)
                    return
                if attempt < 3:
                    time.sleep(1)
            _log_to_terminal(
                f"[ATTENTION] Éjection non confirmée : {path}", ORANGE)

        threading.Thread(target=_run, daemon=True).start()

    def _drive_row(name, path):
        return ft.ListTile(
            leading=ft.Icon(ft.Icons.USB, color=VIOLET, size=CONSTANTS.ICON_SM),
            title=ft.Text(name, size=CONSTANTS.TEXT_SM, color=WHITE, no_wrap=True),
            trailing=ft.IconButton(
                ft.Icons.EJECT, icon_color=LIGHT_GREY, icon_size=CONSTANTS.ICON_SM,
                tooltip="Éjecter le périphérique",
                on_click=lambda e, p=path: _eject_drive(p)),
            on_click=lambda e, p=path: _open_from_menu(p),
            hover_color=GREY, dense=True,
            content_padding=ft.Padding(left=10, top=0, right=4, bottom=0),
        )

    def _phone_row(description, pnp_id):
        # Pas de bouton Éjecter : un appareil MTP n'est pas monté comme un
        # volume, il se débranche sans précaution. Et pas de _open_from_menu
        # non plus : il n'y a pas de chemin disque à ouvrir, d'où le
        # dialogue de navigation dédié.
        return ft.ListTile(
            leading=ft.Icon(ft.Icons.PHONE_IPHONE, color=BLUE,
                            size=CONSTANTS.ICON_SM),
            title=ft.Text(description, size=CONSTANTS.TEXT_SM, color=WHITE,
                          no_wrap=True),
            trailing=ft.IconButton(
                ft.Icons.DOWNLOAD, icon_color=BLUE,
                icon_size=CONSTANTS.ICON_SM,
                tooltip="Tout copier depuis l'appareil",
                on_click=lambda e: (_close_open_menu(),
                                    _mtp_copy_all(pnp_id, description))),
            on_click=lambda e: (_close_open_menu(),
                                _open_mtp_import_dialog(pnp_id, description)),
            hover_color=GREY, dense=True,
            content_padding=ft.Padding(left=10, top=0, right=4, bottom=0),
        )

    def _remove_favorite(path):
        favs = [f for f in _load_favorites() if f["path"] != path]
        _save_favorites(favs)
        _build_open_menu()   # rafraîchit sans fermer (retirer plusieurs d'affilée)
        page.update()

    def _add_favorite_current(event=None):
        path = state["folder"]
        if not path:
            return
        path = os.path.normpath(path)
        favs = _load_favorites()
        if not any(f["path"] == path for f in favs):
            favs.insert(0, {"path": path, "label": os.path.basename(path)})
            _save_favorites(favs)
        _close_open_menu()

    async def _browse_from_menu(event):
        _close_open_menu()
        await _pick_folder(event)

    _MENU_LANE_WIDTH = 214
    _MENU_LANE_HEIGHT = 340

    def _menu_lane(title, items, empty_message):
        # Toujours une seule colonne par volet (défilement vertical si le
        # contenu déborde) — le menu Ouvrir reste figé à 3 colonnes
        # (Historique / Favoris / Périphériques), jamais plus (retour user).
        body = items or [ft.Container(
            content=ft.Text(empty_message, size=CONSTANTS.TEXT_SM, color=GREY),
            padding=ft.Padding(10, 8, 10, 8))]
        return ft.Container(
            width=_MENU_LANE_WIDTH, height=_MENU_LANE_HEIGHT,
            content=ft.Column([
                _menu_section_label(title),
                ft.Column(body, spacing=0, scroll=ft.ScrollMode.AUTO, expand=True),
            ], spacing=0, expand=True))

    def _build_open_menu():
        favs = _load_favorites()
        recents = _load_recent()

        recent_lane = _menu_lane(
            "Historique", [_recent_row(p) for p in recents[:30]],
            "Aucun dossier récent")
        fav_lane = _menu_lane(
            "Favoris", [_fav_row(f) for f in favs], "Aucun favori")
        # "Périphériques" lu directement dans drives_state["list"] — tenu
        # à jour en tâche de fond par _poll_removable_drives (toutes les
        # 3 s), donc déjà disponible sans scanner à l'ouverture du menu
        # (retour user : accès immédiat avec un client en attente).
        # Téléphones en tête : quand on en branche un, c'est pour l'ouvrir
        # tout de suite, alors qu'une clé/carte reste souvent branchée.
        drive_lane = _menu_lane(
            "Périphériques",
            [_phone_row(n, i) for n, i in phones_state["list"]]
            + [_drive_row(n, p) for n, p in drives_state["list"]],
            "Aucun périphérique externe")

        def _prune_recents():
            # Même raison que pour l'historique : la liste s'affiche telle
            # quelle tout de suite (non filtrée, cf. _load_recent), puis un
            # dossier disparu/injoignable (partage NAS endormi) est retiré
            # silencieusement une fois la vérification terminée, sans
            # jamais retarder l'affichage du menu (retour user).
            valid = [p for p in recents if os.path.isdir(p)]
            if valid == recents:
                return
            _save_recent(valid)
            _run_task(_apply_pruned, valid)

        async def _apply_pruned(valid):
            # Liste raccourcie posée dans la boucle Flet, pas depuis le
            # thread : isdir() sur un partage lent finit pendant qu'un
            # page.update() diffe encore l'ancienne liste, plus longue
            # (RangeError « 0..1: 2 », retour user). Menu refermé ou
            # reconstruit entre-temps (Favoris retiré...) : cette colonne
            # n'est plus affichée, rien à patcher.
            if (open_menu_overlay not in page.overlay
                    or open_menu_panel.content.controls[0].controls[0]
                    is not recent_lane):
                return
            items = [_recent_row(p) for p in valid[:30]] or [ft.Container(
                content=ft.Text("Aucun dossier récent",
                                size=CONSTANTS.TEXT_SM, color=GREY),
                padding=ft.Padding(10, 8, 10, 8))]
            recent_lane.content.controls[1].controls = items
            try:
                page.update()
            except Exception:
                pass

        threading.Thread(target=_prune_recents, daemon=True).start()

        footer = ft.Row([
            ft.TextButton(
                content=ft.Row([
                    ft.Icon(ft.Icons.FOLDER_OPEN_OUTLINED, color=ICON_ACTION,
                            size=CONSTANTS.ICON_SM),
                    ft.Text("Parcourir…", size=CONSTANTS.TEXT_SM, color=WHITE),
                ], spacing=6, tight=True),
                on_click=_browse_from_menu),
            ft.Container(expand=True),
            ft.TextButton(
                content=ft.Row([
                    ft.Icon(ft.Icons.STAR_OUTLINE, color=YELLOW, size=CONSTANTS.ICON_SM),
                    ft.Text("Ajouter ce dossier", size=CONSTANTS.TEXT_SM, color=WHITE),
                ], spacing=6, tight=True),
                on_click=_add_favorite_current, disabled=not state["folder"]),
        ])

        lanes = [
            recent_lane, ft.VerticalDivider(color=LIGHT_GREY),
            fav_lane, ft.VerticalDivider(color=LIGHT_GREY),
            drive_lane,
        ]

        open_menu_panel.content = ft.Column([
            ft.Row(lanes, spacing=6, vertical_alignment=ft.CrossAxisAlignment.START),
            ft.Divider(height=1, color=LIGHT_GREY),
            footer,
        ], spacing=6, tight=True)

    open_menu_panel = ft.Container(
        bgcolor=GREY, border_radius=10, padding=ft.Padding(6, 6, 6, 6),
        border=ft.Border.all(1, BLUE),
        content=ft.Column([], spacing=0),
    )
    # top/left approximatifs : open_menu_btn a déménagé de files_header vers
    # la WDA (retour user), donc l'ancien ancrage (top=84, left=52, sous
    # l'ex-emplacement du bouton) ne correspond plus — à ajuster visuellement
    # si le panneau n'est pas pile sous le bouton "Ouvrir".
    open_menu_overlay = ft.Stack([
        ft.Container(expand=True, on_click=lambda e: _close_open_menu()),
        ft.Container(content=open_menu_panel, top=STRIP_HEIGHT + 4, left=200),
    ], expand=True)

    def _close_open_menu(event=None):
        if open_menu_overlay in page.overlay:
            page.overlay.remove(open_menu_overlay)
            page.update()

    def _toggle_open_menu(event=None):
        if open_menu_overlay in page.overlay:
            _close_open_menu()
            return
        _build_open_menu()
        page.overlay.append(open_menu_overlay)
        page.update()

    def _go_to_parent_folder(event=None):
        folder = state["folder"]
        if not folder:
            return
        parent = os.path.dirname(folder)
        if parent and parent != folder:
            _navigate(parent)

    parent_folder_btn = _bar_icon_btn(
        ft.Icons.ARROW_UPWARD, ICON_ACTION, _go_to_parent_folder,
        "Dossier parent")

    def _refresh_folder(event=None):
        folder = state["folder"]
        if not folder:
            return
        _log_to_terminal("[CMD] Rafraîchir", BLUE)
        # On jette les miniatures en mémoire du dossier courant ET le
        # cache SQLite persistant (thumb_cache.purge_folder) : se fier au
        # stat() (mtime/size) pour détecter un changement ne suffit pas —
        # sur un dossier réseau/NAS, ce stat() peut lui-même être périmé
        # juste après l'écriture par un autre programme (retour user :
        # photo modifiée sur le NAS toujours affichée à l'ancienne après
        # Rafraîchir, seul un redémarrage complet de Hub la rafraîchissait
        # enfin). "Rafraîchir" est un geste explicite et rare : on force
        # une régénération inconditionnelle plutôt que de re-questionner
        # un stat() qui vient justement de tromper le cache une 1re fois.
        for p in [p for p in thumb_mem if os.path.dirname(p) == folder]:
            del thumb_mem[p]
        thumb_cache.purge_folder(folder)
        # Même souci côté visionneuse plein écran : une appli tierce
        # utilisée en plugin (Affinity, Topaz...) réenregistre l'image à
        # plat sous le même chemin, mais Flutter garde l'ancien contenu
        # décodé pour ce chemin (FileImage mis en cache par chemin, pas par
        # contenu) — Rafraîchir seul ne suffisait pas, il fallait quitter
        # Hub entièrement. On jette nos caches par chemin et on repousse
        # l'image actuellement affichée en bytes bruts (comme
        # _rotate_current), ce qui contourne ce cache Flutter.
        pages_loaded.clear()
        _viewer_color_cache.clear()
        viewer_rotated_bytes.clear()
        _pdf_page_render_cache.clear()
        _pdf_page_count_cache.clear()
        if viewer_overlay in page.overlay and viewer_state["paths"]:
            idx = viewer_state["index"]
            path = viewer_state["paths"][idx]
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except OSError:
                data = None
            if data is not None:
                ctrl = (page_image_controls.get(idx) if _HAS_PAGE_VIEW
                        else viewer_img)
                if ctrl is not None:
                    ctrl.src = data
                    if _HAS_PAGE_VIEW:
                        pages_loaded.add(idx)
                    page.update()
        # ponytail: ne force que l'image actuellement affichée ; si on
        # quitte puis revient sur la même image sans re-Rafraîchir, le
        # FileImage Flutter de ce chemin (mis en cache avant ce Rafraîchir)
        # peut resurgir. Solution complète : ne plus jamais passer par un
        # chemin brut en src, toujours des bytes — à faire si ça se reproduit.
        _navigate(folder)

    refresh_folder_btn = _bar_icon_btn(
        ft.Icons.REFRESH, ICON_ACTION, _refresh_folder, "Rafraîchir")

    def _create_folder_here(event=None):
        # Même principe que Dashboard.pyw:6218-6277 (create_new_folder) :
        # un simple dialogue nom -> os.makedirs, pas de duplication de
        # cette logique côté Data/ pour un geste aussi simple.
        folder = state["folder"]
        if not folder:
            return

        def _next_sequential_name():
            # Pas de nom saisi : "01", "02"... comme Transfert vers TEMP
            # (get_next_sequence_folder), jusqu'au premier nom libre.
            n = 1
            while os.path.exists(os.path.join(folder, f"{n:02d}")):
                n += 1
            return f"{n:02d}"

        def _on_confirm(value):
            name = value or _next_sequential_name()
            new_path = os.path.join(folder, name)
            try:
                os.makedirs(new_path, exist_ok=False)
            except OSError as exc:
                _log_to_terminal(f"[ERREUR] Création dossier : {exc}", RED)
                return
            _log_to_terminal(f"[OK] Dossier créé : {name}", BLUE)
            _navigate(new_path)

        _files_prompt("Créer un nouveau dossier", "nom-du-dossier",
                      _on_confirm)

    def _create_file_here(event=None):
        folder = state["folder"]
        if not folder:
            return

        def _on_confirm(name):
            if not name:
                return
            # Pas d'extension tapée -> .md par défaut (retour user : le
            # champ Renommer masque l'extension en suffixe fixe, la
            # confusion est de penser que "Créer un fichier" fait pareil).
            if not os.path.splitext(name)[1]:
                name += ".md"
            _folder_create_file(folder, name, "")
            _navigate(folder)

        ui_helpers.text_prompt_dialog(
            page, "Créer un fichier ici", _on_confirm, _KEYPAD_COLORS,
            hint_text="nom-du-fichier.md", confirm_label="Créer")

    # _launch_tool / _launch_transfert_temp / _launch_recadrage_auto /
    # _launch_two_in_one sont définis plus loin dans main() : lambda pour
    # différer la résolution jusqu'au clic (même principe partout ici).
    # Icône seule (pas de TextButton avec label) — retour user : usage
    # fréquent à chaque client, sorti du panneau Actions, mais sans bloat
    # de largeur en mode compagnon demi-écran.
    def _toolbar_icon_btn(icon, color, on_click, tooltip):
        # Couleurs inversées (fond plein, icône DARK) + ICON_LG — retour
        # user : plus visibles que le style GREY/icône colorée des boutons
        # voisins (parent/refresh/nouveau dossier), marge dispo en demi-écran.
        return ft.IconButton(
            icon=icon, icon_color=DARK, icon_size=CONSTANTS.ICON_LG,
            style=ft.ButtonStyle(bgcolor=color, padding=0),
            width=CONSTANTS.HUB_TOOLBAR_H, height=CONSTANTS.HUB_TOOLBAR_H,
            on_click=on_click,
            tooltip=tooltip,
        )

    kiosk_gauche_btn = _toolbar_icon_btn(
        ft.Icons.KEYBOARD_DOUBLE_ARROW_LEFT_SHARP, VIOLET,
        lambda e: _launch_tool("Kiosk gauche.py", is_local=True),
        "Kiosk gauche")

    transfert_temp_btn = _toolbar_icon_btn(
        ft.Icons.DRIVE_FILE_MOVE_OUTLINED, BLUE,
        lambda e: _launch_transfert_temp(e),
        "Transfert vers TEMP (dossier Download)")

    # ROUGE volontaire (exception à « une couleur = un rôle ») : c'est
    # l'outil le plus lancé de la journée, le repérer d'un coup d'œil dans
    # la barre prime sur la cohérence de la palette (retour user).
    recadrage_manuel_btn = _toolbar_icon_btn(
        ft.Icons.CROP_FREE, RED,
        lambda e: _launch_tool(
            "Recadrage manuel.pyw",
            extra_env={"TARIFF_TYPE": state["tariff_mode"]}),
        "Recadrage manuel")

    recadrage_auto_btn = _toolbar_icon_btn(
        ft.Icons.CROP, RED, lambda e: _launch_recadrage_auto(e),
        "Recadrage automatique")

    two_en_un_btn = _toolbar_icon_btn(
        ft.CupertinoIcons.SQUARE_SPLIT_2X1, RED,
        lambda e: _launch_two_in_one(e),
        "2 en 1")

    retouche_photo_btn = _toolbar_icon_btn(
        ft.Icons.TUNE, YELLOW,
        lambda e: _launch_tool("Retouche photo.pyw"),
        "Retouche photo")

    montage_collage_btn = _toolbar_icon_btn(
        ft.Icons.GRID_VIEW_OUTLINED, PINK,
        lambda e: _launch_montage_collage(e),
        "Montage collage")
    # Toujours actifs, avec ou sans sélection : sans fichier sélectionné,
    # les outils lancés par _launch_tool traitent tout le dossier (retour
    # user) — cf. Data/skills.md:21 (SELECTED_FILES absent = tout le
    # dossier) et le garde-fou déjà dans _launch_tool (folder requis).

    new_folder_btn = _bar_icon_btn(
        ft.Icons.CREATE_NEW_FOLDER_OUTLINED, YELLOW, _create_folder_here,
        "Créer un nouveau dossier")

    create_file_btn = _bar_icon_btn(
        ft.Icons.NOTE_ADD_OUTLINED, ICON_ACTION, _create_file_here,
        "Créer un fichier dans le dossier ouvert",
        disabled=not state["folder"])

    def _create_list_here(event=None):
        """Liste .json dans le dossier ouvert, ouverte dans Liste."""
        folder = state["folder"]
        if not folder:
            return

        def _on_confirm(name):
            if not name:
                return
            if not name.endswith(".json"):
                name += ".json"
            path = _unique_dest(folder, name)
            try:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump([], f)
            except OSError:
                return
            _navigate(folder)
            _liste_file["path"] = path
            liste_search_field.value = ""
            liste_search["value"] = ""
            _liste_reload()
            _select_surface("liste")

        ui_helpers.text_prompt_dialog(
            page, "Créer une liste ici", _on_confirm, _KEYPAD_COLORS,
            hint_text="liste.json", confirm_label="Créer")

    create_list_btn = _bar_icon_btn(
        ft.Icons.PLAYLIST_ADD, ICON_ACTION, _create_list_here,
        "Créer une liste dans le dossier ouvert",
        disabled=not state["folder"])

    open_menu_btn = ft.TextButton(
        content=ft.Row([
            ft.Icon(ft.Icons.FOLDER_OPEN_OUTLINED, color=ICON_ACTION,
                    size=CONSTANTS.ICON_SM),
            ft.Text("Ouvrir", size=CONSTANTS.TEXT_SM, color=WHITE,
                   weight=ft.FontWeight.W_600),
            ft.Icon(ft.Icons.ARROW_DROP_DOWN, color=WHITE, size=CONSTANTS.ICON_SM),
        ], spacing=4, tight=True),
        style=ft.ButtonStyle(bgcolor=GREY,
                             padding=ft.Padding(12, 0, 10, 0),
                             side=ft.BorderSide(1, BLUE)),
        height=CONSTANTS.HUB_TOOLBAR_H, on_click=_toggle_open_menu,
        tooltip="Favoris, récents, parcourir…",
    )

    # Accès direct à _set_print_count (déjà présent dans le panneau Actions)
    # depuis la barre Fichiers, à gauche de Mode commande (retour user).
    # Icônes seules sur toute cette barre, libellé en infobulle — cf. _seg_btn.
    # Ces trois-là étaient recopiés à la main sous la forme
    # TextButton(content=Icon(...)) — soit exactement ce que _seg_btn
    # produit déjà. Le garde-fou `len(selected) == 1` a été retiré :
    # _set_print_count applique déjà le même nombre à toute une sélection
    # multiple (targets = paths ou dossier entier), il bloquait donc sans
    # raison ce cas précis (retour user).
    print_count_btn = _seg_btn(
        ft.Icons.NUMBERS,
        "Changer le nombre de tirages (préfixe NX_) de la sélection",
        lambda e: _run_action(_set_print_count, list(selected)),
        color=YELLOW)

    # Recalcule commande.txt (dossier ouvert) après avoir changé le nombre
    # d'impressions de plusieurs photos, sans rouvrir Recadrage manuel.pyw
    # (retour user).
    update_order_btn = _seg_btn(
        ft.Icons.SYNC,
        "Recalcule commande.txt à partir des préfixes NX_ du dossier ouvert",
        lambda e: _run_action(_update_commande_file), color=ORANGE)

    # Icon() n'hérite pas de ButtonStyle.color (contrairement à Text()) —
    # couleur posée explicitement sur l'Icon, sinon elle reste au bleu par
    # défaut de Flet au lieu de CONSTANTS.COLOR_BLUE.
    # ORANGE comme le reste du cluster commande (nb de tirages, resync,
    # dossier de commande) : les quatre boutons servent une seule tâche.
    order_mode_btn = _seg_btn(
        ft.Icons.RECEIPT_LONG_OUTLINED,
        "Format + nombre directement sur chaque photo",
        _toggle_order_mode, color=ORANGE)
    # Ref sur l'Icon interne : _toggle_order_mode
    # recolore l'icône et le fond séparément selon l'état actif.
    order_mode_icon = order_mode_btn.content

    view_filter_cells = [
        ft.Container(ft.Text(label, size=CONSTANTS.TEXT_SM),
                     padding=ft.Padding(10, 4, 10, 4))
        for label, _h, _o in VIEW_FILTERS]
    view_filter = ft.CupertinoSlidingSegmentedButton(
        selected_index=0, controls=view_filter_cells, thumb_color=BLUE,
        on_change=_on_view_filter_change)
    _style_view_filter()

    tariff_switch = ft.Switch(
        label=("Tarif Impression" if state["tariff_mode"] == "PRINTS"
               else "Tarif Studio"),
        value=(state["tariff_mode"] == "PRINTS"),
        active_color=BLUE, on_change=_toggle_tariff,
        label_text_style=ft.TextStyle(size=CONSTANTS.TEXT_SM, color=WHITE),
        tooltip="Tarif utilisé par Recadrage manuel et le Kiosque")
    # Largeur fixe : "Tarif Impression" est plus long que "Tarif Studio".
    # Le conteneur seul ne suffisait pas (retour user) : centré (0, 0), il
    # recentrait tout le bloc switch+label à chaque changement de largeur
    # de texte, donc le toggle lui-même se déplaçait. Alignement à gauche
    # (-1, 0) : le toggle reste ancré, seul le texte à sa droite s'étire.
    tariff_wrap = ft.Container(
        content=tariff_switch, height=CONSTANTS.HUB_TOOLBAR_H, width=150,
        alignment=ft.Alignment(-1, 0), margin=ft.Margin.only(right=12))

    # _create_order_folder est défini plus loin (avec le reste de la logique
    # de commande) : lambda pour différer la résolution du nom jusqu'au clic.
    # Passe par _bar_icon_btn : c'est le seul de son cluster qui n'avait
    # pas la pastille grise de ses voisins (style oublié à la main).
    create_order_btn = _bar_icon_btn(
        ft.Icons.FOLDER_ZIP_OUTLINED, ORANGE,
        lambda e: _run_task(_create_order_folder, e),
        "Créer le dossier de commande", visible=order_mode["value"])

    # _open_actions est défini plus loin dans main() (avec le dialogue
    # Actions) : lambda pour différer la résolution du nom jusqu'au clic.
    # Recette « actif discret », cohérente avec les onglets (retour user).
    actions_btn = ft.Button(
        content=ft.Row([
            ft.Text("Actions", size=CONSTANTS.TEXT_SM,
                    color=ui_helpers.mix(ORANGE, "#FFFFFF", 0.45),
                    weight=ft.FontWeight.W_700),
            ft.Icon(ft.Icons.BOLT_OUTLINED, color=ORANGE,
                    size=CONSTANTS.ICON_SM),
        ], spacing=6, tight=True),
        style=ft.ButtonStyle(
            bgcolor=ui_helpers.mix(ORANGE, ACTIVE_BASE, 0.25),
            padding=ft.Padding(14, 10, 14, 10),
            side=ft.BorderSide(1, ft.Colors.with_opacity(0.6, ORANGE)),
            shape=ft.RoundedRectangleBorder(radius=10)),
        height=CONSTANTS.HUB_STATUSBAR_TAP_HEIGHT, on_click=lambda e: _open_actions(e),
    )

    # Chips Renommer -> Supprimer : à côté de la recherche (retour user :
    # accès direct sans ouvrir le panneau Actions, où ils restent aussi).
    # Icône seule + grisées (disabled) tant qu'aucune sélection valide —
    # retour user : toujours un feedback visuel maximal sur ce qui est
    # utilisable.
    # (bouton, sa couleur active) — `disabled=True` seul ne suffit pas à
    # griser visiblement une icône dont `icon_color` est fixé explicitement
    # (retour user : pas assez visible) ; on repasse aussi l'icône en
    # LIGHT_GREY à la main selon son état.
    # Rempli par _edit_icon_btn : une seule source de vérité pour la couleur
    # (avant, la couleur du call-site était ignorée et divergeait de celle
    # utilisée au dégrisage).
    _sel_edit_btns = []

    def _edit_icon_btn(icon, color, on_click, tooltip, selection_driven=True):
        # Même pastille que le reste de la barre (_bar_icon_btn), mais
        # icon_color=LIGHT_GREY au départ : cohérent avec disabled=True tant
        # que _refresh_edit_buttons() n'a pas encore tourné une 1re fois.
        btn = _bar_icon_btn(icon, LIGHT_GREY, on_click, tooltip,
                            disabled=True)
        if selection_driven:
            _sel_edit_btns.append((btn, color))
        return btn

    # NE PAS retirer les gardes `if selected else None` de ces lambdas en
    # les croyant redondantes avec `disabled` : le panneau Actions
    # (_action_row -> ft.ListTile) réutilise ces mêmes on_click et n'a,
    # LUI, aucun état désactivé. Sans la garde, une ligne Actions cliquée
    # sans sélection lance l'action à vide.
    renommer_btn = _edit_icon_btn(
        ft.Icons.DRIVE_FILE_RENAME_OUTLINE, BLUE_DARK,
        lambda e: _run_action(_rename_item, list(selected))
                  if len(selected) == 1 else None,
        "Renommer")
    copier_btn = _edit_icon_btn(
        ft.Icons.CONTENT_COPY, BLUE,
        lambda e: _run_action(_do_copy, list(selected)) if selected else None,
        "Copier")
    couper_btn = _edit_icon_btn(
        ft.Icons.CONTENT_CUT, BLUE,
        lambda e: _run_action(_do_cut, list(selected)) if selected else None,
        "Couper")
    # Coller ne dépend pas de la sélection mais du presse-papiers interne
    # (clipboard["paths"]) — grisé/dégrisé séparément, cf. _do_copy/_do_cut/
    # _do_paste : hors de _sel_edit_btns.
    coller_btn = _edit_icon_btn(
        ft.Icons.CONTENT_PASTE, HOVER_YELLOW,
        lambda e: _run_action(_do_paste),
        "Coller", selection_driven=False)
    # ORANGE volontaire : « Zipper » produit un fichier au lieu d'agir sur
    # place, on le repère d'un coup d'œil parmi les bleus (retour user).
    zipper_btn = _edit_icon_btn(
        ft.Icons.FOLDER_ZIP_OUTLINED, ORANGE,
        lambda e: _run_action(_do_zip, list(selected)) if selected else None,
        "Zipper")
    ajouter_ia_btn = _edit_icon_btn(
        ft.Icons.SMART_TOY_OUTLINED, VIOLET,
        lambda e: _run_action(_add_to_ai, list(selected)) if selected else None,
        "Ajouter à l'IA")
    proprietes_btn = _edit_icon_btn(
        ft.Icons.INFO_OUTLINE, BLUE,
        lambda e: _show_properties(list(selected)) if selected else None,
        "Propriétés")
    supprimer_btn = _edit_icon_btn(
        ft.Icons.DELETE_OUTLINE, RED,
        lambda e: _run_action(_do_delete, list(selected)) if selected else None,
        "Supprimer")

    def _set_edit_btn_state(btn, color, enabled):
        btn.disabled = not enabled
        btn.icon_color = color if enabled else LIGHT_GREY

    def _refresh_edit_buttons():
        n = len(selected)
        for btn, color in _sel_edit_btns:
            # Renommer n'a de sens que sur un seul élément ; les autres
            # acceptent n'importe quelle sélection non vide. Test par
            # identité plutôt qu'un `[1:]` qui dépendait de l'ordre de
            # création des boutons.
            enabled = (n == 1) if btn is renommer_btn else (n > 0)
            _set_edit_btn_state(btn, color, enabled)
        _set_edit_btn_state(coller_btn, HOVER_YELLOW, bool(clipboard["paths"]))
        for btn, _color in _sel_edit_btns + [(coller_btn, HOVER_YELLOW)]:
            try:
                btn.update()
            except Exception:
                pass

    edit_btns_row = ft.Row(
        [renommer_btn,
        ft.Container(ft.VerticalDivider(color=LIGHT_GREY),
            height=CONSTANTS.HUB_TOOLBAR_H),
        copier_btn, couper_btn, coller_btn,
        ft.Container(ft.VerticalDivider(color=LIGHT_GREY),
        height=CONSTANTS.HUB_TOOLBAR_H),
        zipper_btn, ajouter_ia_btn, proprietes_btn, supprimer_btn],
        spacing=4)

    # Repli "..." sous CONSTANTS.HUB_TITLEBAR_NARROW_WIDTH, même principe
    # que la barre de titre (retour user) : ces 8 boutons ne wrappaient
    # pas et débordaient hors champ en demi-écran. Les libellés/couleurs
    # dupliquent volontairement renommer_btn..supprimer_btn ci-dessus —
    # simplification assumée : le menu n'a pas leur état grisé/dégrisé
    # (_refresh_edit_buttons ne le pilote pas), les handlers eux-mêmes
    # protègent déjà contre une sélection vide (garde `if selected else
    # None`), donc cliquer un item du menu sans rien sélectionné ne fait
    # rien — juste sans le retour visuel grisé de la version large.
    _EDIT_MENU_TOOLS = [
        (ft.Icons.DRIVE_FILE_RENAME_OUTLINE, BLUE_DARK, "Renommer",
         lambda e: _run_action(_rename_item, list(selected))
                   if len(selected) == 1 else None),
        (ft.Icons.CONTENT_COPY, BLUE, "Copier",
         lambda e: _run_action(_do_copy, list(selected)) if selected
                   else None),
        (ft.Icons.CONTENT_CUT, BLUE, "Couper",
         lambda e: _run_action(_do_cut, list(selected)) if selected
                   else None),
        (ft.Icons.CONTENT_PASTE, HOVER_YELLOW, "Coller",
         lambda e: _run_action(_do_paste)),
        (ft.Icons.FOLDER_ZIP_OUTLINED, ORANGE, "Zipper",
         lambda e: _run_action(_do_zip, list(selected)) if selected
                   else None),
        (ft.Icons.SMART_TOY_OUTLINED, VIOLET, "Ajouter à l'IA",
         lambda e: _run_action(_add_to_ai, list(selected)) if selected
                   else None),
        (ft.Icons.INFO_OUTLINE, BLUE, "Propriétés",
         lambda e: _show_properties(list(selected)) if selected
                   else None),
        (ft.Icons.DELETE_OUTLINE, RED, "Supprimer",
         lambda e: _run_action(_do_delete, list(selected)) if selected
                   else None),
    ]
    edit_btns_menu = ft.PopupMenuButton(
        icon=ft.Icons.MORE_HORIZ, icon_color=WHITE,
        icon_size=CONSTANTS.ICON_SM,
        tooltip="Renommer, copier, couper, coller, zipper, "
                "ajouter à l'IA, supprimer",
        items=[
            ft.PopupMenuItem(
                content=ft.Row([
                    ft.Icon(icon, color=color, size=CONSTANTS.ICON_SM),
                    ft.Text(label, size=CONSTANTS.TEXT_SM, color=WHITE),
                ], spacing=8),
                on_click=handler)
            for icon, color, label, handler in _EDIT_MENU_TOOLS
        ],
        visible=False,
    )

    touch_actions_line = ft.Row(
        [search_field_wrap, edit_btns_row, edit_btns_menu],
        spacing=32, vertical_alignment=ft.CrossAxisAlignment.CENTER, expand=True)

    # Seul "Nombre d'impressions" (print_count_btn) a un double dans le
    # panneau Actions (_fichier_actions) — retour user : seules les icônes
    # dupliquées là-bas peuvent se replier, tout le reste de cette ligne
    # (sélection, affichage, commande) reste TOUJOURS visible, sans repli.
    print_count_menu = ft.PopupMenuButton(
        icon=ft.Icons.MORE_HORIZ, icon_color=YELLOW,
        icon_size=CONSTANTS.ICON_SM,
        tooltip="Changer le nombre de tirages de la sélection",
        items=[
            ft.PopupMenuItem(
                content=ft.Row([
                    ft.Icon(ft.Icons.NUMBERS, color=YELLOW,
                           size=CONSTANTS.ICON_SM),
                    ft.Text("Nombre de tirages", size=CONSTANTS.TEXT_SM,
                           color=WHITE),
                ], spacing=8),
                on_click=lambda e: _run_action(
                    _set_print_count, list(selected)))
        ],
        visible=False,
    )
    def _toggle_touch_mode(event):
        if os.path.exists(_TOUCH_MODE_FILE):
            os.remove(_TOUCH_MODE_FILE)
        else:
            open(_TOUCH_MODE_FILE, "w").close()
        _style_touch_btn()
        _render()

    def _style_touch_btn():
        on = os.path.exists(_TOUCH_MODE_FILE)
        touch_btn.selected = on
        touch_btn.icon_color = BLUE if on else LIGHT_GREY
        touch_btn.tooltip = ("Mode tactile : le doigt fait défiler"
                             if on else "Mode souris : glisser-déposer")

    touch_btn = ft.IconButton(ft.Icons.TOUCH_APP,
                              on_click=_toggle_touch_mode)
    _style_touch_btn()

    selection_actions_row = ft.Row([
        _seg_btn(ft.Icons.SELECT_ALL, "Tout sélectionner", _toggle_all,
                 color=VIOLET),
        _seg_btn(ft.Icons.FLIP, "Inverser", _invert, color=VIOLET),
        _seg_btn(ft.Icons.EVENT, "Même date", _select_same_date,
                 color=VIOLET),
        view_filter,
        touch_btn,
        ft.Container(expand=True),
        print_count_btn,
        print_count_menu,
        update_order_btn,
        order_mode_btn,
        create_order_btn,
    ], spacing=10, expand=True,
       vertical_alignment=ft.CrossAxisAlignment.CENTER)

    # Ligne 1 : dossier parent/rafraîchir/nouveau dossier/créer fichier +
    # Kiosk gauche/Transfert TEMP + tri/affichage TOUJOURS visibles
    # (retour user : seules les icônes qui ont un double dans le panneau
    # Actions peuvent se replier — Transfert TEMP en a désormais un, mais
    # reste ici toujours visible par cohérence avec Kiosk gauche). Seuls
    # les 5 lanceurs présents dans _ACTION_CATEGORIES (Recadrage
    # manuel/auto, 2 en 1, Retouche par lot, Augmentation IA) se replient
    # dans un menu "..." en dessous de CONSTANTS.HUB_TITLEBAR_NARROW_WIDTH.
    tools_nav_row = ft.Row([
        parent_folder_btn, refresh_folder_btn, new_folder_btn,
        ft.Container(ft.VerticalDivider(color=LIGHT_GREY),
                    height=CONSTANTS.HUB_TOOLBAR_H),
        kiosk_gauche_btn, transfert_temp_btn,
        ft.Container(ft.VerticalDivider(color=LIGHT_GREY),
                    height=CONSTANTS.HUB_TOOLBAR_H),
        create_file_btn,
        create_list_btn,
    ], spacing=8)
    # Boutons enveloppés : IconButton n'a pas d'offset, le Container
    # porte l'animation (cascade boutons puis fichiers, retour user).
    tools_nav_row.controls = [ft.Container(c)
                              for c in tools_nav_row.controls]

    _LAUNCHER_MENU_TOOLS = [
        (ft.Icons.CROP_FREE, RED, "Recadrage manuel",
         lambda e: _launch_tool(
             "Recadrage manuel.pyw",
             extra_env={"TARIFF_TYPE": state["tariff_mode"]})),
        (ft.Icons.CROP, RED, "Recadrage automatique",
         lambda e: _launch_recadrage_auto(e)),
        (ft.CupertinoIcons.SQUARE_SPLIT_2X1, RED, "2 en 1",
         lambda e: _launch_two_in_one(e)),
        (ft.Icons.TUNE, YELLOW, "Retouche photo",
         lambda e: _launch_tool("Retouche photo.pyw")),
        (ft.Icons.GRID_VIEW_OUTLINED, PINK, "Montage collage",
         lambda e: _launch_montage_collage(e)),
    ]
    launcher_row = ft.Row([
        recadrage_manuel_btn, recadrage_auto_btn, two_en_un_btn,
        ft.Container(ft.VerticalDivider(color=LIGHT_GREY),
                    height=CONSTANTS.HUB_TOOLBAR_H),
        retouche_photo_btn,
        ft.Container(ft.VerticalDivider(color=LIGHT_GREY),
                    height=CONSTANTS.HUB_TOOLBAR_H),
        montage_collage_btn,
    ], spacing=8)
    launcher_row.controls = [ft.Container(c)
                             for c in launcher_row.controls]
    launcher_menu = ft.PopupMenuButton(
        icon=ft.Icons.MORE_HORIZ, icon_color=WHITE,
        icon_size=CONSTANTS.ICON_SM,
        tooltip="Recadrages, 2 en 1, retouche par lot, augmentation IA",
        items=[
            ft.PopupMenuItem(
                content=ft.Row([
                    ft.Icon(icon, color=color, size=CONSTANTS.ICON_SM),
                    ft.Text(label, size=CONSTANTS.TEXT_SM, color=WHITE),
                ], spacing=8),
                on_click=handler)
            for icon, color, label, handler in _LAUNCHER_MENU_TOOLS
        ],
        visible=False,
    )

    files_header = ft.Container(
        content=ft.Column([
            ft.Row([
                tools_nav_row,
                ft.Container(ft.VerticalDivider(color=LIGHT_GREY),
                            height=CONSTANTS.HUB_TOOLBAR_H),
                launcher_row,
                launcher_menu,
                ft.Container(expand=True),
                sort_btn,
                view_seg_wrap,
            ], spacing=12, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            selection_actions_row,
            touch_actions_line,
        ], spacing=10),
        padding=ft.Padding(12, 12, 12, 8),
        bgcolor=BACKGROUND,
    )

    # Barre d'onglets (dossiers ouverts) — motif Container cliquable + ink,
    # comme rail_tabs (_select_surface plus bas) : pas de ft.Tabs, jamais
    # utilisé ailleurs dans le dépôt.
    folder_tabs_row = ft.Row([], spacing=4, scroll=ft.ScrollMode.AUTO)
    folder_tabs_bar = ft.Container(
        content=folder_tabs_row, padding=ft.Padding(12, 6, 12, 0),
        bgcolor=BACKGROUND)
    _render_folder_tabs()

    # Souris sur l'onglet Fichiers : Ctrl+C/V/X/A pour lui, même si un
    # champ (Notes, Mails…) garde le focus (retour user).
    _files_hover_state = {"on": False, "at": 0.0}

    def _files_hover(e):
        ft.context.disable_auto_update()   # cf. _hover des tuiles
        on = e.data in (True, "true")
        if on and not _files_hover_state["on"]:
            _files_hover_state["at"] = time.monotonic()
        _files_hover_state["on"] = on

    def _files_owns_keys():
        """Souris entrée dans Fichiers après le dernier focus d'un
        champ : le champ est oublié, Ctrl+C/V vont aux fichiers (retour
        user : collage mort après changement d'onglet)."""
        return _files_hover_state["on"] and all(
            _TEXT_FOCUS_AT.get(k, 0) < _files_hover_state["at"]
            for k in _TEXT_FOCUS)

    # Bouton invisible qui reprend le focus quand on clique dans
    # Fichiers : le champ texte le perd vraiment (sinon Ctrl+V y
    # collerait aussi du texte).
    _focus_sink = ft.IconButton(ft.Icons.CIRCLE, opacity=0, width=1,
                                height=1, left=0, top=0)

    def _tap_outside(field):
        if _files_hover_state["on"] and _TEXT_FOCUS.get(id(field)):
            _TEXT_FOCUS.pop(id(field), None)
            _run_task(_focus_sink.focus)
    _TAP_OUTSIDE["fn"] = _tap_outside

    files_surface = ft.Column([
        files_header,
        folder_tabs_bar,
        ft.Divider(height=1, color=GREY),
        ft.Stack([files_body, files_veil, files_prompt, _focus_sink],
                 expand=True),
    ], expand=True, spacing=0)
    # Toute la surface (barres du haut comprises), pas seulement la grille.
    files_surface = ft.Container(files_surface, expand=True,
                                 on_hover=_files_hover)

    # → Data/hub_notes.py
    _o = hub_notes.build(SimpleNamespace(**{**globals(), **locals()}, late__focus_active_surface=lambda *a, **k: _focus_active_surface(*a, **k), late__log_to_terminal=lambda *a, **k: _log_to_terminal(*a, **k), late__sync_notes_btn=lambda *a, **k: _sync_notes_btn(*a, **k)))
    _constants_path = _o["_constants_path"]
    _notes_load = _o["_notes_load"]
    _notes_save = _o["_notes_save"]
    _open_path_in_notes = _o["_open_path_in_notes"]
    _show_notes_panel = _o["_show_notes_panel"]
    _toggle_notes = _o["_toggle_notes"]
    note_target = _o["note_target"]
    notes_field = _o["notes_field"]
    notes_is_preview = _o["notes_is_preview"]
    notes_panel = _o["notes_panel"]
    notes_preview = _o["notes_preview"]

    # → Data/hub_ia_chat.py
    _o = hub_ia_chat.build(SimpleNamespace(**{**globals(), **locals()}, late__ai_generate=lambda *a, **k: _ai_generate(*a, **k), late__busy_end=lambda *a, **k: _busy_end(*a, **k), late__busy_start=lambda *a, **k: _busy_start(*a, **k), late__liste_reload=lambda *a, **k: _liste_reload(*a, **k), late__log_to_terminal=lambda *a, **k: _log_to_terminal(*a, **k), late__select_surface=lambda *a, **k: _select_surface(*a, **k)))
    _ai_attach_image = _o["_ai_attach_image"]
    _ai_remove_image = _o["_ai_remove_image"]
    _ai_refresh_attach_row = _o["_ai_refresh_attach_row"]
    _ai_header_separator = _o["_ai_header_separator"]
    _ai_load_history = _o["_ai_load_history"]
    ai_attach_row = _o["ai_attach_row"]
    ai_copy_button = _o["ai_copy_button"]
    ai_image_quality_dropdown = _o["ai_image_quality_dropdown"]
    ai_image_size_group = _o["ai_image_size_group"]
    ai_mic_button = _o["ai_mic_button"]
    ai_model_dropdown = _o["ai_model_dropdown"]
    ai_pending_images = _o["ai_pending_images"]
    ai_progress_bar = _o["ai_progress_bar"]
    ai_send_button = _o["ai_send_button"]
    ai_speaker_button = _o["ai_speaker_button"]
    ai_status_text = _o["ai_status_text"]
    ai_stop_button = _o["ai_stop_button"]
    ai_to_notepad_button = _o["ai_to_notepad_button"]
    ai_vasy_button = _o["ai_vasy_button"]
    _add_to_ai = _o["_add_to_ai"]
    _ai_get_credential = _o["_ai_get_credential"]
    _ai_navigate_async = _o["_ai_navigate_async"]
    _ai_update_and_scroll = _o["_ai_update_and_scroll"]
    _mic_hotkey_start = _o["_mic_hotkey_start"]
    ai_chat_view = _o["ai_chat_view"]
    ai_input_field = _o["ai_input_field"]

    # → Data/hub_ia_gallery.py
    _o = hub_ia_gallery.build(SimpleNamespace(**{**globals(), **locals()}, late__launch_tool=lambda *a, **k: _launch_tool(*a, **k), late__log_to_terminal=lambda *a, **k: _log_to_terminal(*a, **k)))
    _ai_generate = _o["_ai_generate"]
    ia_surface = _o["ia_surface"]
    ia_cascade = _o["ia_cascade"]

    # ═════════════════════════════════════════════════════════════════════
    #  Surface Liste / Mode commande — tableau de commande :
    #  order[path] = {format: nombre}, plusieurs formats possibles par photo.
    #  Édition via un badge cliquable sur la vignette (bouton "Mode commande"
    #  dans Fichiers), jamais de clic droit. Tarif dégressif PRINTS (mêmes
    #  paliers que Data/kiosk_flet.pyw : <=10 | <=50 | <=100 | <=200 | >200)
    #  + frais d'amorce si la commande n'est pas vide (CONSTANTS.ORDER_SETUP_FEE,
    #  partagé avec kiosk_flet.pyw).
    # ═════════════════════════════════════════════════════════════════════
    _ORDER_SETUP_FEE = CONSTANTS.ORDER_SETUP_FEE

    def _order_unit_price(fmt, total_count):
        # Carrés inclus (PRICE_ALIASES), absents de l'ancienne copie.
        return CONSTANTS.unit_price(fmt, total_count) or 0.0

    def _order_lines():
        """Aplati order[path]={format:n} en lignes (path, format, count)."""
        return [(p, fmt, n) for p, formats in order.items()
                for fmt, n in formats.items()]

    def _order_totals():
        format_totals = {}
        for _p, fmt, n in _order_lines():
            format_totals[fmt] = format_totals.get(fmt, 0) + n
        prices = {}
        grand_total = 0.0
        for p, fmt, n in _order_lines():
            unit = _order_unit_price(fmt, format_totals[fmt])
            price = round(unit * n, 2)
            prices[(p, fmt)] = price
            grand_total += price
        if order:
            grand_total += _ORDER_SETUP_FEE
        return prices, round(grand_total, 2)

    async def _create_order_folder(event=None):
        if not order:
            return
        dest_root = await ft.FilePicker().get_directory_path(
            dialog_title="Dossier de destination pour la commande",
            initial_directory=state["folder"] or None)
        if not dest_root:
            return
        order_folder = _unique_dest(dest_root, "COMMANDE")
        os.makedirs(order_folder, exist_ok=True)
        prices, grand_total = _order_totals()
        manifest = []
        for path, fmt, n in _order_lines():
            if not os.path.isfile(path):
                continue
            # Un sous-dossier par format/taille, avec dans chacun le
            # nombre de tirages en préfixe du nom (ex. "3X_photo.jpg") —
            # facilite le tri chez l'imprimeur (retour user).
            fmt_folder = os.path.join(order_folder, fmt)
            os.makedirs(fmt_folder, exist_ok=True)
            is_bw = order_bw.get(path, False)
            stem, ext = os.path.splitext(os.path.basename(path))
            nb_marker = "_NB" if is_bw else ""
            dest = _unique_dest(fmt_folder, f"{n}X_{stem}{nb_marker}{ext}")
            try:
                if is_bw:
                    with PILImage.open(path) as im:
                        im.convert("L").convert("RGB").save(dest)
                else:
                    shutil.copy2(path, dest)
            except Exception:
                continue
            nb_label = " (N&B)" if is_bw else ""
            manifest.append(
                f"{fmt}/{os.path.basename(dest)} — {fmt}{nb_label} × {n} = "
                f"{prices[(path, fmt)]:.2f} €")
        # Récap par format (retour user : besoin du nombre de photos à
        # côté du prix par taille, pour reporter facilement dans le
        # logiciel de caisse — le décompte global (grand_total) reste
        # affiché en plus, pas à la place).
        format_totals: dict[str, int] = {}
        for _p, fmt, n in _order_lines():
            format_totals[fmt] = format_totals.get(fmt, 0) + n
        format_price_totals: dict[str, float] = {}
        for (path, fmt), price in prices.items():
            format_price_totals[fmt] = round(
                format_price_totals.get(fmt, 0.0) + price, 2)
        manifest.append("")
        for fmt in sorted(format_totals):
            manifest.append(
                f"{fmt} : {format_totals[fmt]} photo(s) = "
                f"{format_price_totals[fmt]:.2f} €")
        manifest.append(f"\nTOTAL : {grand_total:.2f} €")
        try:
            with open(os.path.join(order_folder, "commande.txt"), "w",
                     encoding="utf-8") as f:
                f.write("\n".join(manifest))
        except OSError:
            pass
        _navigate(order_folder)

    # ═════════════════════════════════════════════════════════════════════
    #  Surface Liste — lecteur/éditeur .json générique (façon
    #  Data/SidePanel.pyw) : mots-clés ou tout autre texte à copier hors de
    #  l'app (ex. fiches PrestaShop). Format : liste d'objets dict, colonnes
    #  libres (ex. {"nom": str, "description": str} ou tout autre schéma) ;
    #  les colonnes affichées s'adaptent aux clés trouvées dans le fichier.
    #  L'IA y écrit avec les outils fichiers génériques (create_file/
    #  edit_file, pas d'outil dédié) ; le callback refresh() du chat (cf.
    #  tool_ui plus haut) recharge cette surface après chaque appel d'outil,
    #  comme le pubsub "refresh" de SidePanel.
    # ═════════════════════════════════════════════════════════════════════
    _liste_file = {"path": CONSTANTS.state_file(".liste.json")}
    liste_entries = []
    # tâche/fait par défaut (retour user : usage principal = todo list du
    # jour) — une colonne "fait" est rendue en case à cocher (_liste_row),
    # le reste s'affiche en texte comme n'importe quelle autre liste .json
    # chargée (fiches PrestaShop, mots-clés...).
    _LISTE_DEFAULT_COLUMNS = ["tâche", "fait"]
    _LISTE_DONE_COLUMN = "fait"
    # Arborescence (retour user, liste de prix, todo) : la colonne
    # "catégorie" devient un titre de groupe au-dessus de ses lignes au
    # lieu d'être répétée sur chacune. Le fichier reste plat (synchro
    # Notion).
    _LISTE_GROUP_COLUMN = "catégorie"
    # 2e colonne libre (retour user : devis = destinataire + détails),
    # rendue en Markdown (listes à puces, gras, italique).
    _LISTE_DETAILS_COLUMN = "détails"

    def _liste_is_done(entry):
        return str(entry.get(_LISTE_DONE_COLUMN, "")).strip().lower() in (
            "true", "1", "oui", "x")

    def _liste_columns():
        # ponytail: colonnes = union ordonnée des clés rencontrées ;
        # défaut nom/description si le fichier est vide (nouveau fichier).
        schema = _LISTE_SCHEMAS.get(
            os.path.basename(_liste_file["path"] or "").lstrip("."))
        if schema:
            return list(schema)
        columns = []
        for entry in liste_entries:
            for key in entry:
                if key not in columns:
                    columns.append(key)
        return columns or list(_LISTE_SCHEMAS.get(
            os.path.basename(_liste_file["path"] or "").lstrip("."),
            _LISTE_DEFAULT_COLUMNS))

    # Caisse de secours (retour user) : jour = catégorie, heure auto,
    # paiement au menu. ponytail: schéma en dur, une seule liste concernée.
    # Clés sans point : le fichier s'appelle .liste-x ou liste-x selon
    # la machine (synchro hub_sync).
    _LISTE_SCHEMAS = {"liste-caisse.json": [
        "catégorie", "description", "paiement", "total", "heure"],
        # Studio Noël : catégorie = créneau (9h30…16h30).
        "liste-noel.json": [
            "catégorie", "nom", "téléphone", "e-mail", "panneau"]}

    def _liste_autofill(entry, is_new):
        total = str(entry.get("total", "")).strip()
        if re.fullmatch(r"\d+(?:[.,]\d+)?", total):
            entry["total"] = f"{total} €"  # chiffres seuls (retour user)
        if not is_new or "heure" not in _liste_columns():
            return
        now = datetime.datetime.now()
        if not entry.get("heure"):
            entry["heure"] = now.strftime("%H:%M")
        entry[_LISTE_GROUP_COLUMN] = now.strftime("%d/%m/%Y")  # jour

    _liste_load_error = {"msg": None}

    # ── Synchro via le Pi (hub_sync) : todo list + prix ─────────────────
    # Fichier local = copie de travail (hors ligne OK). Push raté -> nom
    # noté "en attente", repoussé au prochain chargement au lieu d'être
    # écrasé par la version du Pi. ponytail: dernier qui écrit gagne.
    _SYNC_DIRTY_FILE = CONSTANTS.state_file(".hub_sync_dirty.json")
    _sync_lock = threading.Lock()

    def _sync_name(path):
        base = os.path.basename(path or "").lstrip(".")
        if base.startswith("liste-") and base.endswith(".json"):
            return base[:-5]  # listes en plus, partagées via le Pi
        return {_LISTE_TODO_PATH: "liste", _PRIX_PATH: "prix"}.get(path)

    def _sync_dirty(name, flag=None):
        with _sync_lock:
            try:
                with open(_SYNC_DIRTY_FILE, encoding="utf-8") as f:
                    dirty = set(json.load(f))
            except (OSError, ValueError):
                dirty = set()
            if flag is None:
                return name in dirty
            (dirty.add if flag else dirty.discard)(name)
            try:
                with open(_SYNC_DIRTY_FILE, "w", encoding="utf-8") as f:
                    json.dump(sorted(dirty), f)
            except OSError:
                pass

    def _sync_read_local(path):
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    # Base = dernière version lue/écrite sur le Pi : permet de fusionner
    # (hub_sync.sync_put) au lieu d'écraser une édition faite ailleurs.
    def _sync_base(name, rows=None):
        path = CONSTANTS.state_file(f".hub_sync_base_{name}.json")
        if rows is None:
            return _sync_read_local(path)
        CONSTANTS.save_json(path, rows)

    def _sync_push(path):
        name = _sync_name(path)
        if not name or not hub_sync.available():
            return
        rows = _sync_read_local(path)
        if rows is None:
            return
        try:
            base = _sync_base(name)
            merged = hub_sync.sync_put(name, base, rows)
            _sync_base(name, merged)
            _sync_dirty(name, False)
            if merged != rows:
                # Ajouts d'un autre appareil intégrés : copie locale à jour.
                CONSTANTS.save_json(path, merged)
                with _liste_lock:
                    if _liste_file["path"] == path:
                        _liste_load(pull=False)
                        _liste_render()
        except Exception as exc:
            _sync_dirty(name, True)
            _log_to_terminal(f"[Synchro] {name} pas envoyée au Pi : {exc}",
                             ORANGE)

    def _sync_push_bg(path):
        threading.Thread(target=_sync_push, args=(path,),
                         daemon=True).start()

    def _sync_pull(path):
        name = _sync_name(path)
        if not name or not hub_sync.available():
            return
        if _sync_dirty(name):
            _sync_push(path)
            return
        try:
            rows = hub_sync.get(name)
        except Exception as exc:
            _log_to_terminal(f"[Synchro] Pi injoignable, copie locale : "
                             f"{exc}", ORANGE)
            return
        if rows is None:
            _sync_push(path)  # 1re fois : la copie locale amorce le Pi
            return
        _sync_base(name, rows)
        if rows == _sync_read_local(path):
            return
        _backup_file(path)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(rows, f, ensure_ascii=False, indent=2)
        with _liste_lock:
            if _liste_file["path"] == path:
                _liste_load(pull=False)
                _liste_render()

    # Synchro en arrière-plan et clics se croisaient : deux chargements
    # ou deux rendus entrelacés laissaient des lignes de l'ancienne liste
    # (retour user). Un seul à la fois.
    _liste_lock = threading.RLock()

    def _liste_load(pull=True):
        if pull and _sync_name(_liste_file["path"]):
            threading.Thread(target=_sync_pull, daemon=True,
                             args=(_liste_file["path"],)).start()
        with _liste_lock:
            _liste_load_locked()

    def _liste_load_locked():
        # Erreur explicite plutôt qu'un "Liste vide" muet en cas de JSON
        # invalide ou de mauvais format (retour user : un fichier .json
        # cliqué dans Fichiers pouvait sembler vide sans qu'on sache si
        # c'est le fichier qui est vide ou le format qui ne convient pas).
        liste_entries.clear()
        _liste_load_error["msg"] = None
        path = _liste_file["path"]
        if not os.path.exists(path):
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as exc:
            _liste_load_error["msg"] = f"JSON invalide : {exc}"
            return
        if not isinstance(data, list):
            _liste_load_error["msg"] = (
                "Ce fichier ne contient pas une liste d'entrées "
                f"(racine : {type(data).__name__}).")
            return
        for item in data:
            if isinstance(item, dict):
                liste_entries.append({k: str(v) for k, v in item.items()})
            else:
                # ponytail: tolère une liste de valeurs simples (pas
                # seulement des objets {"nom":...}) plutôt que de la
                # faire disparaître silencieusement.
                liste_entries.append({"nom": str(item), "description": ""})

    def _liste_save():
        path = _liste_file["path"]
        try:
            _backup_file(path)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(liste_entries, f, ensure_ascii=False, indent=2)
            _sync_push_bg(path)
        except Exception as exc:
            # Sans ce log, un échec d'écriture (disque plein, clé USB
            # débranchée...) perdait les modifs de la Liste sans aucun
            # signal, contrairement à _liste_load qui remonte déjà ses
            # erreurs (retour audit).
            _log_to_terminal(f"[ERREUR] Sauvegarde Liste : {exc}", RED)

    def _liste_copy(text):
        async def _do():
            # ponytail: page.clipboard a été retiré en Flet 1.0 (devenu un
            # service séparé) ; ft.Clipboard() existe déjà en 0.85.x, donc
            # compatible avec les deux versions installées en prod.
            await ft.Clipboard().set(text or "")
            status_left.value = f"Copié : {(text or '')[:60]}"
            page.update()
        _run_task(_do)

    def _liste_delete(index):
        def _on_confirm():
            if 0 <= index < len(liste_entries):
                liste_entries.pop(index)
                _liste_save()
                _liste_render()

        ui_helpers.confirm_dialog(
            page, "Supprimer cette entrée ?", _on_confirm, _KEYPAD_COLORS,
            confirm_label="Supprimer")

    # Créneaux du studio Noël, proposés même vides.
    _LISTE_FIXED_CATS = {"liste-noel.json": [
        "9h30", "10h00", "10h30", "11h00", "11h30", "12h00", "13h30",
        "14h00", "14h30", "15h00", "15h30", "16h00", "16h30"]}

    def _liste_categories():
        fixed = _LISTE_FIXED_CATS.get(
            os.path.basename(_liste_file["path"] or "").lstrip("."), [])
        return list(dict.fromkeys([*fixed, *(
            e.get(_LISTE_GROUP_COLUMN, "").strip() for e in liste_entries
            if e.get(_LISTE_GROUP_COLUMN, "").strip())]))

    _NEW_CATEGORY = "＋ Nouvelle catégorie…"

    def _liste_category_dropdown(value="", width=200, **kwargs):
        """Catégorie : une existante, ou "＋ Nouvelle catégorie…" qui
        demande le nom (retour user : la saisie libre dans la liste
        déroulante ne marchait pas). Valeur : _liste_category_value()."""
        dd = ft.Dropdown(
            label="Catégorie", value=value or None, width=width,
            bgcolor=DARK, color=WHITE, text_size=CONSTANTS.TEXT_SM,
            border_color=GREY, **kwargs)
        dd.data = value or ""

        def _set_options():
            names = _liste_categories()
            if dd.data and dd.data not in names:
                names.append(dd.data)
            dd.options = ([ft.DropdownOption(c) for c in names]
                          + [ft.DropdownOption(_NEW_CATEGORY)])
            dd.value = dd.data or None

        def _picked(e):
            # Un on_select vide arrive quand les options sont remplacées
            # après un ajout (retour user : la 2e tâche perdait la
            # catégorie encore affichée) — ignoré.
            if not dd.value:
                return
            if dd.value != _NEW_CATEGORY:
                dd.data = dd.value
                dd.error_text = None
                if dd is liste_quick_cat_field:
                    _liste_last_cat_save(dd.value)
                page.update()
                return
            dd.value = dd.data or None

            def _named(name):
                name = name[:1].upper() + name[1:]
                if name:
                    dd.data = name
                    dd.error_text = None
                    _set_options()
                    dd.value = name
                    if dd is liste_quick_cat_field:
                        _liste_last_cat_save(name)
                page.update()
            ui_helpers.text_prompt_dialog(
                page, "Nouvelle catégorie", _named, _KEYPAD_COLORS,
                label="Nom")
        dd.on_select = _picked
        dd.refresh = _set_options
        _set_options()
        return dd

    # Dernière catégorie choisie, par fichier de liste (retour user :
    # catégorie obligatoire, la dernière reste sélectionnée d'une
    # session à l'autre jusqu'à ce qu'on en change).
    _LISTE_LAST_CAT_FILE = CONSTANTS.state_file(".liste_last_cat.json")

    def _liste_last_cat_all():
        try:
            with open(_LISTE_LAST_CAT_FILE, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _liste_last_cat_save(category):
        data = _liste_last_cat_all()
        data[os.path.basename(_liste_file["path"])] = category
        try:
            with open(_LISTE_LAST_CAT_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
        except OSError:
            pass

    def _liste_category_value(dd):
        shown = dd.value if dd.value != _NEW_CATEGORY else ""
        category = (dd.data or shown or "").strip()
        return category[:1].upper() + category[1:]   # retour user

    def _liste_group_insert(entry):
        """Nouvelle entrée en tête de son groupe, sinon tout en haut."""
        category = entry.get(_LISTE_GROUP_COLUMN, "").strip()
        position = next(
            (i for i, e in enumerate(liste_entries) if category
             and e.get(_LISTE_GROUP_COLUMN, "").strip() == category), 0)
        liste_entries.insert(position, entry)

    def _liste_edit(index=None):
        is_new = index is None
        columns = _liste_columns()
        current = liste_entries[index] if not is_new else {}
        if (_liste_is_todo_shaped()
                and _LISTE_DETAILS_COLUMN not in columns):
            columns = [*columns, _LISTE_DETAILS_COLUMN]
        text_columns = [c for c in columns
                        if c not in (_LISTE_DONE_COLUMN, _LISTE_GROUP_COLUMN)]
        fields = []
        for col in columns:
            if col == _LISTE_GROUP_COLUMN:
                fields.append(_liste_category_dropdown(
                    current.get(col, "") or liste_quick_cat_field.data,
                    width=520))
                continue
            if col == _LISTE_DONE_COLUMN:
                # Masquée (retour user) : l'état « fait » se coche dans
                # la ligne ; gardée pour conserver sa valeur à l'enregistrement.
                fields.append(ft.Checkbox(
                    label=col, value=_liste_is_done(current), visible=False))
            elif col in _LISTE_ALWAYS_CHOICE:
                fields.append(ft.Dropdown(
                    label=col, value=current.get(col) or None, width=520,
                    bgcolor=DARK, color=WHITE,
                    options=[ft.DropdownOption(v) for v in sorted(
                        _LISTE_CHOICES_EXTRA[col])]))
            elif col == _LISTE_DETAILS_COLUMN:
                fields.append(ft.TextField(
                    label="détails  (- puce,  **gras**,  *italique*)",
                    value=current.get(col, ""), width=520, multiline=True,
                    min_lines=5, max_lines=14, bgcolor=DARK,
                    border=CONSTANTS.input_border(GREY), color=WHITE))
            else:
                fields.append(ft.TextField(
                    label=col, value=current.get(col, ""),
                    autofocus=(col == text_columns[0]), width=520,
                    multiline=(col != text_columns[0]
                               or col == "description"), min_lines=1,
                    max_lines=5, bgcolor=DARK,
                    border=CONSTANTS.input_border(GREY), color=WHITE))

        def _cancel(event):
            dlg.open = False
            page.update()

        def _confirm(event):
            for f in fields:
                if (isinstance(f, ft.Dropdown) and not (
                        is_new and "heure" in columns)
                        and not _liste_category_value(f)):
                    f.error_text = "Requise"
                    page.update()
                    return
            first_field = fields[columns.index(text_columns[0])]
            first = (first_field.value or "").strip()
            if not first:
                first_field.error_text = "Requis"
                page.update()
                return
            entry = {}
            for col, f in zip(columns, fields):
                entry[col] = (str(f.value) if isinstance(f, ft.Checkbox)
                             else _liste_category_value(f)
                             if isinstance(f, ft.Dropdown)
                             else (f.value or "").strip())
            _liste_autofill(entry, is_new)
            if is_new:
                _liste_group_insert(entry)
            else:
                liste_entries[index] = entry
            _liste_save()
            dlg.open = False
            page.update()
            _liste_render()

        # ENTER valide (retour user) ; le 1er champ n'est jamais multiligne.
        fields[columns.index(text_columns[0])].on_submit = _confirm

        dlg = _dialog(
            title=ft.Text("Ajouter une entrée" if is_new else "Modifier",
                         size=CONSTANTS.TEXT_SM, color=WHITE),
            # Sans scroll : une Column défilante prenait toute la
            # hauteur de l'écran (retour user).
            content=ft.Column(fields, spacing=10, tight=True),
            actions=[_dlg_btn("Annuler", "cancel", on_click=_cancel),
                     _dlg_btn("Enregistrer", "primary", on_click=_confirm)],
        )
        ui_helpers.show_dialog(page, dlg)
        _run_task(_focus_dialog_field,
                 fields[columns.index(text_columns[0])])

    def _liste_is_todo_shaped():
        return set(_liste_columns()) <= {*_LISTE_DEFAULT_COLUMNS,
                                         _LISTE_GROUP_COLUMN,
                                         _LISTE_DETAILS_COLUMN}

    # Barre d'ajout unique pour toutes les listes (retour user : la todo
    # avait une barre, la liste de prix un bouton « + ») : un champ par
    # colonne texte, catégorie en tête si la liste en a. ENTRÉE ajoute.
    # Reconstruite seulement quand les colonnes changent (sinon le texte
    # en cours de saisie serait perdu à chaque rendu).
    liste_quick = {"columns": None, "fields": {}}
    liste_quick_cat_field = _liste_category_dropdown()

    # Rempli d'office à l'ajout, donc absent de la barre (retour user).
    _LISTE_QUICK_DEFAULTS = {"participe": "A contacter"}

    def _liste_text_columns():
        return [c for c in _liste_columns()
                if c not in (_LISTE_DONE_COLUMN, _LISTE_GROUP_COLUMN,
                             _LISTE_DETAILS_COLUMN, *_LISTE_QUICK_DEFAULTS)]

    def _liste_quick_add(event=None):
        fields = liste_quick["fields"]
        values = {c: (f.value or "").strip() for c, f in fields.items()}
        first = next(iter(fields), None)
        if first is None or not values[first]:
            return
        columns = _liste_columns()
        entry = {c: _LISTE_QUICK_DEFAULTS.get(c, "") for c in columns}
        entry.update(values)
        if _LISTE_DONE_COLUMN in columns:
            entry[_LISTE_DONE_COLUMN] = "False"
        has_cat = _LISTE_GROUP_COLUMN in columns
        if has_cat:
            entry[_LISTE_GROUP_COLUMN] = _liste_category_value(
                liste_quick_cat_field)
        _liste_autofill(entry, True)
        category = entry.get(_LISTE_GROUP_COLUMN, "")
        if has_cat and not category:
            liste_quick_cat_field.error_text = "Requise"
            page.update()
            return
        # Catégorie en premier ; ne pas laisser le "" par défaut de
        # `entry` l'écraser (retour user : 2e tâche hors catégorie).
        if has_cat:
            entry = {_LISTE_GROUP_COLUMN: category,
                     **{k: v for k, v in entry.items()
                        if k != _LISTE_GROUP_COLUMN}}
        _liste_group_insert(entry)
        _liste_save()
        for f in fields.values():
            f.value = ""
        _caisse_ticket.clear()
        liste_caisse_lines.value = ""
        _liste_render()
        _run_task(fields[first].focus)

    # Caisse : recherche d'article (export de la caisse) → ligne
    # "N× article à X € = Y €" + total. Tirages : palier par format.
    try:
        with open(os.path.join(_APP_DIR, "Data", "caisse_articles.json"),
                  encoding="utf-8") as fh:
            _caisse_articles = {a["nom"]: a["prix"] for a in json.load(fh)}
    except (OSError, ValueError):
        _caisse_articles = {}
    _caisse_ticket = []  # [nom, quantité]

    def _caisse_lines():
        counts = {}
        for nom, qty in _caisse_ticket:
            fmt = CONSTANTS.PRICE_ALIASES.get(nom.lower(), nom.lower())
            counts[fmt] = counts.get(fmt, 0) + qty
        lines, total = [], 0.0
        for nom, qty in _caisse_ticket:
            fmt = CONSTANTS.PRICE_ALIASES.get(nom.lower(), nom.lower())
            unit = CONSTANTS.unit_price(nom.lower(), counts[fmt])
            if unit is None:
                unit = _caisse_articles.get(nom, 0.0)
            total += unit * qty
            lines.append(f"{qty}× {nom} à {unit:.2f} € = {unit * qty:.2f} €"
                         .replace(".", ","))
        return lines, total

    def _caisse_norm(text):
        # "10 x 15" = "10X15" : sans espaces ni casse (comme la webapp).
        return re.sub(r"\s+", "", text or "").lower()

    def _caisse_qty():
        try:
            return max(1, int(liste_caisse_qty.value or 1))
        except ValueError:
            return 1

    def _caisse_step(delta):
        liste_caisse_qty.value = str(max(1, _caisse_qty() + delta))
        liste_caisse_qty.update()

    def _caisse_pick(nom):
        _caisse_sel["nom"] = nom
        liste_caisse_article.value = nom
        liste_caisse_sugg.controls.clear()
        liste_caisse_sugg.visible = False
        liste_caisse_qty.value = "1"
        page.update()
        _run_task(liste_caisse_qty.focus)

    def _caisse_search(e=None):
        # Le plus proche d'abord : exact, puis "commence par", puis
        # "contient" (comme la webapp).
        _caisse_sel["nom"] = None
        q = _caisse_norm(liste_caisse_article.value)
        found = sorted(
            (n for n in _caisse_articles if q and q in _caisse_norm(n)),
            key=lambda n: (_caisse_norm(n) != q,
                           not _caisse_norm(n).startswith(q)))[:30]
        liste_caisse_sugg.controls = [
            ft.Container(
                ft.Text(f"{n} — {_caisse_articles[n]:.2f} €"
                        .replace(".", ","), color=WHITE,
                        size=CONSTANTS.TEXT_SM),
                padding=ft.Padding(10, 6, 10, 6), border_radius=8,
                bgcolor=ft.Colors.with_opacity(
                    0.18, SURFACE_ACCENT["liste"]),
                ink=True, data=n, on_click=lambda e: _caisse_pick(
                    e.control.data))
            for n in found]
        liste_caisse_sugg.height = min(240, 38 * len(found))
        liste_caisse_sugg.visible = bool(found)
        liste_caisse_sugg.update()

    def _caisse_submit(e=None):
        # Entrée dans la recherche : 1re proposition.
        if liste_caisse_sugg.controls:
            _caisse_pick(liste_caisse_sugg.controls[0].data)

    def _caisse_add(e=None):
        nom = _caisse_sel["nom"] or next(
            (n for n in _caisse_articles if _caisse_norm(n)
             == _caisse_norm(liste_caisse_article.value)), None)
        qty = _caisse_qty()
        if nom not in _caisse_articles:
            return
        _caisse_sel["nom"] = None
        _caisse_ticket.append([nom, qty])
        lines, total = _caisse_lines()
        fields = liste_quick["fields"]
        if "description" in fields:
            fields["description"].value = "\n".join(lines)
        liste_caisse_lines.value = "\n".join(lines)
        if "total" in fields:
            fields["total"].value = f"{total:.2f}".replace(".", ",")
        liste_caisse_article.value = ""
        liste_caisse_qty.value = "1"
        liste_caisse_sugg.controls.clear()
        liste_caisse_sugg.visible = False
        page.update()
        _run_task(liste_caisse_article.focus)

    _caisse_sel = {"nom": None}
    liste_caisse_article = ft.TextField(
        hint_text="Article", dense=True, bgcolor=DARK, color=WHITE,
        text_size=CONSTANTS.TEXT_SM, expand=2,
        border=CONSTANTS.input_border(GREY),
        prefix_icon=ft.Icons.SEARCH, on_change=_caisse_search,
        on_submit=_caisse_submit)
    liste_caisse_sugg = ft.ListView(spacing=4, visible=False)
    liste_caisse_lines = ft.Text("", color=WHITE, size=CONSTANTS.TEXT_SM)
    liste_caisse_qty = ft.TextField(
        value="1", width=60, dense=True, bgcolor=DARK, color=WHITE,
        text_size=CONSTANTS.TEXT_SM, on_submit=_caisse_add,
        text_align=ft.TextAlign.CENTER,
        keyboard_type=ft.KeyboardType.NUMBER)

    def _liste_quick_build():
        # Heure remplie à l'ajout (caisse) : pas de champ (retour user).
        text_columns = [c for c in _liste_text_columns() if c != "heure"]
        if liste_quick["columns"] == text_columns:
            return
        liste_quick["columns"] = text_columns
        _caisse_ticket.clear()
        is_todo = _liste_is_todo_shaped()
        liste_quick["fields"] = {
            col: ft.Dropdown(
                hint_text=col.capitalize(), dense=True, bgcolor=DARK,
                color=WHITE, width=150,
                options=[ft.DropdownOption(v) for v in sorted(
                    _LISTE_CHOICES_EXTRA[col])])
            if col in _LISTE_ALWAYS_CHOICE else ft.TextField(
                hint_text=("Nouvelle tâche…" if is_todo and i == 0
                           else col.capitalize()),
                on_submit=_liste_quick_add, bgcolor=DARK,
                # Description sur plusieurs lignes (retour user) ;
                # ✓ valide, Entrée y fait un retour à la ligne.
                multiline=col == "description", min_lines=1, max_lines=4,
                border=CONSTANTS.input_border(BLUE if i == 0 else GREY),
                color=WHITE, text_size=CONSTANTS.TEXT_SM,
                content_padding=ft.Padding(8, 2, 8, 2),
                prefix_icon=ft.Icons.ADD if i == 0 else None,
                expand=(_liste_flex(col) if col == "description"
                        else 2 if i == 0 else 1))
            for i, col in enumerate(text_columns)}
        liste_quick_add_row.content = ft.Row(
            [liste_quick_cat_field, *liste_quick["fields"].values(),
             ft.IconButton(ft.Icons.CHECK, icon_color=GREEN,
                           tooltip="Ajouter",
                           on_click=_liste_quick_add)],  # retour user
            spacing=6)
        # Caisse : catégorie = jour, remplie toute seule (retour user).
        # Liste sans colonne catégorie (Cours photo) : ni champ ni
        # obligation (retour user).
        liste_quick_cat_field.visible = (
            _LISTE_GROUP_COLUMN in _liste_columns()
            and os.path.basename(_liste_file["path"] or "").lstrip(".")
            != "liste-caisse.json")
        if os.path.basename(_liste_file["path"] or "").lstrip(".") == (
                "liste-caisse.json") and _caisse_articles:
            liste_quick_add_row.content = ft.Column([
                ft.Row([liste_caisse_article,
                        ft.IconButton(ft.Icons.REMOVE, icon_color=WHITE,
                                      tooltip="Moins",
                                      on_click=lambda e: _caisse_step(-1)),
                        liste_caisse_qty,
                        ft.IconButton(ft.Icons.ADD, icon_color=WHITE,
                                      tooltip="Plus",
                                      on_click=lambda e: _caisse_step(1)),
                        ft.Button("Ajouter", icon=ft.Icons.ADD,
                                  on_click=_caisse_add)], spacing=6),
                liste_caisse_sugg,
                liste_caisse_lines,
                liste_quick_add_row.content], spacing=6)
            # Description = lignes du ticket, plus de saisie à la main.
            if "description" in liste_quick["fields"]:
                liste_quick["fields"]["description"].visible = False

    # Zone d'ajout à part des catégories : carte teintée, trait à
    # gauche, plus d'air autour (retour user).
    liste_quick_add_row = ft.Container(
        padding=ft.Padding(12, 12, 8, 12),
        margin=ft.Margin(8, 4, 8, 12), border_radius=8,
        bgcolor=ft.Colors.with_opacity(0.10, SURFACE_ACCENT["liste"]),
        border=ft.Border(left=ft.BorderSide(4, SURFACE_ACCENT["liste"])))

    def _liste_toggle_done(index, value):
        if 0 <= index < len(liste_entries):
            liste_entries[index][_LISTE_DONE_COLUMN] = str(value)
            _liste_save()
            _liste_render()

    # Ordre arc-en-ciel : les couleurs se suivent (retour user).
    # Bleu d'abord (couleur du Hub), voisines bien distinctes, rouge
    # en dernier : trop agressif en premier (retour user).
    _LISTE_CATEGORY_COLORS = [
        CONSTANTS.COLOR_BLUE, CONSTANTS.COLOR_YELLOW,
        CONSTANTS.COLOR_VIOLET, CONSTANTS.COLOR_MINT,
        CONSTANTS.COLOR_ORANGE, CONSTANTS.COLOR_BLUE_DARK,
        CONSTANTS.COLOR_YELLOW_GREEN, CONSTANTS.COLOR_PINK,
        CONSTANTS.COLOR_GREEN, CONSTANTS.COLOR_RED]


    # Tiroirs de catégories ouverts, par (fichier, catégorie) : fermés
    # par défaut (retour user, comme la webapp).
    _liste_open = set()

    _liste_anim = {"key": None}

    _liste_boxes, _liste_chevs, _liste_items = {}, {}, {}

    _liste_gen = [0]

    def _thaw(c):
        """Flet 1.0 gèle un contrôle redessiné avec la même `key` (et tout
        ce qu'on y ajoute) : plus aucune modif possible (« Frozen controls
        cannot be updated », tiroirs muets — retour user). On dégèle avant
        de toucher. ponytail: attribut privé de Flet, à revoir si ça
        change."""
        stack = [c]
        while stack:
            c = stack.pop()
            if not isinstance(c, ft.BaseControl):
                continue
            c.__dict__.pop("_frozen", None)
            stack.append(getattr(c, "content", None))
            kids = getattr(c, "controls", None)
            if isinstance(kids, list):
                stack += kids

    def _turn(chev, angle):
        if chev is not None:
            try:
                _thaw(chev)
                chev.rotate = ft.Rotate(angle)
            except RuntimeError:   # ponytail: chevron figé, tiroir OK
                pass

    def _liste_unfold(key):
        """Ouvre un tiroir sur place, sans redessiner toute la liste
        (retour user : les temps d'arrêt faisaient « chargement »)."""
        box = _liste_boxes.get(key)
        if box is None:
            return
        _liste_open.add(key)
        _thaw(box)
        choices = _liste_choices()
        fresh = [ft.Container(_liste_row(i, e, choices))
                 for i, e in _liste_items.get(key, [])]
        _turn(_liste_chevs.get(key), math.pi / 2)
        box.content.controls[:] = fresh
        # Pas de fondu sur des rangées neuves : Flutter perd la 2e mise
        # à jour et elles restaient invisibles (retour user). Le tiroir
        # s'ouvre déjà en douceur (animate_size).
        page.update()
        if len(fresh) >= 6:
            # Gros tiroir : on amène son titre en haut pour le parcourir.
            page.run_task(liste_list_view.scroll_to,
                          scroll_key=f"lg:{_liste_gen[0]}:{key[1]}",
                          duration=450,
                          curve=ft.AnimationCurve.EASE_IN_OUT)

    def _liste_fold(key):
        """Replie un tiroir en animant ; renvoie la durée totale."""
        box = _liste_boxes.get(key)
        _liste_open.discard(key)
        _turn(_liste_chevs.get(key), 0)
        if box is None:
            return 0
        _thaw(box)
        rows = box.content.controls
        for k, c in enumerate(reversed(rows)):
            d = ft.Animation(CONSTANTS.cascade_ms(k, out=True), ft.AnimationCurve.EASE_IN)
            try:   # ponytail: rangée gelée par Flet = repli sans fondu
                _thaw(c)
                c.animate_opacity = c.animate_offset = d
                c.opacity, c.offset = 0, ft.Offset(0, -0.3)
            except RuntimeError:
                pass
        page.update()
        fade = 0.16 + 0.03 * min(len(rows), 8)
        gone = list(rows)

        def _shrink():
            time.sleep(fade)
            if box.content.controls == gone:   # pas rouvert entre-temps
                box.content.controls.clear()
                page.update()
        threading.Thread(target=_shrink, daemon=True).start()
        return fade

    def _liste_group_title(category, entry, first, drawer=False):
        key = (_liste_file["path"], category)

        def _pick(e):
            # Clic sur un titre : la prochaine tâche ira dans ce groupe.
            if _liste_is_todo_shaped():
                liste_quick_cat_field.data = category
                liste_quick_cat_field.value = category
            if drawer:
                try:
                    _drawer_toggle()
                except Exception:
                    # ponytail: tiroir figé par Flet = liste redessinée
                    # entière, plus jamais bloquée (retour user).
                    _liste_render()
                return
            page.update()

        def _drawer_toggle():
            # ponytail: liste redessinée à chaque clic. Les mises à jour
            # sur place se perdaient (Flet « frozen ») et bloquaient les
            # tiroirs (retour user). Un seul tiroir ouvert à la fois.
            was_open = key in _liste_open
            for k in [k for k in _liste_open if k[0] == key[0]]:
                _liste_open.discard(k)
            if not was_open:
                _liste_open.add(key)
                _liste_anim["key"] = key   # cascade des lignes au rendu
            _liste_anim["turn"] = key      # flèche qui tourne
            _liste_render()
        # En-tête plein et texte foncé, lignes neutres (retour user : le
        # fond teinté terne partout était moche).
        # Saturé à 100 % jugé trop criard (retour user) : couleur pastel
        # de la palette, texte noir ou blanc selon le contraste.
        # Pastel plein jugé criard (retour user) : fond teinté foncé +
        # trait plein en bas, texte dans la couleur, comme les onglets.
        fg = _liste_row_color(entry)
        head_bg = (ui_helpers.mix(fg, ACTIVE_BASE, 0.2) if fg.startswith("#")
                   else ft.Colors.with_opacity(0.18, fg))
        head_txt = (ui_helpers.mix(fg, "#FFFFFF", 0.55)
                    if fg.startswith("#") else fg)
        label = ft.Text(category.upper(),
                        size=CONSTANTS.TEXT_SM + 5, color=head_txt,
                        weight=ft.FontWeight.W_600,
                        text_align=ft.TextAlign.CENTER)
        # Chevron qui tourne (0,4 s) au lieu de changer d'icône (retour
        # user) : part de l'ancien angle, _liste_render() le fait tourner.
        is_open = key in _liste_open
        turning = _liste_anim.get("turn") == key
        chevron = ft.Icon(
            ft.Icons.CHEVRON_RIGHT, color=head_txt,
            rotate=ft.Rotate((not is_open if turning else is_open)
                             * math.pi / 2),
            animate_rotation=ft.Animation(
                300, ft.AnimationCurve.EASE_IN_OUT))
        _liste_chevs[key] = chevron
        if turning:
            _liste_anim["chev"] = (chevron, is_open)
        # Corbeille de la catégorie : ses lignes vont dans la corbeille
        # de la liste, restaurables (retour user).
        bin_btn = ft.IconButton(
            ft.Icons.DELETE_OUTLINE, icon_color=head_txt, icon_size=18,
            width=28, height=28, padding=0, tooltip="Supprimer la catégorie",
            on_click=lambda e: _liste_delete_category(category))
        title = ft.Container(
            ft.Row([chevron if drawer else ft.Container(width=28),
                    ft.Container(label, expand=True,
                                 alignment=ft.Alignment(0, 0)),
                    bin_btn]),
            alignment=ft.Alignment(0, 0),
            bgcolor=head_bg, ink=True,
            border_radius=ft.BorderRadius(6, 6, 0, 0),
            border=ft.Border(bottom=ft.BorderSide(2, fg)),
            on_click=_pick if drawer or _liste_is_todo_shaped() else None,
            padding=ft.Padding(10, 8, 10, 8), margin=ft.Margin(0, 10, 0, 2))
        # Glisser un titre déplace tout le groupe (retour user).
        return _liste_drop_target(ft.Column([ft.Container(), ft.Draggable(
            group="liste_row", data=("groupe", category), content=title)],
            spacing=2, tight=True), first)

    def _liste_delete_category(category):
        rows = [r for r in liste_entries
                if r.get("catégorie", "") == category]
        dlg = None

        def _close(e=None):
            dlg.open = False
            page.update()

        def _ok(e):
            liste_entries[:] = [r for r in liste_entries
                                if r.get("catégorie", "") != category]
            _liste_save()
            _close()
            _liste_render()
            _log_to_terminal(f"[Liste] {category} : {len(rows)} ligne(s) "
                             "dans la corbeille", ORANGE)
        dlg = _dialog(
            title=ft.Text(f"Supprimer {category} ({len(rows)} lignes) ?",
                          size=CONSTANTS.TEXT_SM, color=WHITE),
            actions=[_dlg_btn("Annuler", "cancel", on_click=_close),
                     _dlg_btn("Supprimer", color=RED, on_click=_ok)])
        ui_helpers.show_dialog(page, dlg)

    def _liste_head_color(entry):
        # Pastel un peu plus saturé, pas à fond (retour user).
        base = _liste_row_color(entry)
        if not base.startswith("#"):
            return base
        r, g, b = (int(base[i:i + 2], 16) / 255 for i in (1, 3, 5))
        h, l, sat = colorsys.rgb_to_hls(r, g, b)
        r, g, b = colorsys.hls_to_rgb(h, min(l * 1.04, 0.85),
                                      sat + (1 - sat) * 0.5)
        return "#%02X%02X%02X" % tuple(round(c * 255) for c in (r, g, b))

    def _liste_fg(bg):
        if not bg.startswith("#"):
            return WHITE

        def lin(c):
            c /= 255
            return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
        r, g, b = (lin(int(bg[i:i + 2], 16)) for i in (1, 3, 5))
        lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
        # Contraste WCAG : noir si meilleur que blanc.
        return "#000000" if (lum + 0.05) / 0.05 > 1.05 / (lum + 0.05) \
            else "#FFFFFF"

    def _liste_row_color(entry):
        # Couleur par ordre d'apparition de la catégorie : distinctes
        # jusqu'à len(_LISTE_CATEGORY_COLORS) catégories (retour user).
        category = str(entry.get("catégorie", "")).strip()
        if not category:
            return GREY
        categories = list(dict.fromkeys(
            str(e.get("catégorie", "")).strip() for e in liste_entries
            if str(e.get("catégorie", "")).strip()))
        color = _LISTE_CATEGORY_COLORS[
            categories.index(category) % len(_LISTE_CATEGORY_COLORS)]
        return color

    # Choix pas encore présents dans les données (sélection Notion).
    _LISTE_CHOICES_EXTRA = {"participe": {"Oui", "Viendra", "Non",
                                          "A contacter"},
                            "paiement": {"Bancontact", "Liquide"},
                            "panneau": {"Oui", "Non"}}
    _LISTE_ALWAYS_CHOICE = ("paiement",)

    def _liste_choices():
        # Colonne à peu de valeurs répétées (ex. « participe ») : clic =
        # menu de ces valeurs, comme une sélection Notion (retour user).
        skip = (_LISTE_GROUP_COLUMN, _LISTE_DONE_COLUMN,
                _LISTE_DETAILS_COLUMN)
        out = {}
        for col in _liste_columns():
            vals = sorted(({str(e.get(col, "")).strip()
                            for e in liste_entries}
                           | _LISTE_CHOICES_EXTRA.get(col, set())) - {""})
            if col in _LISTE_ALWAYS_CHOICE or (
                    col not in skip and 1 < len(vals) <= 6
                    and len(liste_entries) >= 2 * len(vals)):
                out[col] = vals
        return out

    def _liste_set_choice(index, col, value):
        liste_entries[index][col] = value
        _liste_save()
        _liste_render()
        page.update()

    def _liste_row(index, entry, choices=None):
        columns = _liste_columns()
        choices = _liste_choices() if choices is None else choices
        done = _liste_is_done(entry)
        # Hors todo : colonnes centrées et séparées par un trait (retour
        # user : article et prix se confondaient).
        centered = not _liste_is_todo_shaped()
        cells = []
        done_group = None
        for col in columns:
            if col == _LISTE_GROUP_COLUMN:
                continue   # affichée en titre de groupe (_liste_render)
            if col == _LISTE_DONE_COLUMN:
                # Case à cocher (agrandie), placée en tête de ligne.
                # Libellé « Fait » retiré (retour user : gris sur gris,
                # illisible) — la case suffit.
                done_group = ft.Row([
                    ft.Checkbox(
                        value=done, active_color=GREEN, scale=1.3,
                        on_change=lambda e, i=index: _liste_toggle_done(
                            i, e.control.value)),
                ], spacing=6, tight=True,
                   vertical_alignment=ft.CrossAxisAlignment.CENTER)
                continue
            value = entry.get(col, "")
            if col == _LISTE_DETAILS_COLUMN:
                if not str(value).strip():
                    # Pas de détails : la tâche prend toute la largeur
                    # (retour user : texte tronqué pour une colonne vide).
                    continue
                cells.append(ft.Container(
                    content=ft.Markdown(
                        value, selectable=True, soft_line_break=True,
                        extension_set=ft.MarkdownExtensionSet.GITHUB_FLAVORED,
                        opacity=0.5 if done else 1) if value else None,
                    expand=2, padding=ft.Padding(10, 8, 6, 8)))
                continue
            if cells and centered:
                cells.append(ft.Container(
                    width=1, height=24, bgcolor=LIGHT_GREY, opacity=0.4))
            if col in choices:
                cells.append(ft.Container(expand=True, content=ft.PopupMenuButton(
                    content=ft.Container(
                        ft.Text(value or "—", size=CONSTANTS.TEXT_SM + 2,
                                color=WHITE, weight=ft.FontWeight.W_600,
                                text_align=ft.TextAlign.CENTER),
                        alignment=ft.Alignment(0, 0),
                        padding=ft.Padding(10, 8, 6, 8), border_radius=6,
                        border=ft.Border.all(
                            1.5, _liste_row_color(entry)
                            if entry.get("catégorie")
                            else SURFACE_ACCENT["liste"])),
                    tooltip=col,
                    items=[ft.PopupMenuItem(
                        content=ft.Text(v), on_click=lambda e, i=index,
                        c=col, v=v: _liste_set_choice(i, c, v))
                        for v in choices[col]])))
                continue
            cells.append(ft.Container(
                content=ft.Text(
                    value or "—", size=CONSTANTS.TEXT_SM + 2,
                    # LIGHT_GREY et non GREY : la ligne barrait le texte,
                    # mais GREY sur le fond GREY de la ligne le rendait
                    # invisible — ne restait visible que le trait (retour
                    # user : "je vois juste des tirets").
                    color=LIGHT_GREY if done else WHITE,
                    max_lines=None if col == "description" else 2,
                    text_align=(ft.TextAlign.CENTER if centered
                                else ft.TextAlign.LEFT),
                    overflow=ft.TextOverflow.ELLIPSIS,
                    style=ft.TextStyle(
                        decoration=ft.TextDecoration.LINE_THROUGH)
                    if done else None),
                tooltip=f"Copier {col} : {value}", expand=_liste_flex(col),
                ink=True,
                alignment=ft.Alignment(0, 0) if centered else None,
                # Marge intérieure portée par la cellule (pas la ligne) :
                # le survol couvre toute la hauteur de la ligne (retour user).
                padding=ft.Padding(10, 8, 6, 8), border_radius=6,
                on_click=lambda e, t=value: _liste_copy(t)))
        # Case à gauche, comme Hub mobile (retour user : harmoniser).
        row_controls = ([ft.Container(done_group, padding=ft.Padding(
            8, 0, 0, 0))] if done_group is not None else []) + cells
        row_controls.append(
            # BLUE : en GREY, l'icône disparaissait sur le fond GREY.
            ft.IconButton(ft.Icons.EDIT_OUTLINED, icon_size=CONSTANTS.ICON_SM,
                         icon_color=BLUE, tooltip="Modifier", on_click=lambda e, i=index: _liste_edit(i)))
        # Trait à hauteur fixe : un VerticalDivider s'étire à l'infini
        # dans le bloc animé du tiroir et la ligne disparaît.
        row_controls.append(ft.Container(width=1, height=24, bgcolor=GREY))
        row_controls.append(
            ft.IconButton(ft.Icons.DELETE_OUTLINE, icon_size=CONSTANTS.ICON_SM,
                         icon_color=RED, on_click=lambda e, i=index: _liste_delete(i)))
        # Teinte légère de la catégorie : titre et lignes = un groupe.
        row_fg = _liste_row_color(entry)
        row_bg = (ui_helpers.mix(row_fg, GREY, 0.10)
                  if row_fg.startswith("#") else GREY)
        row_box = ft.Container(
            content=ft.Row(row_controls, spacing=8,
                           vertical_alignment=ft.CrossAxisAlignment.CENTER),
            padding=ft.Padding(0, 0, 4, 0), bgcolor=row_bg,
            border_radius=6)
        # Glisser-déposer pour réordonner, avec un trait au-dessus de la
        # ligne survolée (retour user, même principe que les Tâches).
        return _liste_drop_target(
            ft.Column([ft.Container(), ft.Draggable(group="liste_row", data=index,
                                          content=row_box)],
                      spacing=2, tight=True), index)

    def _liste_drop_target(column, before):
        marker = ft.Container(height=3, border_radius=2, opacity=0,
                              bgcolor=SURFACE_ACCENT["liste"])
        column.controls[0] = marker

        def _mark(on):
            marker.opacity = 1 if on else 0
            marker.update()

        def _accept(e):
            _mark(False)
            if e.src is None:
                return
            _liste_move(e.src.data, before)

        return ft.DragTarget(group="liste_row", content=column,
                             on_will_accept=lambda e: _mark(True),
                             on_leave=lambda e: _mark(False),
                             on_accept=_accept)

    def _liste_move(src, before):
        """Déplace l'entrée `src` juste avant l'indice `before` (None = fin)."""
        if isinstance(src, (tuple, list)):
            cat = src[1]

            def _in(e):
                return str(e.get(_LISTE_GROUP_COLUMN, "")).strip() == cat
            block = [e for e in liste_entries if _in(e)]
            rest = [e for e in liste_entries if not _in(e)]
            end = len(liste_entries) if before is None else before
            at = sum(1 for e in liste_entries[:end] if not _in(e))
            liste_entries[:] = rest[:at] + block + rest[at:]
            _liste_save()
            _liste_render()
            return
        if not 0 <= src < len(liste_entries) or src == before:
            return
        # Posée dans un autre groupe : la ligne en prend la catégorie.
        if (before is not None and 0 <= before < len(liste_entries)
                and _LISTE_GROUP_COLUMN in liste_entries[src]):
            liste_entries[src][_LISTE_GROUP_COLUMN] = (
                liste_entries[before].get(_LISTE_GROUP_COLUMN, ""))
        entry = liste_entries.pop(src)
        if before is None:
            liste_entries.append(entry)
        else:
            liste_entries.insert(before - (before > src), entry)
        _liste_save()
        _liste_render()

    def _liste_flex(col):
        # Description = moitié de la largeur (retour user) : son poids
        # égale la somme des autres colonnes affichées.
        if col != "description":
            return True
        return max(1, sum(c not in (_LISTE_DONE_COLUMN, _LISTE_GROUP_COLUMN,
                                    _LISTE_DETAILS_COLUMN, col)
                          for c in _liste_columns()))

    def _liste_header():
        # "Fait" et les icônes sont maintenant regroupées à droite dans
        # chaque ligne (cf. _liste_row) — plus besoin d'un en-tête dédié
        # pour cette colonne.
        columns = [c for c in _liste_columns()
                   if c not in (_LISTE_DONE_COLUMN, _LISTE_GROUP_COLUMN)
                   and (c != _LISTE_DETAILS_COLUMN or any(
                       str(e.get(c, "")).strip() for e in liste_entries))]
        centered = not _liste_is_todo_shaped()
        cells = []
        for col in columns:
            if cells and centered:
                cells.append(ft.Container(width=1))
            cells.append(ft.Container(
                content=ft.Text(col.upper(), size=CONSTANTS.TEXT_SM,
                                color=WHITE, weight=ft.FontWeight.W_600),
                alignment=ft.Alignment(0, 0) if centered else None,
                expand=2 if col == _LISTE_DETAILS_COLUMN
                else _liste_flex(col)))
        # Même largeur que les icônes Modifier | Supprimer des lignes.
        cells.append(ft.Container(width=105))
        return ft.Row(cells, spacing=8)

    liste_header_row = ft.Container(content=_liste_header(),
                                    padding=ft.Padding(10, 0, 10, 4))
    liste_list_view = ft.ListView(expand=True, spacing=4, padding=8)
    liste_path_text = ft.Text(os.path.basename(_liste_file["path"]),
                              size=CONSTANTS.TEXT_SM, color=WHITE,
                              no_wrap=True)
    liste_search = {"value": ""}

    def _liste_matches_search(entry, query):
        return any(query in str(v).lower() for v in entry.values())

    def _liste_set_search(value):
        liste_search["value"] = (value or "").strip().lower()
        _liste_render()

    def _liste_clear_search(event=None):
        liste_search_field.value = ""
        liste_search["value"] = ""
        _liste_render()

    async def _select_all_liste_search():
        # Même principe que _select_all_files_path : focus() est
        # async-only en Flet 0.85, la sélection ne prend qu'après.
        await liste_search_field.focus()
        liste_search_field.selection = ft.TextSelection(
            base_offset=0, extent_offset=len(liste_search_field.value or ""))
        liste_search_field.update()

    def _on_liste_search_focus(event=None):
        # Texte précédent sélectionné au clic : on tape directement la
        # recherche suivante sans effacer à la main (retour user).
        _focus_search("liste_search")(event)
        _run_task(_select_all_liste_search)

    liste_search_field = ft.TextField(
        hint_text="Rechercher…",
        on_change=lambda e: _liste_set_search(e.control.value),
        on_submit=_liste_clear_search,
        height=45, bgcolor=DARK,
        border=CONSTANTS.input_border(SURFACE_ACCENT["liste"]),
        color=WHITE, text_size=CONSTANTS.TEXT_SM,
        content_padding=ft.Padding(8, 2, 8, 2),
        prefix_icon=ft.Icons.SEARCH, expand=True,
        on_focus=_on_liste_search_focus, on_blur=_blur_search,
    )
    liste_search_close_btn = ft.IconButton(
        ft.Icons.CLOSE, **SQUARE_BTN, icon_size=CONSTANTS.ICON_SM,
        icon_color=LIGHT_GREY, tooltip="Effacer la recherche",
        on_click=_liste_clear_search)
    liste_search_row = ft.Row(
        [liste_search_field, liste_search_close_btn], spacing=4,
        expand=True, vertical_alignment=ft.CrossAxisAlignment.CENTER)

    def _liste_render():
        with _liste_lock:
            _liste_render_locked()

    def _liste_render_locked():
        _liste_quick_build()
        liste_header_row.content = _liste_header()
        liste_header_row.visible = bool(liste_entries)
        # Autre .json ouvert : ni todo ni tarifs → bouton retour.
        other = _liste_mode_key() is None
        liste_back_to_todo_btn.visible = other
        liste_trash_btn.visible = bool(_sync_name(_liste_file["path"]))
        liste_mode_dd.value = _liste_mode_key()
        _liste_chips_render()
        known = _liste_categories()
        # Changement de liste : reprendre la catégorie mémorisée de CETTE
        # liste (retour user : un prix ajouté dans "Noël" des tâches).
        switched = liste_quick.get("path") != _liste_file["path"]
        liste_quick["path"] = _liste_file["path"]
        if switched or liste_quick_cat_field.data not in known:
            last = _liste_last_cat_all().get(
                os.path.basename(_liste_file["path"]), "")
            liste_quick_cat_field.data = (
                last if last in known else (known[0] if known else ""))
        liste_quick_cat_field.refresh()
        liste_list_view.controls.clear()
        query = liste_search["value"]
        rows = ([(i, e) for i, e in enumerate(liste_entries)
                 if _liste_matches_search(e, query)] if query
                else list(enumerate(liste_entries)))
        if not liste_entries:
            error = _liste_load_error["msg"]
            liste_list_view.controls.append(error and ft.Text(
                error, size=CONSTANTS.TEXT_SM, color=RED) or _empty_state(
                ft.Icons.CHECKLIST_ROUNDED, "Liste vide", PINK))
        elif not rows:
            liste_list_view.controls.append(_empty_state(
                ft.Icons.SEARCH_OFF, "Aucun résultat", PINK))
        else:
            last_group = None
            choices = _liste_choices()
            # Tiroirs seulement s'il y a plusieurs catégories, hors
            # recherche (les résultats restent visibles).
            drawer = not query and len({str(e.get(
                _LISTE_GROUP_COLUMN, "")).strip() for _, e in rows}) > 1
            fresh = []
            _liste_gen[0] += 1
            _liste_boxes.clear()
            _liste_chevs.clear()
            _liste_items.clear()
            box = None
            for i, e in rows:
                group = str(e.get(_LISTE_GROUP_COLUMN, "")).strip()
                key = (_liste_file["path"], group)
                if group and group != last_group:
                    title = _liste_group_title(group, e, i, drawer)
                    # Clé neuve à chaque rendu : même clé = Flet gèle le
                    # nouvel en-tête et ignore toute modif (tiroirs muets,
                    # retour user).
                    title.key = f"lg:{_liste_gen[0]}:{group}"
                    liste_list_view.controls.append(title)
                    box = None
                    if drawer:
                        # Tiroir = un bloc à taille animée : il s'ouvre
                        # et se ferme d'un seul mouvement fluide, sans
                        # pousser les catégories ligne par ligne.
                        box = ft.Container(
                            ft.Column(spacing=4),
                            clip_behavior=ft.ClipBehavior.HARD_EDGE,
                            animate_size=ft.Animation(
                                320, ft.AnimationCurve.EASE_OUT))
                        _liste_boxes[key] = box
                        _liste_items[key] = []
                        liste_list_view.controls.append(box)
                last_group = group
                if drawer and group:
                    _liste_items[key].append((i, e))
                if drawer and group and key not in _liste_open:
                    continue
                row = _liste_row(i, e, choices)
                if key == _liste_anim["key"]:
                    # Lignes en cascade pendant que le tiroir s'ouvre.
                    row = ft.Container(
                        row, opacity=0, offset=ft.Offset(0, -0.3),
                        animate_opacity=ft.Animation(
                            CONSTANTS.cascade_ms(len(fresh)),
                            ft.AnimationCurve.EASE_OUT),
                        animate_offset=ft.Animation(
                            CONSTANTS.cascade_ms(len(fresh)),
                            ft.AnimationCurve.EASE_OUT))
                    fresh.append(row)
                    continue
                (box.content.controls if box is not None
                 else liste_list_view.controls).append(row)
            liste_list_view.controls.append(_liste_drop_target(
                ft.Column([ft.Container(), ft.Container(height=40)], spacing=0,
                          tight=True), None))
        # Flet 1.0 plante si une liste mélange contrôles avec et sans
        # key : chaque élément reçoit donc une key (titres = scroll_to).
        for n, c in enumerate(liste_list_view.controls):
            if c.key is None:
                # Clé propre à ce rendu : « lv3 » réutilisé d'un rendu à
                # l'autre = Flet gelait le tiroir neuf et ignorait ses
                # lignes (tiroirs vides, retour user).
                c.key = "lv%d:%d" % (_liste_gen[0], n)
        liste_path_text.value = os.path.basename(_liste_file["path"])
        page.update()
        chev = _liste_anim.pop("chev", None)
        _liste_anim["turn"] = None
        fresh = locals().get("fresh", []) if _liste_anim["key"] else []
        chev_key = _liste_anim["key"]
        _liste_anim["key"] = None
        if not (chev or fresh):
            return

        box = _liste_boxes.get(chev_key) if fresh else None

        async def _play():
            # Deux mises à jour seulement (fluide même sur grosse liste) :
            # le tiroir grandit d'un coup animé, puis les lignes
            # apparaissent en cascade (durées étagées).
            await asyncio.sleep(0.03)
            if chev:
                _turn(chev[0], chev[1] * math.pi / 2)
            if box is not None:
                # L'espace s'ouvre d'abord, les lignes arrivent ensuite
                # (retour user). Hauteur estimée puis libérée.
                # Écart réel avec le rendu du tiroir vide, sinon Flutter
                # fusionne et la taille saute sans s'animer.
                await asyncio.sleep(0.12)
                box.content.controls.extend(fresh)
            page.update()
            await asyncio.sleep(0.06 if box is not None else 0.05)
            for c in fresh:
                c.opacity, c.offset = 1, ft.Offset(0, 0)
            if fresh:
                page.update()

        page.run_task(_play)

    def _liste_reload(event=None):
        _liste_load()
        _liste_render()

    _LISTE_TODO_PATH = _liste_file["path"]

    def _liste_todo_entries():
        if _liste_file["path"] == _LISTE_TODO_PATH:
            return liste_entries
        try:
            with open(_LISTE_TODO_PATH, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return []

    def _liste_has_task(row):
        # Même intitulé déjà présent (quelle que soit la colonne notée à
        # l'époque) -> pas de doublon (retour user).
        prefix = f"{row['demande']} — "
        return any(str(e.get("tâche", "")).startswith(prefix)
                   for e in _liste_todo_entries() if isinstance(e, dict))

    def _liste_add_task(row, btn=None):
        if _liste_has_task(row):
            if btn is not None:
                btn.content, btn.disabled = "Déjà dans la Liste", True
                page.update()
            return
        # Tâche du Kanban -> todo list du jour (retour user) : intitulé +
        # colonne Kanban, toujours dans la todo list même si un autre
        # .json est ouvert dans Liste.
        text = f"{row['demande']} — {row['etat']}"
        entry = {"tâche": text, _LISTE_DONE_COLUMN: "False"}
        if _liste_file["path"] == _LISTE_TODO_PATH:
            liste_entries.insert(0, entry)
            _liste_save()
            _liste_render()
        else:
            path = _LISTE_TODO_PATH
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, ValueError):
                data = []
            _backup_file(path)
            with open(path, "w", encoding="utf-8") as f:
                json.dump([entry] + data, f, ensure_ascii=False, indent=2)
            _sync_push_bg(path)
        kanban_status.value = f"Ajouté à la Liste : {row['demande']}"
        _log_to_terminal(f"Ajouté à la Liste : {text}", GREEN)
        if btn is not None:
            # Retour visuel dans la fiche (retour user).
            btn.content = "Ajouté ✓"
            btn.disabled = True
        page.update()

    def _liste_back_to_todo(event=None):
        _liste_file["path"] = _LISTE_TODO_PATH
        liste_search_field.value = ""
        liste_search["value"] = ""
        _liste_reload()

    _PRIX_PATH = CONSTANTS.state_file(".prix.json")

    def _liste_open_prix(event=None):
        # Partagée via le Pi (hub_sync, synchro dans _liste_load).
        if not os.path.exists(_PRIX_PATH):
            shutil.copyfile(os.path.join(os.path.dirname(
                os.path.abspath(__file__)), "Data", "prix.json"), _PRIX_PATH)
        _liste_file["path"] = _PRIX_PATH
        liste_search_field.value = ""
        liste_search["value"] = ""
        _liste_reload()

    # Menu de toutes les listes (retour user) : À faire, Tarifs, puis
    # les listes partagées via le Pi (index « listes » : nom + titre).
    _LISTES_INDEX = CONSTANTS.state_file(".listes.json")
    _listes = {"rows": _load_json(_LISTES_INDEX, [])}

    def _liste_extra_path(nom):
        return CONSTANTS.state_file(f".liste-{nom}.json")

    def _liste_mode_options():
        liste_mode_dd.options = [
            ft.dropdown.Option("todo", "À faire"),
            ft.dropdown.Option("prix", "Impression"),
            *[ft.dropdown.Option(r["nom"], r["titre"])
              for r in _listes["rows"]]]
        _liste_chips_render()

    def _liste_mode_key():
        path = _liste_file["path"]
        if path == _LISTE_TODO_PATH:
            return "todo"
        if path == _PRIX_PATH:
            return "prix"
        for r in _listes["rows"]:
            if path == _liste_extra_path(r["nom"]):
                return r["nom"]
        return None

    def _liste_mode_select(e):
        key = liste_mode_dd.value
        if key == "todo":
            _liste_back_to_todo()
        elif key == "prix":
            _liste_open_prix()
        elif key:
            _liste_file["path"] = _liste_extra_path(key)
            liste_search_field.value = ""
            liste_search["value"] = ""
            _liste_reload()

    liste_mode_dd = ft.Dropdown(
        value="todo", width=200, dense=True, bgcolor=DARK, color=WHITE,
        border_color=SURFACE_ACCENT["liste"],
        text_style=ft.TextStyle(color=WHITE, size=CONSTANTS.TEXT_SM),
        on_select=_liste_mode_select, visible=False)

    # Pastilles des listes à la place du menu (retour user) : tout est
    # visible d'un coup, clic = ouvrir, glisser = réordonner (mémorisé).
    _LISTES_ORDER = CONSTANTS.state_file(".listes_order.json")
    _chips_order = {"keys": _load_json(_LISTES_ORDER, [])}
    liste_chips_row = ft.Row(spacing=6, scroll=ft.ScrollMode.AUTO)
    liste_list_box = ft.Container(content=liste_list_view, expand=True)

    def _liste_chips_keys():
        keys = [o.key for o in liste_mode_dd.options or []]
        known = [k for k in _chips_order["keys"] if k in keys]
        return known + [k for k in keys if k not in known]

    def _liste_chip_move(src, before):
        keys = _liste_chips_keys()
        if src == before or src not in keys:
            return
        keys.remove(src)
        keys.insert(keys.index(before), src)
        _chips_order["keys"] = keys
        _save_json(_LISTES_ORDER, keys)
        _liste_chips_render()
        page.update()

    def _liste_chip_pick(key):
        # Changement de liste : les lignes repartent d'un cran plus haut
        # et redescendent en fondu, comme un tiroir (retour user).
        # Trois temps séparés : sinon Flutter fusionne les mises à jour
        # et rien ne s'anime (retour user).
        box = liste_list_box
        anim = ft.Animation(180, ft.AnimationCurve.EASE_IN)
        box.animate_opacity = box.animate_offset = anim
        box.opacity, box.offset = 0, ft.Offset(0, -0.04)
        box.update()

        def _swap():
            time.sleep(0.19)
            liste_mode_dd.value = key
            _liste_mode_select(None)
            time.sleep(0.03)
            box.animate_opacity = box.animate_offset = ft.Animation(
                300, ft.AnimationCurve.EASE_OUT)
            box.opacity, box.offset = 1, ft.Offset(0, 0)
            box.update()
        threading.Thread(target=_swap, daemon=True).start()

    def _liste_chips_render():
        labels = {o.key: o.text for o in liste_mode_dd.options or []}
        current = _liste_mode_key()
        chips = []
        for i, key in enumerate(_liste_chips_keys()):
            color = _LISTE_CATEGORY_COLORS[i % len(_LISTE_CATEGORY_COLORS)]
            on = key == current
            chip = ft.Container(
                ft.Text(labels[key], size=CONSTANTS.TEXT_SM,
                        color=(ui_helpers.mix(color, "#FFFFFF", 0.45) if on
                               else color),
                        weight=ft.FontWeight.W_700 if on else None),
                padding=ft.Padding(12, 6, 12, 6), border_radius=10,
                border=(ft.Border.all(1, ft.Colors.with_opacity(0.6, color))
                        if on else None),
                shadow=(ft.BoxShadow(blur_radius=10, color=ft.Colors
                                     .with_opacity(0.35, color))
                        if on else None),
                # Actif : teinte plus soutenue, sans contour (retour user).
                bgcolor=(ui_helpers.mix(color, ACTIVE_BASE, 0.25) if on
                         else ft.Colors.with_opacity(0.10, color)),
                ink=True, on_click=lambda e, k=key: _liste_chip_pick(k),
                animate=ft.Animation(200, ft.AnimationCurve.EASE_OUT))
            chips.append(ft.DragTarget(
                group="liste_chip",
                content=ft.Draggable(group="liste_chip", data=key,
                                     content=chip),
                on_accept=lambda e, k=key: e.src is not None
                and _liste_chip_move(e.src.data, k)))
        liste_chips_row.controls = chips

    def _listes_refresh():
        try:
            rows = hub_sync.get("listes", timeout=5)
        except Exception:
            return
        if isinstance(rows, list) and rows != _listes["rows"]:
            _listes["rows"] = rows
            _save_json(_LISTES_INDEX, rows)
            _liste_mode_options()
            liste_mode_dd.value = _liste_mode_key()
            page.update()
    _liste_mode_options()
    threading.Thread(target=_listes_refresh, daemon=True).start()

    def _liste_show_trash(e=None):
        try:
            trash = hub_sync.get(
                _sync_name(_liste_file["path"]) + "_corbeille",
                timeout=5) or []
        except Exception as exc:
            _log_to_terminal(f"[Liste] Corbeille injoignable : {exc}", ORANGE)
            return
        trash.sort(key=lambda t: -t["deleted_at"])
        items = ft.ListView(spacing=4, height=460, width=560)
        dlg = None

        def _restore(t):
            _liste_group_insert(dict(t["row"]))
            _liste_save()
            _liste_render()
            trash.remove(t)
            _fill()
            items.update()

        def _fill():
            items.controls = [
                ft.Container(ft.Row([
                    ft.Column([
                        ft.Text(" · ".join(
                            str(v) for v in t["row"].values()
                            if v not in ("", "True", "False"))[:160],
                                color=WHITE, size=CONSTANTS.TEXT_SM,
                                no_wrap=False),
                        ft.Text(datetime.datetime.fromtimestamp(
                            t["deleted_at"]).strftime("%d/%m/%Y %H:%M"),
                            size=11, color=LIGHT_GREY),
                    ], spacing=2, expand=True),
                    _dlg_btn("Restaurer", color=SURFACE_ACCENT["liste"],
                             on_click=lambda e, t=t: _restore(t)),
                ]), padding=8, border_radius=8, bgcolor=BACKGROUND)
                for t in trash]

        _fill()
        dlg = _dialog(
            title=ft.Text("Corbeille de la liste", size=CONSTANTS.TEXT_SM,
                          color=WHITE),
            content=items,
            actions=[_dlg_btn("Fermer", "cancel",
                              on_click=lambda e: (setattr(dlg, "open", False),
                                                  page.update()))])
        ui_helpers.show_dialog(page, dlg)

    liste_trash_btn = ft.IconButton(
        ft.Icons.DELETE_OUTLINE, **SQUARE_BTN,
        icon_color=SURFACE_ACCENT["liste"], icon_size=CONSTANTS.ICON_SM,
        tooltip="Corbeille", on_click=_liste_show_trash)
    liste_back_to_todo_btn = ft.IconButton(
        ft.Icons.CHECKLIST, icon_color=GREEN, icon_size=CONSTANTS.ICON_SM,
        **SQUARE_BTN,
        tooltip="Revenir à la todo list", visible=False,
        on_click=_liste_back_to_todo)

    def _liste_open_path(path):
        # Sélectionner un .json dans Fichiers l'ouvre ici — pas de bouton
        # "Ouvrir" séparé (retour user : le FilePicker faisait doublon).
        _liste_file["path"] = path
        liste_search_field.value = ""
        liste_search["value"] = ""
        _liste_reload()
        _select_surface("liste")

    liste_surface = ft.Column([
        ft.Container(
            # Recherche d'abord (extensible), nom puis les boutons tout à
            # droite (retour user — même agencement que Tâches, pour
            # réduire à 2 barres l'interface avant la liste elle-même).
            content=ft.Row([
                _surface_title("Liste", "liste"),
                ft.Container(expand=True),
                liste_path_text,
                liste_back_to_todo_btn,
                liste_mode_dd,
                liste_trash_btn,
                ft.IconButton(ft.Icons.REFRESH, **SQUARE_BTN,
                             icon_color=SURFACE_ACCENT["liste"],
                             icon_size=CONSTANTS.ICON_SM,
                             tooltip="Recharger depuis le disque",
                             on_click=_liste_reload),
            ], spacing=8),
            height=TOOLBAR_H, padding=ft.Padding(12, 0, 12, 0),
            alignment=ft.Alignment(-1, 0), bgcolor=BACKGROUND),
        ft.Divider(height=1, color=GREY),
        # Recherche sur la ligne des onglets, à droite (retour user :
        # collée au titre, elle s'y fondait).
        ft.Container(
            ft.Row([ft.Container(liste_chips_row, expand=3),
                    ft.Container(liste_search_row, expand=1)],
                   spacing=12,
                   vertical_alignment=ft.CrossAxisAlignment.CENTER),
            padding=ft.Padding(8, 10, 12, 2)),
        liste_quick_add_row,
        liste_header_row,
        liste_list_box,
    ], expand=True, spacing=0)
    _liste_load()
    _liste_render()

    # → Data/hub_actus.py
    _o = hub_actus.build(SimpleNamespace(**{**globals(), **locals()}))
    _actus_refresh = _o["_actus_refresh"]
    _actus_show = _o["_actus_show"]
    actus_state = _o["actus_state"]
    actus_list_view = _o["actus_list_view"]
    actus_surface = _o["actus_surface"]

    # → Data/hub_mails.py (briefing, mails, « commande prête »)
    _mails = hub_mails.build(SimpleNamespace(**{**globals(), **locals()}))
    # → Data/hub_kanban.py
    _o = hub_kanban.build(SimpleNamespace(**{**globals(), **locals()}, late__agenda_rebuild=lambda *a, **k: _agenda_rebuild(*a, **k), late__select_surface=lambda *a, **k: _select_surface(*a, **k), late__log_to_terminal=lambda *a, **k: _log_to_terminal(*a, **k)))
    _kanban_busy = _o["_kanban_busy"]
    _kanban_change_property = _o["_kanban_change_property"]
    _kanban_deadline_field = _o["_kanban_deadline_field"]
    _kanban_extract_page_content = _o["_kanban_extract_page_content"]
    _kanban_new_task = _o["_kanban_new_task"]
    _kanban_notion_to_plain = _o["_kanban_notion_to_plain"]
    _kanban_open_details = _o["_kanban_open_details"]
    _kanban_plain_to_notion = _o["_kanban_plain_to_notion"]
    _kanban_refresh = _o["_kanban_refresh"]
    _sync_label = _o["_sync_label"]
    agenda_sync_veil = _o["agenda_sync_veil"]
    kanban_state = _o["kanban_state"]
    kanban_columns = _o["kanban_columns"]
    kanban_status = _o["kanban_status"]
    kanban_surface = _o["kanban_surface"]

    # → Data/hub_agenda.py
    _o = hub_agenda.build(SimpleNamespace(**{**globals(), **locals()}))
    _agenda_rebuild = _o["_agenda_rebuild"]
    _agenda_refresh = _o["_agenda_refresh"]
    agenda_state = _o["agenda_state"]
    agenda_grid = _o["agenda_grid"]
    agenda_surface = _o["agenda_surface"]

    # ─── Surfaces encore à construire (placeholders structurés) ──────────

    surface_content = {
        "files": files_surface,
        "liste": liste_surface,
        "ia":    ia_surface,
        "actus": actus_surface,
        "kanban": kanban_surface,
        "agenda": agenda_surface,
        "briefing": _mails["briefing_surface"],
    }
    # Barre colorée en haut de chaque onglet, comme Terminal / Bloc-notes
    # (retour user : même look partout).
    surface_content = {
        k: ft.Column([ft.Container(height=6, bgcolor=SURFACE_ACCENT[k]), v],
                     expand=True, spacing=0)
        for k, v in surface_content.items()}
    center = ft.Container(content=surface_content["files"], expand=True,
                          bgcolor=DARK)

    # ═════════════════════════════════════════════════════════════════════
    #  Rail gauche — onglets verticaux pleine hauteur (icône + texte vertical),
    #  bande colorée (BLUE) sur l'onglet actif, comme la maquette.
    # ═════════════════════════════════════════════════════════════════════
    rail_tabs = {}

    async def _focus_active_surface(terminal=False):
        # Le focus doit être là où on va vraisemblablement taper en premier,
        # sans clic préalable : dernière ligne du Bloc-notes, champ de l'IA,
        # ou Terminal s'il est déployé (prioritaire sur tout, quel que soit
        # l'onglet actif). Pas la recherche en Fichiers : lui donner le
        # focus à chaque navigation suspendait les raccourcis clavier de la
        # grille (_kb_suspend via search_field.on_focus) tant qu'on n'avait
        # pas cliqué ailleurs — la grille doit rester utilisable au clavier
        # tout de suite après une navigation (retour user). La recherche ne
        # prend le focus que si on clique dessus.
        # Petit délai : sans lui, .focus() peut partir avant que le client
        # ait fini de monter le contrôle qu'on vient d'afficher/échanger
        # (page.update() n'attend pas le rendu) — la cause la plus probable
        # d'un focus qui "marche parfois, parfois pas".
        try:
            await asyncio.sleep(0.08)
            # Terminal seulement quand on l'appelle soi-même (retour user).
            if terminal and terminal_panel.visible:
                await terminal_input.focus()
                return
            if notes_panel.visible:
                end = len(notes_field.value or "")
                notes_field.selection = ft.TextSelection(
                    base_offset=end, extent_offset=end)
                notes_field.update()
                await notes_field.focus()
                return
            if state["surface"] == "ia":
                await ai_input_field.focus()
        except Exception:
            pass

    _CASCADE_SKIP = {"Text", "IconButton", "Button", "TextButton",
                     "Icon", "OutlinedButton", "FilledButton",
                     "CupertinoSlidingSegmentedButton", "Divider",
                     "VerticalDivider", "Chip", "Dropdown", "TextField"}

    def _biggest_list(ctl):
        """Règle générale : la liste défilante la plus longue."""
        scroll, other = [], []

        def walk(c, depth):
            if c is None or depth > 14 or getattr(c, "visible",
                                                  True) is False:
                return
            kids = getattr(c, "controls", None)
            if isinstance(kids, list):
                if type(c).__name__ in ("ListView", "GridView"):
                    scroll.append(kids)
                elif len(kids) > 1 and sum(
                        type(k).__name__ in _CASCADE_SKIP
                        for k in kids) * 2 < len(kids):
                    other.append(kids)
                for k in kids:
                    walk(k, depth + 1)
            walk(getattr(c, "content", None), depth + 1)
        walk(ctl, 0)
        pool = [k for k in scroll if len(k) > 1] or other
        return max(pool, key=len, default=None) or []

    def _flat(ctls):
        """Déplie les rangées (ResponsiveRow, colonnes de tuiles) pour
        animer chaque tuile, pas le bloc entier (retour user)."""
        out = []
        for c in ctls:
            kids = getattr(c, "controls", None)
            if (type(c).__name__ in ("ResponsiveRow", "Column", "Row")
                    and isinstance(kids, list) and len(kids) > 1):
                out += _flat(kids)
            else:
                out.append(c)
        return out

    def _cascade_target(key):
        """Éléments à animer, dans l'ordre d'apparition, par onglet."""
        if key == "files":
            return [*tools_nav_row.controls, *launcher_row.controls,
                    *(files_grid if files_grid.visible
                      else files_list).controls]
        if key == "kanban":
            # Toutes les colonnes ensemble, carte par carte (rang par
            # rang), pas seulement « Terminé ».
            cols = [lv.controls for lv in kanban_columns.values()]
            return [c for rank in itertools.zip_longest(*cols)
                    for c in rank if c is not None]
        if key == "agenda":
            if not agenda_state["events"]:
                return []   # chargement : cascade quand ça arrive
            # Cases du calendrier (avec leurs tuiles), pas l'en-tête.
            return [cell for row in agenda_grid.controls[1:]
                    for cell in getattr(row, "controls", [])]
        if key == "briefing":
            return _flat(_mails["briefing_view"].controls)
        if key == "liste":
            return (list(liste_chips_row.controls)
                    + list(liste_list_view.controls))
        if key == "actus":
            return actus_list_view.controls
        if key == "ia":
            return ia_cascade()
        return _biggest_list(center.content)

    def _cascade_hide(controls, limit=40, start=None):
        """1re moitié : éléments cachés au-dessus de leur place, SANS
        mise à jour (l'appelant la fait, en même temps que le reste,
        sinon on voit tout puis tout disparaît — retour user)."""
        items = []
        for c in (controls or [])[:limit]:
            _thaw(c)
            # DragTarget & co n'ont pas d'offset : on anime leur contenu.
            while c is not None and not hasattr(c, "offset"):
                c = getattr(c, "content", None)
            if c is not None:
                items.append(c)
        instant = ft.Animation(0)
        for c in items:
            # Pas de None : Flet perdait alors la 2e mise à jour et la
            # liste restait invisible.
            c.animate_opacity = c.animate_offset = instant
            c.opacity, c.offset = 0, start or ft.Offset(0, -0.15)
        return items

    async def _cascade_show(items, delay=0.05, slow=1.0, head=0, also=()):
        """2e moitié, dans la boucle Flet (jamais un thread : l'ordre
        de réapparaître pouvait se perdre) : apparition étagée. L'opacité
        monte avec le mouvement (EASE_IN), pas avant (retour user).
        head : les n premiers (boutons) d'abord, très vite, puis le
        reste (fichiers) — retour user."""
        await asyncio.sleep(delay)
        if head:
            for k, c in enumerate(items[:head]):
                c.animate_opacity = c.animate_offset = ft.Animation(
                    120 + 15 * k, ft.AnimationCurve.EASE_OUT)
                c.opacity, c.offset = 1, ft.Offset(0, 0)
            try:
                page.update()
            except Exception:
                pass
            await asyncio.sleep(0.25)
            items = items[head:]
        for k, c in enumerate(items):
            # Lent (IA) : pas de plafond au 10e, sinon la fin de la
            # colonne arrive d'un bloc (retour user).
            ms = (CONSTANTS.cascade_ms(k) if slow == 1.0
                  else int(380 + 60 * k))
            c.animate_opacity = ft.Animation(ms,
                                             ft.AnimationCurve.EASE_IN)
            c.animate_offset = ft.Animation(ms,
                                            ft.AnimationCurve.EASE_OUT)
            c.opacity, c.offset = 1, ft.Offset(0, 0)
        try:
            page.update()
        except Exception:
            pass
        await _cascade_settle(list(items) + list(also), slow)

    async def _cascade_settle(items, slow):
        """Filet : une mise à jour perdue laissait tout à opacité 0,
        écran vide mais survolable (retour user). Une fois l'anim finie,
        on renvoie un état visible. ponytail: 0.999 car Flet n'envoie que
        ce qui change (1 → 1 ne part pas)."""
        await asyncio.sleep(
            0.8 if slow == 1.0 else min(0.9, 0.4 + 0.05 * len(items)))
        for c in items:
            try:
                _thaw(c)
                c.animate_opacity = ft.Animation(0)
                c.opacity = 0.999 if c.opacity != 0.999 else 1
                c.offset = ft.Offset(0, 0)
            except Exception:
                pass
        try:
            page.update()
        except Exception:
            pass

    def _files_head():
        return len(tools_nav_row.controls) + len(launcher_row.controls)

    def _cascade_in(controls, start=None, head=0, unveil=None):
        """Cache puis fait apparaître (contenu arrivé après coup).
        unveil : conteneurs voilés pendant le rendu, remis à 1 dans la
        même mise à jour que le masquage — sinon flash (retour user)."""
        items = _cascade_hide(controls, start=start)
        for v in (unveil or []):
            v.animate_opacity = ft.Animation(0)
            v.opacity = 1
        page.update()
        # Contrôles tout neufs : Flutter doit les avoir montés, sinon la
        # 2e mise à jour est perdue et ils restent invisibles.
        _run_task(_cascade_show, items, 0.3, 1.0, head, unveil or ())

    def _unveil(v):
        if v.opacity == 0:
            v.opacity = 1
            page.update()

    _mails["cascade"] = _cascade_in
    _mails["flat"] = _flat
    _mails["shown"] = lambda: state.get("surface") == "briefing"
    actus_state["cascade"] = lambda: (
        state.get("surface") == "actus"
        and _cascade_in(actus_list_view.controls,
                        unveil=[actus_list_view])
        or _unveil(actus_list_view))
    agenda_state["cascade"] = lambda: (
        _cascade_in(_cascade_target("agenda"))
        if state.get("surface") == "agenda" else page.update())

    def _select_surface(key):
        ft.context.disable_auto_update()
        if key == "pictor" and WebView is None:
            _open_pictor()   # Hub pas recompilé : fenêtre à part
            return
        # Fondu d'entrée : nouvelle surface posée à opacité 0 sans
        # animation, puis remontée à 1 en 200 ms (une seule couche, pas
        # de double rendu comme un AnimatedSwitcher).
        fade = state.get("surface") != key
        state["surface"] = key
        _pictor_place(key == "pictor")
        if key != "pictor":
            center.content = surface_content[key]
        if fade and key != "pictor":
            try:
                # IA : boutons étroits, glissement latéral plus ample
                # et plus lent pour qu'il se voie (retour user).
                ia = key == "ia"
                items = _cascade_hide(_cascade_target(key), start=(
                    ft.Offset(-0.35, 0) if ia else None))
            except Exception:   # animation seulement, jamais bloquant
                items = []
            center.animate_opacity = center.animate_offset = (
                ft.Animation(0))
            center.opacity, center.offset = 0, ft.Offset(0, 0.02)
            try:
                center.update()
            except Exception:   # pas encore monté
                pass


            async def _fade_in():
                # Mise à jour séparée, sinon Flutter fusionne et rien ne
                # s'anime (retour user).
                await asyncio.sleep(0.04)
                center.animate_opacity = center.animate_offset = (
                    ft.Animation(220, ft.AnimationCurve.EASE_OUT))
                center.opacity, center.offset = 1, ft.Offset(0, 0)
                await _cascade_show(
                    items, 0, 1.6 if key == "ia" else 1.0,
                    _files_head() if key == "files" else 0)
            _run_task(_fade_in)
        if key == "actus" and not actus_state["fetched"]:
            # Premier passage : cache affiché tout de suite, flux
            # rafraîchis en fond.
            actus_state["fetched"] = True
            if actus_state["items"]:
                _actus_show(actus_state["items"][0])
            _actus_refresh()
        if key == "agenda" and not agenda_state["events"]:
            _agenda_refresh()
        if key == "briefing":
            _mails["briefing_refresh"]()
        # Kanban : plus de rechargement auto à chaque passage sur l'onglet
        # (retour user, coût des appels) — le cache local suffit à
        # l'affichage, l'actualisation se fait via le bouton dédié.
        for k in rail_tabs:
            _rail_style(k, k == key)
        _configure_size_control()
        page.update()
        if key == "ia":
            _run_task(_ai_update_and_scroll)
        _run_task(_focus_active_surface)

    # Pièce jointe d'un mail enregistrée → dossier ouvert dans Fichiers.
    _mails["open_folder"] = lambda path: (_select_surface("files"),
                                          _navigate(path))
    # Briefing : une actu s'ouvre en grand dans Actus, une tâche passe à
    # l'état suivant d'un clic (comme Hub mobile).

    def _briefing_news(link):
        item = next((it for it in actus_state["items"]
                     if it["link"] == link), None)
        if item is None or not any(k == "actus" for k, *_ in SURFACES):
            webbrowser.open(link)
            return
        _select_surface("actus")
        _actus_show(item)
    _mails.update(
        open_news=_briefing_news,
        kanban_rows=lambda: kanban_state["rows"],
        set_etat=lambda row, etat: _kanban_change_property(
            row, "Etat", "etat", etat),
        set_prevenu=lambda row: _kanban_change_property(
            row, "Prévenir ?", "prevenu", "Prévenu"),
        open_task=_kanban_open_details,
        new_task=lambda prefill: _kanban_new_task(prefill=prefill))

    def _rail_style(key, active):
        tab, accent = rail_tabs[key], SURFACE_ACCENT.get(key, BLUE)
        # « Actif discret » + barre colorée ; inactifs neutres (retour
        # user).
        tab["bar"].bgcolor = accent if active else ft.Colors.TRANSPARENT
        tab["container"].bgcolor = (ui_helpers.mix(accent, ACTIVE_BASE, 0.25)
                                    if active else None)
        tab["container"].border = (
            ft.Border.all(1, ft.Colors.with_opacity(0.6, accent))
            if active else None)
        tab["container"].shadow = (ft.BoxShadow(
            blur_radius=10, color=ft.Colors.with_opacity(0.35, accent))
            if active else None)
        tab["icon"].color = accent if active else LIGHT_GREY
        tab["label"].color = (ui_helpers.mix(accent, "#FFFFFF", 0.45)
                              if active else LIGHT_GREY)
        tab["label"].weight = (ft.FontWeight.W_700 if active
                               else ft.FontWeight.NORMAL)

    def _rail_tab(key, label, icon):
        is_active = key == "files"
        icon_ctrl = ft.Icon(icon, size=CONSTANTS.ICON_SM,
                            color=DARK if is_active else WHITE)
        # Texte plus petit et marges autour du bouton : 7 onglets tiennent
        # sans être à l'étroit sur l'écran du MacBook (retour user).
        label_ctrl = ft.Text(label, size=11,
                             color=DARK if is_active else WHITE, no_wrap=True,
                             weight=ft.FontWeight.W_700 if is_active
                             else ft.FontWeight.NORMAL)
        # Onglet actif : barre de couleur à gauche + fond teinté (retour
        # user, comme les catégories du menu Actions).
        bar = ft.Container(width=4, border_radius=2,
                           margin=ft.Margin.symmetric(vertical=10),
                           animate=ft.Animation(200, ft.AnimationCurve.EASE_OUT))
        tab = ft.Container(
            # RotatedBox : vraie hauteur du texte, même écart partout.
            content=ft.Row([bar, ft.Column([
                icon_ctrl,
                ft.RotatedBox(quarter_turns=3, content=label_ctrl),
            ], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=8,
               alignment=ft.MainAxisAlignment.CENTER, expand=True)],
               spacing=0),
            animate=ft.Animation(200, ft.AnimationCurve.EASE_OUT),
            # Toute la hauteur, partagée à parts égales (retour user).
            expand=1, alignment=ft.Alignment.CENTER,
            margin=ft.Margin.symmetric(horizontal=8, vertical=4),
            border_radius=10,
            ink=True, on_click=lambda e, k=key: _select_surface(k),
        )
        rail_tabs[key] = {"container": tab, "icon": icon_ctrl,
                          "label": label_ctrl, "bar": bar}
        _rail_style(key, is_active)
        if key == "kanban":
            drop = _files_drop(tab, lambda ps: _task_selected(ps))
        elif key == "ia":
            drop = _files_drop(
                tab, lambda ps: ajouter_ia_btn.on_click(None))
        else:
            return tab
        # DragTarget ignore expand : Container autour.
        return ft.Container(drop, expand=1)

    # PictorSomni : onglet caché, montré par le code Konami.
    pictor_tab = ft.Container(
        ft.Column([ft.Container(
            height=1, margin=ft.Margin.symmetric(horizontal=16),
            bgcolor=ft.Colors.with_opacity(0.2, WHITE)),
            _rail_tab("pictor", "PictorSomni", ft.Icons.AUTO_AWESOME)],
            spacing=0),
        expand=1, visible=os.path.exists(PICTOR_FLAG))
    pictor_box = ft.Container(bgcolor=DARK, top=0, bottom=0, visible=False)

    def _pictor_place(on):
        """Page gardée ouverte mais poussée hors de l'écran quand on
        change d'onglet : sinon elle repartirait du code d'accès."""
        if on and pictor_box.content is None:
            pictor_box.content = WebView(url=PICTOR_URL, expand=True,
                                         bgcolor=DARK)
            pictor_box.visible = True
        pictor_box.left, pictor_box.right = (0, 0) if on else (9999, -9999)
        statusbar.visible = panels_dock.visible = not on

    def _pictor_toggle():
        """Montre ou cache l'onglet ; caché, la page est fermée."""
        show = not pictor_tab.visible
        if show:
            open(PICTOR_FLAG, "w").close()
        else:
            os.remove(PICTOR_FLAG)
            pictor_box.content, pictor_box.visible = None, False
        pictor_tab.visible = show
        # Pas ouvert d'office : créée pendant qu'un dialogue se ferme, la
        # page restait invisible sous Linux.
        _select_surface("files" if state["surface"] == "pictor"
                        else state["surface"])

    left_rail = ft.Container(
        # Séparateurs entre onglets pour bien les distinguer (retour user).
        content=ft.Column(
            [c for i, s_ in enumerate(SURFACES)
             for c in ([ft.Container(height=1, margin=ft.Margin.symmetric(
                                         horizontal=16),
                                     bgcolor=ft.Colors.with_opacity(0.2, WHITE))]
                       if i else []) + [_rail_tab(*s_)]]
            + [pictor_tab],
            spacing=0, expand=True),
        width=60, bgcolor=GREY,
    )

    # ═════════════════════════════════════════════════════════════════════
    #  Rail droit — Actions : apps secondaires de Data/ lancées en sous-
    #  processus avec FOLDER_PATH / SELECTED_FILES (même contrat que
    #  Dashboard.pyw : launch_app). Périmètre = outils cités dans le flux de
    #  travail habituel (client + reportage) ; le reste de apps_list de
    #  Dashboard n'est pas encore repris ici.
    # ═════════════════════════════════════════════════════════════════════
    async def _tool_set_status(msg):
        status_left.value = msg
        page.update()

    async def _tool_refresh(folder, names=None, origin_tab_id=None):
        # `origin_tab_id` = tab_id capturé par l'appelant AVANT de lancer
        # son thread : si l'utilisateur a changé d'onglet pendant que
        # l'opération tournait, ce rafraîchissement différé écraserait
        # silencieusement l'onglet devenu actif avec le dossier d'origine.
        # Rien n'est perdu en sautant : l'onglet d'origine sera rescanné
        # fraîchement à sa prochaine activation (_restore_tab).
        if origin_tab_id is not None and origin_tab_id != state["tab_id"]:
            return
        if folder:
            try:
                _navigate(folder)
            except Exception as exc:
                # Même remarque que _ai_navigate_async : _navigate() gère
                # déjà OSError en interne, ne pas avaler silencieusement
                # une exception différente (retour audit).
                _log_to_terminal(f"[ERREUR] Rafraîchissement : {exc}", RED)
        # "SELECTED_FILES:a.jpg|b.jpg" (cf. _launch_tool/_read_output) :
        # appliqué APRÈS _navigate() (qui vide `selected` en interne) pour
        # resélectionner ce que l'outil a repéré (ex. Fichiers identiques.py)
        # — sinon la ligne n'était que loguée dans le terminal, jamais
        # traduite en sélection (retour user).
        if names is not None:
            selected.clear()
            paths = [os.path.join(folder, name) for name in names if name]
            _select_update(p for p in paths if os.path.isfile(p))
            _update_sel_count()
            _render()

    # Scripts en .py (pas .pyw) qui ouvrent quand même leur propre fenêtre
    # Flet — l'extension seule ne suffit pas à détecter une vraie appli GUI.
    _GUI_TOOLS_PY_EXT = set()

    def _notify_done(name, ok):
        """Bip + notification système quand un outil long se termine."""
        title = os.path.splitext(name)[0].replace('"', "")
        msg = "Terminé" if ok else "Erreur"
        try:
            if sys.platform == "win32":
                import winsound
                winsound.MessageBeep()
            elif sys.platform == "darwin":
                subprocess.Popen(["osascript", "-e",
                                  f'display notification "{msg}" '
                                  f'with title "{title}" sound name "Glass"'])
            else:
                print("\a", end="", flush=True)
                if shutil.which("notify-send"):
                    subprocess.Popen(["notify-send", title, msg])
        except Exception:
            pass

    def _launch_tool(script_name, is_local=False, extra_env=None):
        app_path = os.path.join(_APP_DIR, "Data", script_name)
        if not os.path.exists(app_path):
            _log_to_terminal(f"[ERREUR] Introuvable : {script_name}", RED)
            return
        folder = state["folder"] or ""
        origin_tab_id = state["tab_id"]
        # Comme Dashboard.pyw:8933-8935 : sans ce garde-fou, un script
        # "dossier" reçoit FOLDER_PATH="" et retombe sur le dossier courant
        # du process — il tourne "pour de vrai" sur le mauvais dossier
        # (silencieusement, 0 fichier trouvé) au lieu d'échouer clairement.
        if not is_local and not folder and not (
                extra_env or {}).get("FOLDER_PATH"):
            _log_to_terminal(
                "[ERREUR] Veuillez sélectionner un dossier avant de lancer "
                "cette application", RED)
            return
        picked = list(selected)
        display_name = (script_name[:-4] if script_name.endswith(".pyw")
                        else script_name[:-3])

        # Panneau fermé AVANT tout le reste : le nom de l'action doit
        # apparaître dans le terminal (avec la barre de progression)
        # seulement une fois le panneau retiré, jamais pendant qu'il est
        # encore affiché — et le sous-processus ne démarre qu'ensuite,
        # dans le thread ci-dessous (retour user).
        _close_actions()
        # Épinglé pour toute la durée du subprocess (retour user) : sans ça,
        # un outil silencieux plus de HUB_TERMINAL_AUTOHIDE_DELAY (ex. un
        # batch sans sortie intermédiaire) referme le panneau alors que le
        # traitement tourne encore. On restaure l'épinglage précédent (ex.
        # ouvert manuellement) en cas de succès ; en cas d'erreur, on le
        # laisse ouvert pour que le message reste lisible.
        prev_pinned = _terminal_autohide["pinned"]
        _terminal_autohide["pinned"] = True
        _log_to_terminal(f"▶ Lancement de {display_name}...", BLUE, clear=True)
        # Toast qui reste le temps de l'outil : chaque ligne de sortie
        # (« Image 1/2 »…) le met à jour au lieu d'empiler (retour user).
        _run_task(toasts.busy_start, f"{display_name}…")
        action_progress_bar.visible = True
        page.update()

        def _run():
            env = dict(os.environ)
            env["PYTHONIOENCODING"] = "utf-8"
            env["DATA_PATH"] = os.path.join(_APP_DIR, "Data")
            if is_local:
                env["LAUNCHED_FROM_DASHBOARD"] = "1"
                # Comme Dashboard.pyw:8947-8948 : SOURCE_FILES seulement s'il
                # y a une sélection réelle. Sans ça, une sélection perdue
                # entre le clic et l'exécution (ex. dialogue de confirmation)
                # faisait basculer silencieusement sur `folder` entier —
                # copie récursive de tout Téléchargements au lieu des
                # fichiers choisis (retour user : transfert énorme/très lent
                # au lieu de quelques fichiers).
                if picked:
                    env["SOURCE_FILES"] = "|".join(picked)
            else:
                env["FOLDER_PATH"] = folder
                if picked:
                    env["SELECTED_FILES"] = "|".join(
                        os.path.basename(p) for p in picked)
            if extra_env:
                env.update(extra_env)
            # Hub compilé : FLET_* (FLET_DART_BRIDGE_PORT…) ferait croire
            # à l'outil qu'il est embarqué → "No module named dart_bridge".
            for k in [k for k in env if k.startswith("FLET_")]:
                del env[k]
            if sys.platform == "win32":
                # L'outil lancé a le droit de passer au premier plan
                # (ASFW_ANY), sinon il s'ouvrait derrière Photoshop.
                try:
                    import ctypes
                    ctypes.windll.user32.AllowSetForegroundWindow(-1)
                except Exception:
                    pass
            try:
                proc = subprocess.Popen(
                    [sys.executable, "-u", app_path], env=env,
                    cwd=os.path.join(_APP_DIR, "Data"),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", errors="replace", bufsize=1)
            except Exception as exc:
                _log_to_terminal(f"[ERREUR] {script_name} : {exc}", RED)

                async def _stop_bar():
                    # Lancement raté : la barre tournait à l'infini (audit).
                    action_progress_bar.visible = False
                    await toasts.busy_end()
                    page.update()
                _run_task(_stop_bar)
                return
            # Pour le bouton STOP du terminal (retour user : mauvais
            # réglage repéré en plein batch) — nettoyé dans le finally
            # ci-dessous, y compris si le process plante avant la fin.
            running_proc["proc"] = proc
            running_proc["stopped"] = False
            t_start = time.monotonic()
            # Outil avec sa propre fenêtre Flet (.pyw) : minimiser Hub le
            # temps qu'il tourne, comme Dashboard.pyw:8992-9004/9058-9068.
            is_gui_tool = (app_path.endswith(".pyw")
                          or script_name in _GUI_TOOLS_PY_EXT)

            # Dans la boucle Flet, jamais depuis ce thread (cf. _finish).
            async def _on_started():
                terminal_stop_button.visible = True
                if is_gui_tool:
                    page.window.minimized = True
                page.update()
            _run_task(_on_started)

            # Lecture en temps réel, comme Dashboard.pyw:9314-9348
            # (read_output) : chaque ligne part au terminal au fil de l'eau
            # au lieu d'attendre la fin du process pour un résumé — sinon
            # aucune info avant la fin (et aucune en cas d'erreur muette).
            # Comme Dashboard.pyw:9013-9016/9107-9111 : une ligne
            # "NAVIGATE_TO:<chemin>" est interceptée plutôt que loguée, pour
            # naviguer vers le dossier réellement produit par l'outil (ex.
            # Transfert vers TEMP.py qui crée un sous-dossier daté).
            # "SELECTED_FILES:a.jpg|b.jpg" (même convention Dashboard.pyw:719/
            # 9221-9240) : des outils comme Fichiers identiques.py repèrent des
            # fichiers et attendent qu'ils soient sélectionnés dans la preview
            # après coup — sans cette interception, la ligne n'était que
            # loguée dans le terminal, jamais appliquée (retour user).
            nav_target = {"path": None}
            sel_target = {"names": None}

            def _read_output(pipe, color):
                try:
                    for line in iter(pipe.readline, ""):
                        # Moteur Flutter (Windows) : sortie UTF-16 lue en
                        # UTF-8 -> NUL et carrés dans les toasts, rien à
                        # copier (retour user). On nettoie, et une ligne
                        # sans lettre ni chiffre lisible est ignorée.
                        stripped = line.replace("\x00", "").replace(
                            "\ufffd", "").rstrip()
                        if not any(ch.isalnum() for ch in stripped):
                            continue
                        if stripped.startswith("NAVIGATE_TO:"):
                            nav_target["path"] = stripped[len("NAVIGATE_TO:"):]
                        elif stripped.startswith("SELECTED_FILES:"):
                            sel_target["names"] = stripped[
                                len("SELECTED_FILES:"):].split("|")
                        else:
                            _log_to_terminal(stripped, color)
                except Exception:
                    pass
                finally:
                    pipe.close()

            t_out = threading.Thread(target=_read_output,
                                     args=(proc.stdout, WHITE), daemon=True)
            t_err = threading.Thread(target=_read_output,
                                     args=(proc.stderr, RED), daemon=True)
            t_out.start()
            t_err.start()
            proc.wait()
            t_out.join()
            t_err.join()
            if (not is_gui_tool and not running_proc.get("stopped")
                    and time.monotonic() - t_start > 30):
                _notify_done(script_name, proc.returncode == 0)
            if is_gui_tool:
                async def _restore_window():
                    # Un outil lancé depuis la visionneuse plein écran
                    # (Recadrage manuel/Augmentation IA sur l'image
                    # courante) laisse `viewer_overlay` ouvert pendant tout
                    # le subprocess (Hub est juste minimisé, pas la
                    # visionneuse fermée) — sans ce nettoyage, restaurer la
                    # fenêtre ramenait l'utilisateur dans la visionneuse au
                    # lieu de Hub (retour user). Gardé par `in page.overlay`
                    # : ne touche à rien pour les outils lancés depuis
                    # ailleurs (visionneuse jamais ouverte). Fait ICI, dans
                    # la boucle Flet : retirer l'overlay depuis le thread
                    # pendant que _restore_window/_finish faisaient leur
                    # page.update() désynchronisait le client (RangeError
                    # « 0..1: 2 » au retour d'un recadrage, retour user).
                    if viewer_overlay in page.overlay:
                        _close_viewer()
                    # Même séquence que _delayed_maximize au démarrage :
                    # dé-minimiser et maximiser dans le MÊME update est
                    # parfois ignoré par Windows — Hub revenait en mode
                    # fenêtré au lieu du plein écran après un outil
                    # (retour user). Deux updates séparés par un délai.
                    page.window.minimized = False
                    page.update()
                    await asyncio.sleep(0.2)
                    page.window.maximized = True
                    page.update()
                    await page.window.to_front()

                _run_task(_restore_window)
            running_proc["proc"] = None
            if running_proc["stopped"]:
                _log_to_terminal(f"[ARRÊTÉ] {script_name} interrompu", ORANGE)
                # Comme une erreur : panneau laissé épinglé, l'utilisateur
                # vient de l'arrêter volontairement pour corriger un
                # réglage (retour user) — pas de fermeture auto qui le
                # ferait disparaître avant qu'il ait pu relire le terminal.
            elif proc.returncode != 0:
                _log_to_terminal(
                    f"[ERREUR] {script_name} — code retour {proc.returncode}",
                    RED)
                # Erreur : le panneau reste épinglé (pas de fermeture auto)
                # pour que le message reste lisible (retour user).
            else:
                _log_to_terminal(f"[OK] {script_name} terminé", GREEN)
                _terminal_autohide["pinned"] = prev_pinned
            ok = not running_proc["stopped"] and proc.returncode == 0

            # Tout dans la boucle Flet, après le rafraîchissement : un
            # page.update() depuis ce thread pendant que _tool_refresh
            # reconstruit la liste donnait « RangeError … empty: 0 »
            # (retour user, Renommer séquence).
            async def _finish(path=nav_target["path"] or folder,
                              names=sel_target["names"]):
                await _tool_refresh(path, names, origin_tab_id)
                action_progress_bar.visible = False
                terminal_stop_button.visible = False
                await toasts.busy_end()   # toasts seulement, plus de terminal
                page.update()
            _run_task(_finish)

        threading.Thread(target=_run, daemon=True).start()

    def _detect_series(folder):
        """Série déjà présente (« Nom_001.jpg »…) : (nom, dernier n°) de la
        plus fréquente, ou (None, 0)."""
        counts, last = {}, {}
        try:
            names = [
                f for f in os.listdir(folder)
                if os.path.isfile(os.path.join(folder, f))
                and not f.upper().startswith(_FORBIDDEN_IMAGE_PREFIXES)
                and not f.lower().endswith(_FORBIDDEN_IMAGE_SUFFIXES)
            ]
        except OSError:
            return None, 0
        for n in names:
            m = re.match(r"^(.+)_(\d{3,})$", os.path.splitext(n)[0])
            if m:
                k, i = m.group(1), int(m.group(2))
                counts[k] = counts.get(k, 0) + 1
                last[k] = max(last.get(k, 0), i)
        if not counts:
            return None, 0
        best = max(counts, key=counts.get)
        return best, last[best]

    def _launch_renommer_sequence(event=None):
        series, last = _detect_series(state["folder"] or "")
        name_field = ft.TextField(
            label="Nom de la série", hint_text="Ex: Mariage_Martin",
            value=series or "",
            autofocus=True, width=280, bgcolor=DARK,
            border=CONSTANTS.input_border(GREY),
            color=WHITE)
        continue_field = ft.TextField(
            label="Continuer après le n°",
            hint_text=f"Vide = repartir à 001 (dernier : {last:03})",
            value=f"{last:03}" if series else "",
            width=280, bgcolor=DARK,
            border=CONSTANTS.input_border(GREY),
            color=WHITE,
            read_only=True,            # évite le clavier système, le pavé s'en charge
            visible=bool(series))
        _attach_keypad(continue_field, is_int=True)   # pas d'on_apply : valider le pavé ne lance pas le dialogue

        fired = {"done": False}   # garde anti double-déclenchement (voir commentaire d'origine)

        def _cancel(e):
            dlg.open = False
            page.update()

        def _confirm(e):
            if fired["done"]:
                return
            fired["done"] = True
            chosen = (name_field.value or "").strip()
            raw = (continue_field.value or "").strip() if continue_field.visible else ""
            after = int(raw) if raw.isdigit() else None
            dlg.open = False
            page.update()
            _launch_tool("Renommer séquence.py",
                         extra_env={"SERIES_NAME": chosen,
                                    "SERIES_CONTINUE": "" if after is None else str(after)})

        name_field.on_submit = _confirm
        dlg = _dialog(
            title=ft.Text("Renommer séquence", size=CONSTANTS.TEXT_SM, color=WHITE),
            content=ft.Column([name_field, continue_field], tight=True),
            actions=[_dlg_btn("Annuler", "cancel", on_click=_cancel),
                     _dlg_btn("Lancer", "primary", on_click=_confirm)],
        )
        ui_helpers.show_dialog(page, dlg)
        _run_task(_focus_dialog_field, name_field)

    def _launch_two_in_one(event=None):
        def _cancel(e):
            dlg.open = False
            page.update()

        def _pick(val):
            def _on_click(e):
                # "127x178@210x297" = photo @ planche ; sans « @ », la
                # planche est déduite des photos (cf. TWO_IN_ONE_FORMATS).
                photo, _, sheet = val.partition("@")
                w, h = photo.split("x")
                dlg.open = False
                page.update()
                _launch_tool("2 en 1.py", extra_env={
                    "TWO_IN_ONE_WIDTH": w, "TWO_IN_ONE_HEIGHT": h,
                    "TWO_IN_ONE_SHEET": sheet})
            return _on_click

        buttons = [
            ft.Container(
                content=ft.Text(label, size=CONSTANTS.TEXT_SM, color=CONSTANTS.COLOR_HOVER_YELLOW,
                                text_align=ft.TextAlign.CENTER),
                bgcolor=GREY, border=ft.Border.all(1, CONSTANTS.COLOR_HOVER_YELLOW),
                border_radius=4, padding=ft.Padding(12, 10, 12, 10), width=280,
                alignment=ft.Alignment.CENTER, ink=True, on_click=_pick(val))
            for label, val in CONSTANTS.TWO_IN_ONE_FORMATS
        ]
        dlg = _dialog(
            title=ft.Text("Format 2 en 1", color=WHITE),
            content=ft.Column(buttons, spacing=6, tight=True),
            actions=[_dlg_btn("Annuler", "cancel", on_click=_cancel)],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        ui_helpers.show_dialog(page, dlg)

    def _launch_transfert_temp(event=None):
        # Même choix conserver/supprimer qu'au Dashboard.pyw:9024-9044
        # (transfer_confirm_dialog) avant de lancer le transfert.
        picked = list(selected)
        scope = (f"{len(picked)} fichier(s) sélectionné(s)" if picked
                 else "le contenu du dossier")

        def _launch(delete_after):
            # `picked` transmis explicitement (capturé plus haut, avant
            # le dialogue) plutôt que laissé à _launch_tool qui relirait
            # `selected` après coup — évite une sélection périmée.
            extra_env = {"DELETE_AFTER_TRANSFER":
                         "1" if delete_after else "0"}
            if picked:
                extra_env["SOURCE_FILES"] = "|".join(picked)
            _launch_tool("Transfert vers TEMP.py", is_local=True,
                        extra_env=extra_env)

        if not picked:
            # Aucun fichier sélectionné = source par défaut Downloads,
            # le script supprime déjà d'office dans ce cas (voir
            # Transfert vers TEMP.py). Pas besoin de demander (retour
            # user).
            _launch(True)
            return

        ui_helpers.confirm_dialog(
            page, "Supprimer les fichiers après transfert ?",
            lambda: _launch(True), _KEYPAD_COLORS,
            message=f"{scope} seront transférés vers TEMP.\n\n"
                    "Supprimer les fichiers source après la copie réussie ?",
            confirm_label="Supprimer", cancel_label="Conserver",
            confirm_color=RED, on_cancel=lambda: _launch(False))

    def _images_to_pdf(imgs):
        """Fusionne des images en un PDF temporaire multi-pages.

        Un appel du verbe « print » par fichier ouvrait autrefois un seul
        assistant Windows regroupant toutes les photos ; depuis une mise à
        jour de l'appli Photos, chaque appel ouvre SA fenêtre (retour user).
        Un PDF unique = un seul dialogue d'impression, N pages, et le même
        comportement sur macOS/Linux.
        """
        # PyMuPDF, une page à la fois : un JPEG déjà sRGB et droit est
        # intégré tel quel (avant : tout réencodé en JPEG 75 par PIL, perte
        # de qualité, et toutes les pages en mémoire — audit décembre).
        # Chaque page garde SA résolution : tirage à 100 %.
        import pymupdf
        doc = pymupdf.open()
        total = len(imgs)
        for num, p in enumerate(imgs, start=1):
            _log_to_terminal(
                f"Préparation {num}/{total} : {os.path.basename(p)}")
            with PILImage.open(p) as src:
                dpi = src.info.get("dpi")
                dpi = float(dpi[0]) if dpi and dpi[0] else 300.0
                icc = src.info.get("icc_profile")
                raw = (src.format == "JPEG" and src.mode == "RGB"
                       and src.getexif().get(0x0112, 1) == 1
                       and (not icc or b"sRGB" in icc))
                w, h = src.size
                if raw:
                    with open(p, "rb") as f:
                        data = f.read()
                else:
                    src.load()
                    img = image_ops.convert_to_srgb(src, icc)
                    img = PILImageOps.exif_transpose(img)
                    if img.mode == "RGBA":
                        bg = PILImage.new("RGB", img.size, (255, 255, 255))
                        bg.paste(img, mask=img.split()[3])
                        img = bg
                    elif img.mode != "RGB":
                        img = img.convert("RGB")
                    w, h = img.size
                    buf = io.BytesIO()
                    # Sans perte : jamais de recompression (retour user).
                    img.save(buf, "PNG", compress_level=1)
                    data = buf.getvalue()
                    del img
            page = doc.new_page(width=w * 72 / dpi, height=h * 72 / dpi)
            page.insert_image(page.rect, stream=data)
        fd, pdf_path = tempfile.mkstemp(prefix="Hub_impression_",
                                        suffix=".pdf")
        os.close(fd)
        _log_to_terminal(f"Assemblage du PDF ({total} pages)…")
        doc.save(pdf_path)
        doc.close()
        return pdf_path

    def _print_paths(paths):
        # Partagé entre le bouton Imprimer (titlebar/Actions, sélection ou
        # dossier entier) et l'entrée « Imprimer » du menu clic-droit
        # (fichier sur lequel on a cliqué).
        imgs = [p for p in paths
                if os.path.splitext(p)[1].lower() in CONSTANTS.IMAGE_EXTS]
        pdfs = [p for p in paths
                if os.path.splitext(p)[1].lower() == ".pdf"]
        if not imgs and not pdfs:
            _log_to_terminal("[ATTENTION] Aucune image à imprimer", ORANGE)
            return
        count = len(imgs) + len(pdfs)
        _log_to_terminal(f"Impression de {count} fichier(s)…", clear=True)
        # Bascule en mode ruban tout de suite (avant le travail, pas après) :
        # laisse la fenêtre d'impression de l'OS passer devant, et rend le
        # terminal visible pendant la préparation.
        if not _strip_state["active"]:
            _toggle_strip()

        def _run(imgs=imgs, pdfs=pdfs):
            # La fusion PDF lit et décode chaque image : sur une grosse
            # sélection ça prend plusieurs secondes, l'interface se figeait
            # sans le moindre retour (retour user). D'où le thread + les
            # logs de progression dans _images_to_pdf.
            if imgs:
                # Toujours un PDF, même pour une image seule (retour user :
                # le dialogue Photos ne servait qu'aux 2/4 par page, couvert
                # désormais par Montage collage). Chemin neuf à chaque appel.
                try:
                    pdfs = [_images_to_pdf(imgs)] + pdfs
                    imgs = []
                except Exception as exc:
                    _log_to_terminal(
                        f"[ATTENTION] Fusion PDF impossible ({exc}) — "
                        "impression image par image", ORANGE)
            if len(pdfs) > 1:
                # Plusieurs PDF : un seul document, une seule impression.
                try:
                    from pypdf import PdfWriter
                    writer = PdfWriter()
                    for p in pdfs:
                        writer.append(p)
                    fd, merged = tempfile.mkstemp(
                        prefix="Hub_impression_", suffix=".pdf")
                    os.close(fd)
                    writer.write(merged)
                    pdfs = [merged]
                except Exception as exc:
                    _log_to_terminal(
                        f"[ATTENTION] Fusion des PDF impossible ({exc}) — "
                        "un fichier à la fois", ORANGE)
            try:
                system = platform.system()
                if system == "Darwin":
                    subprocess.call(["open"] + imgs + pdfs)
                elif system == "Windows":
                    for p in imgs:
                        os.startfile(p, "print")
                    for p in pdfs:
                        # Le verbe "print" ouvre l'appli d'impression PHOTO
                        # de Windows, qui ne sait pas gérer un PDF (retour
                        # user) — un simple "open" lance l'appli PDF par
                        # défaut (souvent le navigateur), depuis laquelle
                        # imprimer normalement.
                        os.startfile(p)
                else:
                    for p in imgs + pdfs:
                        subprocess.Popen(["xdg-open", p])
            except Exception as exc:
                _log_to_terminal(f"[ERREUR] Impression : {exc}", RED)
                return
            _log_to_terminal(
                f"[OK] Impression lancée pour {count} fichier(s)", GREEN)
            _print_history_add(paths)

        threading.Thread(target=_run, daemon=True).start()

    _PRINT_HISTORY = CONSTANTS.state_file(".print_history.json")

    def _print_history_load():
        try:
            with open(_PRINT_HISTORY, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return []

    def _print_history_add(paths):
        hist = _print_history_load()
        hist.insert(0, {"at": time.time(), "paths": list(paths)})
        try:
            with open(_PRINT_HISTORY, "w", encoding="utf-8") as f:
                json.dump(hist[:30], f, ensure_ascii=False)
        except OSError:
            pass

    def _print_history(event=None):
        """Impressions récentes, Réimprimer en un clic."""
        def _again(paths):
            dlg.open = False
            page.update()
            _print_paths([p for p in paths if os.path.exists(p)])

        def _line(h):
            names = [os.path.basename(p) for p in h["paths"]]
            when = datetime.datetime.fromtimestamp(h["at"])
            return ft.ListTile(
                title=ft.Text(", ".join(names[:3]) + (
                    f" + {len(names) - 3}" if len(names) > 3 else ""),
                    color=WHITE),
                subtitle=ft.Text(when.strftime("%d/%m %H:%M") + " · "
                                 + os.path.dirname(h["paths"][0]),
                                 color=LIGHT_GREY, size=12),
                trailing=ft.Button(
                    "Réimprimer", icon=ft.Icons.PRINT, color=DARK,
                    bgcolor=CARAMEL,
                    on_click=lambda e, ps=h["paths"]: _again(ps)))
        hist = [h for h in _print_history_load() if h.get("paths")]
        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("Impressions", color=CARAMEL),
            bgcolor=DARK,
            content=ft.Container(width=620, height=480, content=ft.ListView(
                [_line(h) for h in hist] or [ft.Text(
                    "Aucune impression.", color=LIGHT_GREY)])),
            actions=[ft.TextButton("Fermer", on_click=lambda e: (
                setattr(dlg, "open", False), page.update()))])
        ui_helpers.show_dialog(page, dlg)

    def _launch_print(event=None):
        paths = list(selected) or content["imgs"]
        _close_actions()
        _print_paths(paths)

    def _launch_bluetooth(event=None):
        _close_actions()
        try:
            if platform.system() == "Windows":
                subprocess.Popen(["fsquirt.exe", "/Receive"])
            else:
                subprocess.Popen(["open", "-a", "Bluetooth File Exchange"])
        except Exception as exc:
            _log_to_terminal(f"[ERREUR] Bluetooth : {exc}", RED)
            return
        if not _strip_state["active"]:
            _toggle_strip()

    def _launch_copy_to_selection(event=None):
        paths = list(selected) if selected else content["imgs"]
        _close_actions()
        if paths:
            _do_copy_to_selection(paths)

    def _launch_copy_scored(event=None):
        folder = state["folder"]
        if not folder:
            return
        _close_actions()

        def _run():
            _copy_scored_photos(folder)
            _run_task(_actions_refresh_folder)

        threading.Thread(target=_run, daemon=True).start()

    async def _actions_refresh_folder():
        if state["folder"]:
            try:
                _navigate(state["folder"])
            except Exception:
                pass

    def _next_temp_folder():
        # Même schéma que Transfert vers TEMP.py:get_next_sequence_folder —
        # TEMP/AAAA-MM-JJ/NN/ (NN = 1re séquence libre du jour). Dupliqué
        # ici (8 lignes triviales) plutôt qu'importer ce .pyw (nom à
        # espaces + fenêtre Flet montée à l'import).
        day = datetime.datetime.now().strftime("%Y-%m-%d")
        date_dir = os.path.join(CONSTANTS.TEMP_FOLDER, day)
        n = 1
        while True:
            seq = os.path.join(date_dir, f"{n:02d}")
            if not os.path.exists(seq):
                os.makedirs(seq)
                return seq
            n += 1

    def _gather_subfolders(event=None):
        # Carte client pleine de sous-dossiers d'1 ou 2 photos : "Tout
        # sélectionner" ignore les dossiers (voulu), donc pas moyen de
        # travailler sur tout d'un coup sans passer par l'explorateur
        # (retour user). Ici : copie toutes les images du dossier ET de
        # ses sous-dossiers (récursif) à plat dans un nouveau dossier
        # TEMP/AAAA-MM-JJ/NN/ (même destination que Transfert vers TEMP,
        # retour user), puis navigue dedans. Lecture seule sur les
        # sources — rien n'est écrit sur la carte.
        folder = state["folder"]
        if not folder:
            return
        _close_actions()
        exts = CONSTANTS.IMAGE_EXTS | CONSTANTS.HUB_VECTOR_EXTS

        def _work():
            srcs = []
            for root, _dirs, files in os.walk(folder):
                for name in files:
                    if CONSTANTS.is_os_junk(name):
                        continue
                    if os.path.splitext(name)[1].lower() in exts:
                        srcs.append(os.path.join(root, name))
            total = len(srcs)
            if not total:
                _log_to_terminal(
                    "[INFO] Aucune image à rassembler", LIGHT_GREY)
                return
            dest = _next_temp_folder()
            copied = 0
            for i, src in enumerate(srcs, 1):
                _log_to_terminal(
                    f"[...] Copie {i}/{total} : {os.path.basename(src)}",
                    ORANGE)
                target = _unique_dest(dest, os.path.basename(src))
                try:
                    shutil.copy2(src, target)
                    copied += 1
                except Exception as exc:
                    _log_to_terminal(
                        f"[ERREUR] {os.path.basename(src)} : {exc}", RED)
            _log_to_terminal(
                f"[OK] {copied} image(s) copiée(s) dans "
                f"{os.path.relpath(dest, CONSTANTS.TEMP_FOLDER)}", BLUE)

            async def _go():
                try:
                    _navigate(dest)
                except Exception:
                    pass
            _run_task(_go)

        _run_bg_action("Rassemblement des sous-dossiers", _work)

    def _launch_text_prompt(title, label, hint, script_name, env_key):
        def _on_confirm(value):
            _launch_tool(script_name, extra_env={env_key: value})

        ui_helpers.text_prompt_dialog(
            page, title, _on_confirm, _KEYPAD_COLORS, label=label,
            hint_text=hint, confirm_label="Lancer")

    def _launch_images_en_pdf(event=None):
        _launch_text_prompt("Images en PDF", "Nom du PDF", "Ex: Album_Mariage",
                            "Images en PDF.py", "PDF_NAME")

    def _launch_livret(event=None):
        _launch_text_prompt("Livret", "Nom du livret", "Ex: Album_Mariage",
                            "Livret.py", "LIVRET_NAME")

    def _launch_number_prompt(title, fields, script_name, extra_env=None,
                              header=None):
        # `fields` : liste de (label, suffix, default, env_key) — un champ
        # numérique par tuple, requis sauf si son défaut est vide.
        # `header(champs)` : contrôle placé au-dessus ; il peut modifier
        # `extra_env`, lu seulement au lancement.
        text_fields = [
            # Pas d'autofocus : ouvrirait le pavé numérique d'emblée
            # (retour user) — il ne doit apparaître qu'au toucher d'un
            # champ.
            ft.TextField(
                label=label, value=str(default),
                suffix=ft.Text(suffix, color=WHITE),
                width=200, bgcolor=DARK,
                border=CONSTANTS.input_border(GREY), color=WHITE,
                keyboard_type=ft.KeyboardType.NUMBER)
            for i, (label, suffix, default, env_key) in enumerate(fields)
        ]

        fired = {"done": False}

        def _cancel(e):
            dlg.open = False
            page.update()

        def _confirm(e):
            if fired["done"]:
                return
            env = dict(extra_env or {})
            for (label, suffix, default, env_key), field in zip(fields, text_fields):
                if not field.visible or (
                        default == "" and not (field.value or "").strip()):
                    continue
                try:
                    env[env_key] = str(int((field.value or "").strip()))
                except ValueError:
                    field.error_text = "Nombre requis"
                    page.update()
                    return
            fired["done"] = True
            dlg.open = False
            page.update()
            _launch_tool(script_name, extra_env=env)

        text_fields[-1].on_submit = _confirm

        # Pavé numérique en overlay (retour user), un par champ.
        for field in text_fields:
            _attach_keypad(field, is_int=True)

        dlg = _dialog(
            title=ft.Text(title, size=CONSTANTS.TEXT_SM, color=WHITE),
            content=ft.Column(
                ([header(text_fields)] if header else []) + text_fields,
                spacing=12 if header else 8, tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER),
            actions=[_dlg_btn("Annuler", "cancel", on_click=_cancel),
                     _dlg_btn("Lancer", "primary", on_click=_confirm)],
        )
        ui_helpers.show_dialog(page, dlg)

    def _launch_conversion(fmt):
        """Conversion JPG/PNG ; s'il y a des PDF, demande la taille
        d'impression (retour user : fichiers clients à la mauvaise
        taille, texte décalé en passant par Affinity)."""
        env = {"CONVERT_FORMAT": fmt}
        folder = state["folder"] or ""
        try:
            paths = list(selected) or [
                os.path.join(folder, f) for f in os.listdir(folder)]
        except OSError:
            paths = []
        pdfs = [p for p in paths if p.lower().endswith(".pdf")]
        if not pdfs:
            _launch_tool("Conversion JPG.py", extra_env=env)
            return
        # Un seul PDF : sa taille proposée. Plusieurs : vide = la leur.
        sizes = {"origine": "", "court": "", "long": ""}
        infos = []  # taille et logiciel d'origine (retour user)
        # ponytail: 6 PDF affichés, liste défilante si ça ne suffit pas.
        for path in pdfs[:6]:
            name = os.path.basename(path)
            try:
                import pymupdf
                with pymupdf.open(path) as doc:
                    w, h = (round(side / 72 * 25.4)
                            for side in doc[0].rect.br)
                    meta = doc.metadata or {}
                if len(pdfs) == 1:
                    sizes.update(court=min(w, h), long=max(w, h))
                infos.append((name, f"{w} × {h} mm",
                              meta.get("creator") or meta.get("producer")))
            except Exception:
                infos.append((name, "Illisible", ""))
        if len(pdfs) > 6:
            infos.append((f"+ {len(pdfs) - 6} PDF", "", ""))
        sides = list(sizes)
        env["PDF_SIDE"] = "origine"  # toujours au départ (retour user)

        def _info_row(name, size, origin):
            return ft.Column([
                ft.Text(name, size=CONSTANTS.TEXT_SM, color=WHITE,
                        max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                ft.Text("  ·  ".join(t for t in (size, origin) if t),
                        size=CONSTANTS.TEXT_SM, color=BLUE,
                        weight=ft.FontWeight.BOLD, max_lines=1,
                        overflow=ft.TextOverflow.ELLIPSIS,
                        visible=bool(size)),
            ], spacing=0, tight=True, width=300)

        def _side_picker(text_fields):
            field = text_fields[0]
            field.visible = env["PDF_SIDE"] != "origine"

            def _on_change(e):
                old = env["PDF_SIDE"]
                new = env["PDF_SIDE"] = sides[e.control.selected_index]
                # Taille déjà tapée : gardée.
                if field.value == str(sizes[old]):
                    field.value = str(sizes[new])
                field.visible = new != "origine"
                page.update()

            return ft.Column([
                *(_info_row(*info) for info in infos),
                ft.CupertinoSlidingSegmentedButton(
                    selected_index=0,
                    controls=[ft.Text(t, size=CONSTANTS.TEXT_SM) for t in (
                        "Origine", "Petit côté", "Grand côté")],
                    thumb_color=BLUE, on_change=_on_change),
            ], spacing=10, tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER)

        _launch_number_prompt(
            f"Conversion {fmt.upper()}",
            [("Taille du PDF", "mm", sizes[env["PDF_SIDE"]],
              "PDF_SIZE_MM")],
            "Conversion JPG.py", extra_env=env, header=_side_picker)

    def _launch_redimensionner(event=None):
        _launch_number_prompt("Redimensionner", [
            ("Dimension max", "px", CONSTANTS.RESIZE_DEFAULT, "RESIZE_SIZE"),
            ("Qualité", "%", 100, "RESIZE_QUALITY"),
        ], "Redimensionner.py")

    def _launch_redimensionner_filigrane(event=None):
        _launch_number_prompt("Redimensionner + filigrane", [
            ("Dimension max", "px", CONSTANTS.RESIZE_DEFAULT,
             "RESIZE_WATERMARK_SIZE"),
        ], "Redimensionner filigrane.py")

    def _launch_montage_collage(event=None):
        photo_paths = sorted(selected) if selected else list(content["imgs"])
        if not photo_paths:
            status_left.value = "Aucune photo dans ce dossier."
            page.update()
            return

        # Génération des miniatures ci-dessous potentiellement lente avec
        # beaucoup de photos — ferme le menu Actions et affiche tout de
        # suite un retour visuel (barre + terminal) plutôt que de laisser
        # l'utilisateur devant un menu figé sans explication (retour user).
        _close_actions()
        _busy_start()
        _log_to_terminal("Préparation du montage collage…")
        page.update()
        threading.Thread(target=_build_montage_dialog,
                         args=(photo_paths,), daemon=True).start()

    def _build_montage_dialog(photo_paths):
        # Tourne hors du thread de l'appelant (retour user : le terminal
        # ne s'ouvrait qu'en même temps que le dialogue, pas avant — la
        # génération des miniatures ci-dessous, synchrone, bloquait la
        # boucle asyncio de Flet et empêchait le page.update() précédent
        # d'être réellement envoyé/peint avant la fin du calcul). Même
        # motif que les autres actions longues du Hub (_print_paths...) :
        # busy_start() sur l'appelant, thread pour le travail, _run_task
        # pour revenir sur la boucle Flet à la fin.

        # Zone dédiée format/manuel, même bascule que _launch_recadrage_auto
        # ci-dessus (retour user) : le dropdown ET les champs manuels
        # affichés en même temps prêtaient à confusion — seule la zone
        # active doit rester utilisable, l'autre grisée.
        default_fmt = next(iter(CONSTANTS.FORMATS))
        default_w_mm, default_h_mm = CONSTANTS.FORMATS[default_fmt]
        manual = {"value": False}

        format_dd = ft.Dropdown(
            label="Format d'impression", value=default_fmt,
            options=[ft.dropdown.Option(name) for name in CONSTANTS.FORMATS],
            width=280, bgcolor=DARK,
            border=CONSTANTS.input_border(BLUE), color=WHITE,
            on_select=lambda e: _do_preview())
        # Unité de la saisie manuelle (mm/px, comme Recadrage manuel.pyw) —
        # converti en cm pour le calcul interne dans _read_canvas_params.
        unit = {"value": "mm"}
        width_field = ft.TextField(
            label="Largeur (mm)", value=f"{default_w_mm:g}", width=132,
            bgcolor=DARK,
            border=CONSTANTS.input_border(LIGHT_GREY), color=GREY,
            disabled=True, keyboard_type=ft.KeyboardType.NUMBER)
        height_field = ft.TextField(
            label="Hauteur (mm)", value=f"{default_h_mm:g}", width=132,
            bgcolor=DARK,
            border=CONSTANTS.input_border(LIGHT_GREY), color=GREY,
            disabled=True, keyboard_type=ft.KeyboardType.NUMBER)

        def _on_unit_change(e):
            new_unit = e.control.value
            try:
                w = float((width_field.value or "").strip().replace(",", "."))
                h = float((height_field.value or "").strip().replace(",", "."))
                dpi_val = float((dpi_field.value or "").strip().replace(",", "."))
                if unit["value"] == "mm" and new_unit == "px":
                    w = round(w / 25.4 * dpi_val)
                    h = round(h / 25.4 * dpi_val)
                elif unit["value"] == "px" and new_unit == "mm":
                    w = round(w / dpi_val * 25.4, 1)
                    h = round(h / dpi_val * 25.4, 1)
                width_field.value = str(w)
                height_field.value = str(h)
            except ValueError:
                pass
            unit["value"] = new_unit
            width_field.label = f"Largeur ({new_unit})"
            height_field.label = f"Hauteur ({new_unit})"
            page.update()
            _do_preview()

        unit_dropdown = ft.Dropdown(
            value="mm",
            options=[ft.dropdown.Option("mm"), ft.dropdown.Option("px")],
            width=90, text_size=12, bgcolor=DARK,
            border=CONSTANTS.input_border(BLUE),
            on_select=_on_unit_change,
            content_padding=ft.Padding.symmetric(horizontal=8, vertical=0),
            disabled=True)
        manual_switch = ft.Switch(label="Saisie manuelle",
                                  value=False, active_color=BLUE)
        # Tous les formats de CONSTANTS.FORMATS sont catalogués en portrait
        # (largeur < hauteur) — sans ce réglage, impossible d'obtenir un
        # montage paysage sans repasser par la saisie manuelle et inverser
        # soi-même largeur/hauteur (retour user : l'orientation du fichier
        # final n'était pas choisissable). S'applique aussi bien au format
        # prédéfini qu'à la saisie manuelle (cf. _read_canvas_params).
        # Un seul gros bouton plein plutôt qu'un switch avec libellé entre
        # parenthèses (retour user) : le texte/icône bascule directement
        # entre Portrait et Paysage, sans ambiguïté sur ce que fait le clic.
        orientation = {"value": "portrait"}

        # Texte du segment actif en DARK plutôt que WHITE (retour user :
        # illisible sur le thumb coloré), sur les 4 boutons segmentés
        # ci-dessous — même principe que view_seg (icônes) plus haut.
        def _style_segments(btn, texts):
            for i, t in enumerate(texts):
                t.color = DARK if i == btn.selected_index else WHITE

        def _on_orientation_change(e):
            orientation["value"] = (
                "paysage" if orientation_btn.selected_index == 1
                else "portrait")
            _style_segments(orientation_btn, orientation_texts)
            for t in orientation_texts:
                t.update()
            _do_preview()

        orientation_texts = [ft.Text("Portrait", size=CONSTANTS.TEXT_SM),
                             ft.Text("Paysage", size=CONSTANTS.TEXT_SM)]
        orientation_btn = ft.CupertinoSlidingSegmentedButton(
            selected_index=0, controls=orientation_texts,
            thumb_color=BLUE, on_change=_on_orientation_change)
        _style_segments(orientation_btn, orientation_texts)
        # DPI (retour user) : CONSTANTS.DPI suffit dans l'immense majorité
        # des cas, pas besoin d'un champ toujours affiché — juste un
        # bouton pour l'ouvrir si vraiment besoin de le changer.
        dpi_field = ft.TextField(
            label="Résolution", value=str(CONSTANTS.DPI), visible=False,
            suffix=ft.Text("ppp", color=GREY), width=280,
            bgcolor=DARK, border=CONSTANTS.input_border(GREY), color=WHITE,
            keyboard_type=ft.KeyboardType.NUMBER)

        def _toggle_dpi_field(e):
            dpi_field.visible = not dpi_field.visible
            page.update()

        dpi_toggle_btn = ft.TextButton(
            f"Résolution : {CONSTANTS.DPI} ppp", icon=ft.Icons.EDIT,
            icon_color=LIGHT_GREY, on_click=_toggle_dpi_field)
        margin_field = ft.TextField(
            label="Marge",
            value=str(CONSTANTS.COLLAGE_SAFE_MARGIN_CM_DEFAULT),
            suffix=ft.Text("cm", color=GREY), width=280,
            bgcolor=DARK, border=CONSTANTS.input_border(GREY), color=WHITE,
            keyboard_type=ft.KeyboardType.NUMBER)
        # Mode grille : un seul écart, identique entre le bord de la
        # feuille et entre les photos (retour user), seulement 0/5/10mm,
        # 5mm par défaut (retour user).
        _GAP_CHOICES_MM = [0, 3, 5, 10]  # 3 : papier photo (retour user)
        gap_mode = {"value": 5}

        def _on_gap_change(e):
            gap_mode["value"] = _GAP_CHOICES_MM[gap_btn.selected_index]
            _style_segments(gap_btn, gap_texts)
            for t in gap_texts:
                t.update()
            _do_preview()

        gap_texts = [ft.Text(f"{mm} mm", size=CONSTANTS.TEXT_SM)
                    for mm in _GAP_CHOICES_MM]
        gap_btn = ft.CupertinoSlidingSegmentedButton(
            selected_index=2, controls=gap_texts,
            thumb_color=ORANGE, on_change=_on_gap_change)
        _style_segments(gap_btn, gap_texts)
        gap_section = ft.Column([
            ft.Text("Écart entre les images", size=CONSTANTS.TEXT_SM,
                    color=LIGHT_GREY),
            gap_btn], spacing=4,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            visible=False)

        # Autocollants : bord perdu autour de chaque image (retour user).
        bleed_mode = {"value": 0}

        def _on_bleed_change(e):
            bleed_mode["value"] = _GAP_CHOICES_MM[bleed_btn.selected_index]
            _style_segments(bleed_btn, bleed_texts)
            for t in bleed_texts:
                t.update()
            _do_preview()

        bleed_texts = [ft.Text(f"{mm} mm", size=CONSTANTS.TEXT_SM)
                       for mm in _GAP_CHOICES_MM]
        bleed_btn = ft.CupertinoSlidingSegmentedButton(
            selected_index=0, controls=bleed_texts,
            thumb_color=ORANGE, on_change=_on_bleed_change)
        _style_segments(bleed_btn, bleed_texts)
        bleed_section = ft.Column([
            ft.Text("Bord perdu", size=CONSTANTS.TEXT_SM, color=LIGHT_GREY),
            bleed_btn], spacing=4,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            visible=False)

        # Mode grille : nb max de photos par feuille (retour user), au-delà
        # les photos débordent sur une/des feuille(s) suivante(s) — même
        # bascule bouton plein que le reste ; "Toutes" = comportement
        # historique (une seule feuille, quel que soit le nombre de photos).
        _MAX_PER_SHEET_CHOICES = [2, 4, 8, 9, 50, None]
        max_per_sheet_mode = {"value": None}

        def _on_max_per_sheet_change(e):
            max_per_sheet_mode["value"] = (
                _MAX_PER_SHEET_CHOICES[max_per_sheet_btn.selected_index])
            _style_segments(max_per_sheet_btn, max_per_sheet_texts)
            for t in max_per_sheet_texts:
                t.update()
            _do_preview()

        max_per_sheet_texts = [
            ft.Text(str(n) if n else "Toutes", size=CONSTANTS.TEXT_SM)
            for n in _MAX_PER_SHEET_CHOICES]
        max_per_sheet_btn = ft.CupertinoSlidingSegmentedButton(
            selected_index=len(_MAX_PER_SHEET_CHOICES) - 1,
            controls=max_per_sheet_texts,
            thumb_color=BLUE, on_change=_on_max_per_sheet_change)
        _style_segments(max_per_sheet_btn, max_per_sheet_texts)
        # Une feuille par image, remplie de copies (ex. flyer recto/verso).
        repeat_switch = ft.Switch(
            label="Répéter chaque image", value=False,
            active_color=BLUE, on_change=lambda e: _do_preview())
        # Ordre alphanumérique des fichiers au lieu du tirage aléatoire.
        order_switch = ft.Switch(
            label="Ordre alphanumérique", value=True,
            active_color=BLUE, on_change=lambda e: _do_preview())
        labels_switch = ft.Switch(
            label="Noms sous les photos", value=False,
            active_color=BLUE, on_change=lambda e: _do_preview())
        max_per_sheet_section = ft.Column(
            [max_per_sheet_btn, repeat_switch, order_switch, labels_switch],
            spacing=6,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER)
        max_per_sheet_section.visible = False

        # Mode grille : pivote une photo de 90° quand son orientation ne
        # correspond pas à celle de sa case, pour réduire recadrage/bandes
        # blanches — désactivable pour respecter l'orientation d'origine
        # (retour user).
        grid_auto_rotate = {"value": True}

        def _on_rotate_change(e):
            grid_auto_rotate["value"] = rotate_btn.selected_index == 1
            _style_segments(rotate_btn, rotate_texts)
            for t in rotate_texts:
                t.update()
            _do_preview()

        rotate_texts = [ft.Text("Respecter", size=CONSTANTS.TEXT_SM),
                        ft.Text("Rotation auto", size=CONSTANTS.TEXT_SM)]
        rotate_btn = ft.CupertinoSlidingSegmentedButton(
            selected_index=1, controls=rotate_texts,
            thumb_color=PINK, on_change=_on_rotate_change)
        _style_segments(rotate_btn, rotate_texts)
        rotate_section = rotate_btn
        rotate_section.visible = False

        # Format de sortie du mode grille (retour user) : PSD = un calque
        # par photo, à la place du JPG (pas les deux).
        grid_psd = {"value": False}

        def _on_format_change(e):
            grid_psd["value"] = format_btn.selected_index == 1
            _style_segments(format_btn, format_texts)
            for t in format_texts:
                t.update()

        format_texts = [ft.Text("JPG", size=CONSTANTS.TEXT_SM),
                        ft.Text("PSD", size=CONSTANTS.TEXT_SM)]
        format_btn = ft.CupertinoSlidingSegmentedButton(
            selected_index=0, controls=format_texts,
            thumb_color=PINK, on_change=_on_format_change)
        _style_segments(format_btn, format_texts)
        format_btn.visible = False

        size_slider = ft.Slider(
            min=0, max=100, divisions=20,
            value=CONSTANTS.COLLAGE_SIZE_VARIATION_DEFAULT,
            label="{value}%", active_color=VIOLET, width=280,
            on_change_end=lambda e: _do_preview())
        rotation_slider = ft.Slider(
            min=0, max=100, divisions=20,
            value=CONSTANTS.COLLAGE_ROTATION_VARIATION_DEFAULT,
            label="{value}%", active_color=VIOLET, width=280,
            on_change_end=lambda e: _do_preview())
        # Libellés brefs au-dessus des curseurs (retour user) : sans eux,
        # impossible de distinguer taille et rotation au premier coup d'œil.
        size_section = ft.Column(
            [ft.Text("Taille", size=CONSTANTS.TEXT_SM, color=LIGHT_GREY),
            size_slider], spacing=0,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER)
        rotation_section = ft.Column(
            [ft.Text("Rotation", size=CONSTANTS.TEXT_SM, color=LIGHT_GREY),
            rotation_slider], spacing=0,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER)
        # Pavé numérique tactile : agit sur les champs manuels (largeur/
        # hauteur, actifs seulement en saisie manuelle) ainsi que
        # résolution/marge, toujours éditables. Les curseurs taille/
        # rotation n'en ont pas besoin (glisser suffit).
        # Pavé numérique en overlay (retour user), un par champ.
        for field in (width_field, height_field, dpi_field, margin_field):
            _attach_keypad(field, on_apply=lambda v: _do_preview())
            field.on_submit = lambda e: _do_preview()

        def _on_manual_change(e):
            manual["value"] = manual_switch.value
            _do_preview()
            format_dd.disabled = manual["value"]
            width_field.disabled = not manual["value"]
            height_field.disabled = not manual["value"]
            unit_dropdown.disabled = not manual["value"]
            width_field.color = WHITE if manual["value"] else GREY
            height_field.color = WHITE if manual["value"] else GREY
            format_dd.border = CONSTANTS.input_border(
                LIGHT_GREY if manual["value"] else BLUE)
            width_field.border = CONSTANTS.input_border(
                BLUE if manual["value"] else LIGHT_GREY)
            height_field.border = CONSTANTS.input_border(
                BLUE if manual["value"] else LIGHT_GREY)
            page.update()

        manual_switch.on_change = _on_manual_change

        # ── Mode : mosaïque artistique / grille ──────────────────────────
        # Retour user : besoin ponctuel d'une planche N photos identiques
        # sur une feuille (ex. 3 ou 9 sur A4), sans le côté scrapbook du
        # mode mosaïque — lignes x colonnes calculées automatiquement
        # depuis le nombre de photos (Montage collage.py:
        # compute_grid_layout). Même bascule bouton plein que Portrait/
        # Paysage juste au-dessus (retour user), pour la cohérence.
        mode = {"value": "scrapbook"}
        grid_fit = {"value": CONSTANTS.COLLAGE_GRID_FIT_DEFAULT}

        def _on_mode_change(e):
            mode["value"] = ("scrapbook", "grid", "stickers")[
                mode_btn.selected_index]
            is_grid = mode["value"] == "grid"
            is_stickers = mode["value"] == "stickers"
            featured_section.visible = not (is_grid or is_stickers)
            size_section.visible = not (is_grid or is_stickers)
            rotation_section.visible = not (is_grid or is_stickers)
            fit_section.visible = is_grid
            gap_section.visible = is_grid or is_stickers
            bleed_section.visible = is_stickers
            rotate_section.visible = is_grid
            format_btn.visible = is_grid
            max_per_sheet_section.visible = is_grid
            margin_field.visible = not (is_grid or is_stickers)
            height_field.visible = not is_stickers
            orientation_btn.disabled = is_stickers
            orientation_btn.opacity = 0.4 if is_stickers else 1.0
            manual_switch.label = ("Impression sur rouleau" if is_stickers
                                   else "Saisie manuelle")
            if is_stickers and not manual_switch.value:
                manual_switch.value = True
                _on_manual_change(None)
            _style_segments(mode_btn, mode_texts)
            for t in mode_texts:
                t.update()
            page.update()
            _do_preview()

        # CupertinoSlidingSegmentedButton (retour user) plutôt qu'un simple
        # bouton plein basculant de texte — plus lisible, et cohérent avec
        # les autres bascules du dialogue (orientation, fit, écart).
        mode_texts = [ft.Text("Mosaïque", size=CONSTANTS.TEXT_SM),
                     ft.Text("Grille", size=CONSTANTS.TEXT_SM),
                     ft.Text("Autocollants", size=CONSTANTS.TEXT_SM)]
        mode_btn = ft.CupertinoSlidingSegmentedButton(
            selected_index=0, controls=mode_texts,
            thumb_color=VIOLET, on_change=_on_mode_change)
        _style_segments(mode_btn, mode_texts)

        def _on_fit_change(e):
            grid_fit["value"] = ("contain", "cover", "actual")[
                fit_btn.selected_index]
            _style_segments(fit_btn, fit_texts)
            for t in fit_texts:
                t.update()
            _do_preview()

        # Fit-in (contain, préserve les proportions) / Fill-in (cover,
        # remplit et recadre) — défaut = Fill-in (retour user).
        fit_texts = [ft.Text("Fit-in", size=CONSTANTS.TEXT_SM),
                    ft.Text("Fill-in", size=CONSTANTS.TEXT_SM),
                    ft.Text("100%", size=CONSTANTS.TEXT_SM)]
        fit_btn = ft.CupertinoSlidingSegmentedButton(
            selected_index=1, controls=fit_texts,
            thumb_color=MINT, on_change=_on_fit_change)
        _style_segments(fit_btn, fit_texts)
        fit_section = fit_btn
        fit_section.visible = False

        # ── Photo centrale / mises en avant ─────────────────────────────
        # Retour user : les clients pointent souvent une photo à poser au
        # centre, en plus grand — même logique que le reste (une photo
        # centrale au plus, plusieurs mises en avant possibles).
        center = {"path": None}
        featured = set()
        tile_borders = {}

        def _refresh_tile(path):
            border = tile_borders.get(path)
            if border is None:
                return
            is_center = center["path"] == path
            is_featured = path in featured
            border.border = ft.Border.all(
                3, ORANGE if is_center else
                (VIOLET if is_featured else ft.Colors.TRANSPARENT))
            border.update()

        def _toggle_featured(path, e):
            if path in featured:
                featured.discard(path)
            else:
                featured.add(path)
            _refresh_tile(path)
            _do_preview()

        def _toggle_center(path, e):
            previous = center["path"]
            center["path"] = None if previous == path else path
            _refresh_tile(path)
            if previous and previous != path:
                _refresh_tile(previous)
            _do_preview()

        tiles_row = ft.Row(scroll=ft.ScrollMode.AUTO, spacing=6)
        # Planches contact (centaines de photos) : pas de bandeau « mise en
        # avant », il générait toutes les miniatures avant d'ouvrir.
        for path in photo_paths if len(photo_paths) <= 60 else []:
            thumb_data = thumb_cache.get_or_generate(path, size_px=100)
            thumb = (ft.Image(src=thumb_data, width=64, height=64,
                              fit=ft.BoxFit.COVER, border_radius=4)
                    if thumb_data else
                    ft.Container(width=64, height=64, bgcolor=GREY))
            tile_border = ft.Container(
                content=ft.Column([
                    thumb,
                    ft.Row([
                        ft.IconButton(
                            ft.Icons.STAR_BORDER, icon_size=14,
                            icon_color=VIOLET, tooltip="Mettre en avant",
                            on_click=lambda e, p=path: _toggle_featured(p, e)),
                        ft.IconButton(
                            ft.Icons.CENTER_FOCUS_STRONG, icon_size=14,
                            icon_color=ORANGE, tooltip="Poser au centre",
                            on_click=lambda e, p=path: _toggle_center(p, e)),
                    ], spacing=0, tight=True),
                ], spacing=0, tight=True),
                border=ft.Border.all(3, ft.Colors.TRANSPARENT),
                border_radius=6, padding=2)
            tile_borders[path] = tile_border
            tiles_row.controls.append(tile_border)

        featured_section = tiles_row

        # ── Aperçu ───────────────────────────────────────────────────────
        # Même code de placement que le rendu final (render_montage,
        # importé dynamiquement — cf. _load_montage_module), sur des
        # miniatures thumb_cache plutôt que les fichiers pleine résolution :
        # rapide, et le tirage aléatoire (seed) est réutilisé tel quel au
        # lancement réel, donc l'aperçu affiché est exactement ce qui sera
        # produit (retour user : voir le placement avant de valider).
        preview_seed = {"value": random.randint(0, 2**31 - 1)}
        preview_image = ft.Image(src=_BLANK_GIF, width=320, height=420,
                                 fit=ft.BoxFit.CONTAIN, border_radius=4,
                                 visible=False)
        preview_status = ft.Text("", size=CONSTANTS.TEXT_SM, color=LIGHT_GREY)
        preview_progress = ft.ProgressBar(value=None, visible=False,
                                          color=VIOLET, width=280)

        def _read_canvas_params():
            try:
                dpi = float((dpi_field.value or "").strip().replace(",", "."))
                margin_cm = float((margin_field.value or "").strip().replace(",", "."))
            except ValueError:
                return None
            if manual["value"]:
                try:
                    w = float((width_field.value or "").strip().replace(",", "."))
                    h = float((height_field.value or "").strip().replace(",", "."))
                except ValueError:
                    return None
                if unit["value"] == "px":
                    width_cm, height_cm = w / dpi * 2.54, h / dpi * 2.54
                else:  # mm
                    width_cm, height_cm = w / 10, h / 10
            else:
                width_mm, height_mm = CONSTANTS.FORMATS[format_dd.value]
                width_cm, height_cm = width_mm / 10, height_mm / 10
            # Force l'orientation choisie quelle que soit la source
            # (format prédéfini ou saisie manuelle) : n'inverse que si
            # nécessaire, donc sans effet sur un format déjà carré ou déjà
            # dans la bonne orientation (ex. saisie manuelle déjà en
            # paysage + bouton Paysage sélectionné).
            is_paysage = orientation["value"] == "paysage"
            if mode["value"] == "stickers":
                pass
            elif is_paysage and width_cm < height_cm:
                width_cm, height_cm = height_cm, width_cm
            elif not is_paysage and width_cm > height_cm:
                width_cm, height_cm = height_cm, width_cm
            return width_cm, height_cm, dpi, margin_cm

        def _render_preview_worker(width_cm, height_cm, dpi, margin_cm):
            # Hors thread appelant, même raison que _build_montage_dialog :
            # le rendu (PIL, tout le dossier) bloquerait la boucle Flet et
            # la barre de progression ci-dessous n'apparaîtrait jamais
            # avant la fin du calcul (retour user).
            canvas_w = round(width_cm / 2.54 * dpi)
            canvas_h = round(height_cm / 2.54 * dpi)
            margin_px = round(margin_cm / 2.54 * dpi)
            # 1024px de large suffit pour un aperçu (retour user) — inutile
            # de générer en pleine résolution pour un simple visuel affiché
            # à 360x270 dans le dialogue ; l'aspect est conservé (échelle
            # uniforme largeur/hauteur).
            scale = min(1.0, 1024 / max(canvas_w, canvas_h, 1))
            prev_w = max(1, round(canvas_w * scale))
            prev_h = max(1, round(canvas_h * scale))
            prev_margin = round(margin_px * scale)

            def load_thumb(path):
                data = thumb_cache.get_or_generate(path)
                if data is None:
                    return None
                return PILImage.open(io.BytesIO(data)).convert("RGBA")

            def _preview_size_of(prev_dpi):
                # Taille réelle lue dans l'en-tête du fichier (la vignette
                # n'a ni la taille ni les ppp d'origine).
                def size_of(path, _thumb):
                    with PILImage.open(path) as im:
                        src = im.info.get("dpi", (CONSTANTS.DPI,))[0]
                        f = prev_dpi / float(src or CONSTANTS.DPI)
                        return round(im.width * f), round(im.height * f)
                return size_of

            montage_mod = _load_montage_module()
            n_sheets = 1
            if mode["value"] == "stickers":
                # Aperçu à l'échelle : tailles réelles * scale, vignettes.
                roll_w = round(width_cm / 2.54 * dpi)
                scale = min(1.0, 1024 / max(roll_w, 1))

                def load_sized(path, size):
                    img = load_thumb(path)
                    if img is None:
                        return PILImage.new("RGBA", size, (128, 128, 128, 255))
                    return img.resize(size)

                canvas, _, _ = montage_mod.render_stickers(
                    photo_paths, max(1, round(roll_w * scale)), dpi,
                    round(gap_mode["value"] / 10 / 2.54 * dpi * scale),
                    round(bleed_mode["value"] / 10 / 2.54 * dpi * scale),
                    load_sized, scale=scale)
                canvas_w = roll_w
                canvas_h = round(canvas.height / scale)
                # Fond blanc : l'aperçu est encodé en JPEG.
                bg = PILImage.new("RGBA", canvas.size, (255, 255, 255, 255))
                bg.alpha_composite(canvas)
                canvas = bg
            elif mode["value"] == "grid":
                # Un seul écart, identique bord/entre-photos (retour user).
                gap_px = round(gap_mode["value"] / 10 / 2.54 * dpi * scale)
                max_per_sheet = max_per_sheet_mode["value"]
                # Même tirage que le rendu final (retour user : le dé ne
                # faisait rien en mode grille) — répartition aléatoire des
                # photos, reproductible par preview_seed comme en mosaïque.
                ordered_paths = sorted(photo_paths, key=lambda p: [
                    int(t) if t.isdigit() else t.lower()
                    for t in re.split(r"(\d+)", os.path.basename(p))])
                if not order_switch.value:
                    random.Random(preview_seed["value"]).shuffle(
                        ordered_paths)
                sheet_photos = (ordered_paths[:max_per_sheet] if max_per_sheet
                                else ordered_paths)
                if max_per_sheet and repeat_switch.value:
                    sheet_photos = [sorted(photo_paths)[0]] * max_per_sheet
                    n_sheets = len(photo_paths)
                elif max_per_sheet:
                    n_sheets = math.ceil(len(photo_paths) / max_per_sheet)
                canvas = montage_mod.render_grid_montage(
                    sheet_photos, prev_w, prev_h, gap_px, gap_px,
                    grid_fit["value"], load_thumb, log=lambda msg: None,
                    auto_rotate=grid_auto_rotate["value"],
                    slots=max_per_sheet, dpi=dpi * scale,
                    size_of=_preview_size_of(dpi * scale),
                    labels=labels_switch.value)
            else:
                canvas, _ = montage_mod.render_montage(
                    photo_paths, prev_w, prev_h, size_slider.value,
                    rotation_slider.value, prev_margin, preview_seed["value"],
                    load_thumb, center_key=center["path"],
                    featured_keys=frozenset(featured), log=lambda msg: None)
            buf = io.BytesIO()
            canvas.convert("RGB").save(buf, format="JPEG", quality=85)

            async def _apply():
                preview_progress.visible = False
                preview_image.src = buf.getvalue()
                preview_image.visible = True
                sheets_note = (f", 1ère feuille sur {n_sheets}"
                              if n_sheets > 1 else "")
                preview_status.value = (
                    f"Aperçu — {canvas_w}x{canvas_h}px "
                    f"(tirage #{preview_seed['value'] % 1000}{sheets_note})")
                page.update()
            _run_task(_apply)

        def _do_preview(e=None):
            # Mosaïque de centaines de photos : aperçu seulement au dé.
            if (mode["value"] == "scrapbook" and len(photo_paths) > 150
                    and e is None):
                preview_status.value = "Aperçu mosaïque : clique le dé"
                page.update()
                return
            params = _read_canvas_params()
            if params is None:
                preview_status.value = "Valeurs invalides — vérifiez les champs."
                page.update()
                return
            preview_status.value = "Génération de l'aperçu…"
            preview_progress.visible = True
            page.update()
            threading.Thread(target=_render_preview_worker, args=params,
                             daemon=True).start()

        def _reroll(e):
            preview_seed["value"] = random.randint(0, 2**31 - 1)
            _do_preview(e)

        fired = {"done": False}

        def _cancel(e):
            dlg.open = False
            page.update()

        def _confirm(e):
            if fired["done"]:
                return
            params = _read_canvas_params()
            if params is None:
                width_field.error_text = "Nombre requis"
                dpi_field.error_text = "Nombre requis"
                page.update()
                return
            width_cm, height_cm, dpi, margin_cm = params
            width_field.error_text = None
            dpi_field.error_text = None
            fired["done"] = True
            dlg.open = False
            page.update()
            # Mode grille : la marge extérieure ET l'écart entre photos
            # utilisent tous les deux gap_mode (retour user : un seul
            # écart identique bord/entre-photos), le champ margin_cm
            # classique n'a de sens qu'en mosaïque scrapbook.
            grid_margin_cm = gap_mode["value"] / 10
            env = {
                "COLLAGE_WIDTH_CM": str(width_cm),
                "COLLAGE_HEIGHT_CM": str(height_cm),
                "COLLAGE_DPI": str(dpi),
                "COLLAGE_SAFE_MARGIN_CM": str(
                    grid_margin_cm if mode["value"] != "scrapbook"
                    else margin_cm),
                "COLLAGE_MODE": mode["value"],
                "COLLAGE_GRID_FIT": grid_fit["value"],
                "COLLAGE_GRID_GAP_CM": str(grid_margin_cm),
                "COLLAGE_BLEED_CM": str(bleed_mode["value"] / 10),
                "COLLAGE_GRID_AUTOROTATE":
                    "1" if grid_auto_rotate["value"] else "0",
                "COLLAGE_GRID_MAX_PER_SHEET":
                    str(max_per_sheet_mode["value"] or 0),
                "COLLAGE_GRID_PSD": "1" if grid_psd["value"] else "0",
                "COLLAGE_GRID_REPEAT": "1" if repeat_switch.value else "0",
                "COLLAGE_GRID_ORDER": "1" if order_switch.value else "0",
                "COLLAGE_GRID_LABELS": "1" if labels_switch.value else "0",
                "COLLAGE_SIZE_VARIATION": str(size_slider.value),
                "COLLAGE_ROTATION_VARIATION": str(rotation_slider.value),
                # Même tirage que l'aperçu affiché en dernier (si généré) :
                # le rendu final placé reproduit exactement ce qui a été
                # validé à l'écran plutôt qu'un nouveau tirage aléatoire.
                "COLLAGE_SEED": str(preview_seed["value"]),
            }
            if center["path"]:
                env["COLLAGE_CENTER_FILE"] = os.path.basename(center["path"])
            if featured:
                env["COLLAGE_FEATURED_FILES"] = "|".join(
                    os.path.basename(p) for p in featured)
            # Photos de l'aperçu passées explicitement (retour user : 9
            # sélectionnées sur 15, le rendu final prenait tout le dossier
            # — la sélection n'arrivait plus jusqu'à _launch_tool).
            env["SELECTED_FILES"] = "|".join(
                os.path.basename(p) for p in photo_paths)
            _launch_tool("Montage collage.py", extra_env=env)

        # Menus à gauche, aperçu à droite (retour user) — l'aperçu se
        # régénère seul à chaque changement (cf. tous les on_change/
        # on_submit ci-dessus), plus besoin d'un bouton "Aperçu" dédié ;
        # le dé reste pour changer le tirage aléatoire.
        menu_column = ft.Column([
                mode_btn,
                ft.Divider(height=1, color=VIOLET),
                format_dd,
                orientation_btn,
                ft.Container(
                    content=ft.Column([
                        manual_switch,
                        ft.Row([width_field, height_field], spacing=8,
                              alignment=ft.MainAxisAlignment.CENTER),
                        unit_dropdown,
                    ], horizontal_alignment=ft.CrossAxisAlignment.CENTER),
                    border=ft.Border.all(1, BLUE), border_radius=8,
                    padding=10),
                dpi_toggle_btn,
                dpi_field,
                margin_field,
                ft.Divider(height=1, color=BLUE),
                featured_section,
                size_section,
                rotation_section,
                fit_section,
                gap_section,
                bleed_section,
                rotate_section,
                max_per_sheet_section,
                format_btn,
            ], spacing=10, scroll=ft.ScrollMode.AUTO, expand=True,
               horizontal_alignment=ft.CrossAxisAlignment.CENTER, width=320)

        preview_column = ft.Column([
                ft.Row([
                    ft.IconButton(ft.Icons.CASINO, icon_color=GREEN,
                                 tooltip="Nouveau tirage aléatoire",
                                 on_click=_reroll),
                ], alignment=ft.MainAxisAlignment.CENTER),
                preview_status,
                ft.Row([preview_progress], alignment=ft.MainAxisAlignment.CENTER),
                ft.Row([preview_image], alignment=ft.MainAxisAlignment.CENTER),
            ], spacing=10, expand=True,
               horizontal_alignment=ft.CrossAxisAlignment.CENTER, width=340)

        dlg = _dialog(
            title=ft.Text("Montage collage", size=CONSTANTS.TEXT_SM, color=WHITE),
            content=ft.Container(
                width=700, height=580,
                content=ft.Row([menu_column, ft.VerticalDivider(width=1, color=GREEN),
                                preview_column],
                               spacing=10, expand=True,
                               vertical_alignment=ft.CrossAxisAlignment.START),
            ),
            actions=[_dlg_btn("Annuler", "cancel", on_click=_cancel),
                     _dlg_btn("Lancer", "primary", on_click=_confirm)],
            actions_alignment=ft.MainAxisAlignment.END,
        )
        async def _show():
            page.overlay.append(dlg)
            dlg.open = True
            _busy_end()
            page.update()
            await _focus_dialog_field(format_dd)
            if len(photo_paths) > 150:
                # Planche contact : Grille 20x30, 50 par feuille.
                if "20x30" in CONSTANTS.FORMATS:
                    format_dd.value = "20x30"
                max_per_sheet_btn.selected_index = (
                    _MAX_PER_SHEET_CHOICES.index(50))
                max_per_sheet_mode["value"] = 50
                _style_segments(max_per_sheet_btn, max_per_sheet_texts)
                # Orientation d'origine, 3 mm, Fit-in, noms (retour user).
                rotate_btn.selected_index = 0
                grid_auto_rotate["value"] = False
                _style_segments(rotate_btn, rotate_texts)
                gap_btn.selected_index = 1
                gap_mode["value"] = 3
                fit_btn.selected_index = 0
                grid_fit["value"] = "contain"
                _style_segments(fit_btn, fit_texts)
                labels_switch.value = True
                _style_segments(gap_btn, gap_texts)
                mode_btn.selected_index = 1
                _on_mode_change(None)
                return
            _do_preview()
        _run_task(_show)

    def _launch_kiosk(event=None):
        # Sélection curatée obligatoire (HUB_SPEC §9) : la sélection en
        # cours si non vide, sinon toutes les photos du dossier ouvert —
        # jamais un dossier "à trou" laissé au listing libre du kiosque.
        folder = state["folder"]
        if not folder:
            status_left.value = "Ouvrez d'abord un dossier."
            page.update()
            return
        picked = [p for p in selected if p in content["imgs"]]
        names = ([os.path.basename(p) for p in picked] if picked
                else [os.path.basename(p) for p in content["imgs"]])
        if not names:
            status_left.value = "Aucune photo dans ce dossier."
            page.update()
            return
        # Lanceur commun : retire les FLET_* du Hub compilé (sinon le
        # kiosque ne démarrait pas) et affiche ses erreurs au terminal.
        _launch_tool("kiosk_flet.pyw", extra_env={
            "FOLDER_PATH": folder, "SELECTED_FILES": "|".join(names),
            "TARIFF_TYPE": state["tariff_mode"]})

    def _launch_comparaison(event=None):
        # Comme Dashboard.pyw:992-1074 (_launch_comparaison) : le second
        # dossier vient de la sélection quand c'est possible, pas d'un
        # sélecteur systématique — 1 dossier coché = 2e dossier direct,
        # 2 dossiers cochés = les deux, 2 images cochées = comparaison de
        # cette paire précise. Sélecteur seulement en dernier recours.
        folder1 = state["folder"] or ""
        if not folder1:
            _log_to_terminal(
                "[ERREUR] Veuillez sélectionner un dossier avant de lancer "
                "la Comparaison", RED)
            return
        picked = list(selected)
        picked_images = [
            p for p in picked if os.path.isfile(p)
            and os.path.splitext(p)[1].lower() in CONSTANTS.IMAGE_EXTS]
        picked_dirs = [p for p in picked if os.path.isdir(p)]

        def _do_launch(folder2):
            env = {"FOLDER_PATH": folder1, "SELECTED_FILES": ""}
            if folder2:
                env["SECOND_FOLDER"] = folder2
            if len(picked_images) == 2:
                env["SELECTED_PAIR_FILES"] = "|".join(
                    os.path.basename(p) for p in picked_images)
                env["SELECTED_PAIR_PATHS"] = "|".join(picked_images)
            else:
                images_in_folder1 = [
                    p for p in picked_images
                    if os.path.normpath(os.path.dirname(p))
                    == os.path.normpath(folder1)]
                if images_in_folder1:
                    env["SELECTED_FILES"] = "|".join(
                        os.path.basename(p) for p in images_in_folder1)
            _launch_tool("Comparaison.pyw", extra_env=env)

        if len(picked_images) == 2:
            _do_launch("")
            return
        if len(picked_dirs) >= 2:
            folder1 = os.path.normpath(picked_dirs[0])
            _do_launch(os.path.normpath(picked_dirs[1]))
            return
        if len(picked_dirs) == 1:
            _do_launch(os.path.normpath(picked_dirs[0]))
            return

        async def _pick_and_launch():
            picked_path = await ft.FilePicker().get_directory_path(
                dialog_title="Sélectionner le second dossier à comparer",
                initial_directory=folder1)
            if picked_path:
                _do_launch(os.path.normpath(picked_path))
            else:
                _log_to_terminal(
                    "[INFO] Comparaison annulée (pas de second dossier "
                    "sélectionné)", LIGHT_GREY)

        _run_task(_pick_and_launch)

    def _launch_recadrage_auto(event=None):
        saved = _load_crop_auto_config()
        default_fmt = saved.get("format") if saved.get("format") in CONSTANTS.FORMATS else "10x15"
        default_w, default_h = CONSTANTS.FORMATS[default_fmt]
        manual = {"value": bool(saved.get("manual", False))}

        fmt_dd = ft.Dropdown(
            options=[ft.dropdown.Option(name) for name in CONSTANTS.FORMATS],
            value=default_fmt, width=280, bgcolor=DARK,
            border=CONSTANTS.input_border(
                LIGHT_GREY if manual["value"] else BLUE),
            color=WHITE, disabled=manual["value"])
        width_field = ft.TextField(
            label="Largeur (mm)", value=str(saved.get("manual_w", default_w)),
            width=132, bgcolor=DARK,
            border=CONSTANTS.input_border(
                BLUE if manual["value"] else LIGHT_GREY),
            color=WHITE if manual["value"] else GREY,
            disabled=not manual["value"], keyboard_type=ft.KeyboardType.NUMBER)
        height_field = ft.TextField(
            label="Hauteur (mm)", value=str(saved.get("manual_h", default_h)),
            width=132, bgcolor=DARK,
            border=CONSTANTS.input_border(
                BLUE if manual["value"] else LIGHT_GREY),
            color=WHITE if manual["value"] else GREY,
            disabled=not manual["value"], keyboard_type=ft.KeyboardType.NUMBER)
        manual_switch = ft.Switch(label="Saisie manuelle (mm)",
                                  value=manual["value"], active_color=BLUE)
        fit_switch = ft.Switch(label="Fit 100% (sans rognage)",
                               value=bool(saved.get("fit", False)),
                               active_color=BLUE)
        # Image entière redimensionnée pour tenir dans le format, bords
        # blancs sur les 2 côtés les plus courts — même principe que le
        # Fit-in de Recadrage manuel.pyw (retour user), mais en lot.
        # Mutuellement exclusif avec Fit 100% (tuilage à taille native) :
        # ce sont deux façons différentes de ne pas rogner l'image.
        fitin_switch = ft.Switch(label="Fit-in (image entière, redimensionnée)",
                                 value=bool(saved.get("fitin", False)),
                                 active_color=BLUE)
        center_switch = ft.Switch(label="Centrer",
                                  value=bool(saved.get("center", False)),
                                  active_color=BLUE,
                                  disabled=not bool(saved.get("fit", False)))
        white_border_switch = ft.Switch(label="Bord blanc 5mm",
                                        value=bool(saved.get("white_border", False)),
                                        active_color=BLUE)
        scope_text = ft.Text(
            f"Portée auto : {'sélection en cours' if selected else 'tout le dossier'}",
            size=CONSTANTS.TEXT_SM, color=GREY)

        # Pavé numérique tactile, éditable seulement en saisie manuelle —
        # en overlay (retour user), un par champ.
        for f in (width_field, height_field):
            _attach_keypad(f)

        def _on_manual_change(e):
            manual["value"] = manual_switch.value
            fmt_dd.disabled = manual["value"]
            width_field.disabled = not manual["value"]
            height_field.disabled = not manual["value"]
            width_field.color = WHITE if manual["value"] else GREY
            height_field.color = WHITE if manual["value"] else GREY
            fmt_dd.border = CONSTANTS.input_border(
                LIGHT_GREY if manual["value"] else BLUE)
            width_field.border = CONSTANTS.input_border(
                BLUE if manual["value"] else LIGHT_GREY)
            height_field.border = CONSTANTS.input_border(
                BLUE if manual["value"] else LIGHT_GREY)
            page.update()

        manual_switch.on_change = _on_manual_change

        def _on_fit_change(e):
            if fit_switch.value:
                fitin_switch.value = False
            center_switch.disabled = not fit_switch.value
            page.update()

        def _on_fitin_change(e):
            if fitin_switch.value:
                fit_switch.value = False
            center_switch.disabled = not fit_switch.value
            page.update()

        fit_switch.on_change = _on_fit_change
        fitin_switch.on_change = _on_fitin_change

        def _cancel(e):
            dlg.open = False
            page.update()

        def _confirm(e):
            if manual["value"]:
                try:
                    w = int(width_field.value)
                    h = int(height_field.value)
                except (TypeError, ValueError):
                    width_field.error_text = "Nombre requis"
                    page.update()
                    return
            else:
                w, h = CONSTANTS.FORMATS[fmt_dd.value]
            _save_crop_auto_config({
                "format": fmt_dd.value, "manual": manual["value"],
                "manual_w": width_field.value, "manual_h": height_field.value,
                "fit": fit_switch.value,
                "fitin": fitin_switch.value,
                "center": center_switch.value,
                "white_border": white_border_switch.value,
            })
            dlg.open = False
            page.update()
            _launch_tool("Recadrage automatique.py", extra_env={
                "FORCE_CROP_SIZE": f"{w}x{h}",
                "FORCE_CROP_SCOPE": "selected" if selected else "folder",
                "FORCE_CROP_FIT": "1" if fit_switch.value else "0",
                "FORCE_CROP_FITIN": "1" if fitin_switch.value else "0",
                "FORCE_CROP_CENTER": "1" if center_switch.value else "0",
                "FORCE_CROP_WHITE_BORDER":
                    "1" if white_border_switch.value else "0",
            })

        # ENTER valide (retour user).
        for _f in (width_field, height_field):
            _f.on_submit = _confirm

        dlg = _dialog(
            title=ft.Text("Recadrage automatique — format", size=CONSTANTS.TEXT_SM,
                         color=WHITE),
            content=ft.Column([
                fmt_dd,
                ft.Container(
                    content=ft.Column([manual_switch,
                                       ft.Row([width_field, height_field],
                                              spacing=8)]),
                    border=ft.Border.all(1, GREY), border_radius=8,
                    padding=10),
                ft.Row([fit_switch, center_switch], spacing=8),
                fitin_switch,
                white_border_switch, scope_text,
            ], spacing=12, tight=True, width=380),
            actions=[_dlg_btn("Annuler", "cancel", on_click=_cancel),
                     _dlg_btn("Lancer", "primary", on_click=_confirm)],
        )
        ui_helpers.show_dialog(page, dlg)

    async def _sync_two_folders(event=None):
        """Comme Dashboard.pyw:9692-9782 (_sync_two_folders) : synchronise
        le dossier courant avec un 2e dossier choisi (sous-dossiers
        inclus). Pour chaque fichier, la version la plus récente (mtime)
        est copiée du côté qui ne l'a pas ou qui a une version plus
        ancienne. Aucun fichier n'est jamais supprimé."""
        folder_a = state["folder"]
        if not folder_a:
            _log_to_terminal("[ERREUR] Aucun dossier ouvert à synchroniser", RED)
            return

        # Panneau fermé et fenêtre ramenée au premier plan AVANT le
        # sélecteur de dossier natif (retour user : sur Windows, ce
        # sélecteur peut s'ouvrir masqué derrière la fenêtre principale —
        # tout semble figé (panneau Actions toujours affiché, bouton
        # Fermer inerte) pendant plusieurs minutes, le temps que
        # l'utilisateur retrouve la boîte de dialogue cachée. Situation
        # critique en présence d'un client (retour user).
        _close_actions()
        _log_to_terminal(
            "[...] Choisissez le second dossier à synchroniser…", ORANGE)
        try:
            await page.window.to_front()
        except Exception:
            pass
        folder_b = await ft.FilePicker().get_directory_path(
            dialog_title="Choisir le 2e dossier à synchroniser")
        if not folder_b:
            _log_to_terminal("[INFO] Synchronisation annulée", LIGHT_GREY)
            return
        folder_a = os.path.normpath(folder_a)
        folder_b = os.path.normpath(folder_b)
        if folder_a.lower() == folder_b.lower():
            _log_to_terminal("[ERREUR] Les 2 dossiers sont identiques", RED)
            return

        def _collect_files(src_root, dst_root):
            tasks = []
            for src_dir, _dirs, files in os.walk(src_root):
                rel = os.path.relpath(src_dir, src_root)
                dst_dir = dst_root if rel == "." else os.path.join(dst_root, rel)
                for name in files:
                    if CONSTANTS.is_os_junk(name):
                        continue
                    tasks.append((os.path.join(src_dir, name), dst_dir,
                                  os.path.join(dst_dir, name), name))
            return tasks

        def _do_sync():
            tasks = _collect_files(folder_a, folder_b) + _collect_files(folder_b, folder_a)
            total = len(tasks)
            _log_to_terminal(f"[...] {total} fichier(s) à comparer…", ORANGE)

            progress_text = ft.Text("", size=CONSTANTS.TERMINAL_FONT_SIZE,
                                    color=BLUE, font_family="monospace")
            _terminal_add(progress_text)

            copied = 0
            errors = []
            last_update = 0
            for i, (src_path, dst_dir, dst_path, name) in enumerate(tasks, start=1):
                now = time.time()
                if now - last_update >= 0.1 or i == total:
                    last_update = now
                    _terminal_set(progress_text, f"[{i}/{total}] {name}")
                try:
                    if not os.path.exists(dst_path) or (
                            os.path.getmtime(src_path) > os.path.getmtime(dst_path)):
                        os.makedirs(dst_dir, exist_ok=True)
                        shutil.copy2(src_path, dst_path)
                        copied += 1
                except Exception as err:
                    errors.append(f"{name}: {err}")

            if copied:
                _log_to_terminal(f"[OK] {copied} fichier(s) synchronisé(s)", GREEN)
            else:
                _log_to_terminal("[OK] Dossiers déjà synchronisés", BLUE)
            for err in errors:
                _log_to_terminal(f"[ERREUR] {err}", RED)
            _navigate(folder_a)

        _log_to_terminal(f"[...] Synchronisation avec {folder_b} en cours…", ORANGE)
        threading.Thread(target=_do_sync, daemon=True).start()

    # (label, icône, couleur, handler)
    # Catégories = les regroupements du flux de travail réel (cf. mémoire
    # project_business_workflow), pas les intitulés génériques de la
    # maquette (celle-ci utilisait des actions fictives) — Bluetooth et
    # Imprimer n'y sont plus : remontés dans la barre de titre (accès global).
    # Reprend les handlers des boutons de la barre de recherche et de la
    # barre d'outils fichiers (retour user : clic droit → Actions est
    # parfois plus pratique/habituel que ces icônes) — mêmes lambdas,
    # donc mêmes garde-fous de sélection déjà en place. Rangée d'icônes
    # seules (sans texte), Imprimer/Nombre d'impressions déplacés juste
    # avant Supprimer dans la liste texte ci-dessous (retour user).
    _fichier_icon_actions = [
        # JAUNE comme les autres icônes/actions liées aux dossiers (icône
        # de dossier, "Créer un dossier") — n'agit que sur un seul dossier
        # sélectionné (garde dans _open_folder_new_tab).
        ("Ouvrir dans un nouvel onglet", ft.Icons.TAB_OUTLINED, YELLOW,
         lambda e: _open_folder_new_tab_from_menu()),
        None,
        ("Renommer", ft.Icons.DRIVE_FILE_RENAME_OUTLINE, BLUE_DARK,
         renommer_btn.on_click),
        ("Copier", ft.Icons.CONTENT_COPY, BLUE, copier_btn.on_click),
        # Ces entrées déclenchent EXACTEMENT le même handler que les
        # boutons de la barre d'outils (couper/coller/zipper) : elles
        # doivent en porter la couleur, sinon la même action a deux
        # identités selon l'endroit où on la lance. Coller fait exception
        # (HOVER_YELLOW au lieu de BLEU) : demandé tel quel par Charles
        # pour le distinguer visuellement des autres actions presse-papiers.
        ("Couper", ft.Icons.CONTENT_CUT, BLUE, couper_btn.on_click),
        ("Coller", ft.Icons.CONTENT_PASTE, HOVER_YELLOW, coller_btn.on_click),
        ("Propriétés", ft.Icons.INFO_OUTLINE, BLUE,
         proprietes_btn.on_click),
        None,
        ("Pivoter 90° gauche", ft.Icons.ROTATE_LEFT, GREEN,
         lambda e: _run_action(_do_rotate, list(selected), 90)),
        ("Pivoter 90° droite", ft.Icons.ROTATE_RIGHT, GREEN,
         lambda e: _run_action(_do_rotate, list(selected), -90)),
        ("Pivoter 180°", ft.Icons.SCREEN_ROTATION, GREEN,
         lambda e: _run_action(_do_rotate, list(selected), 180)),
    ]
    # Sur la même rangée d'icônes que le reste, à la fin (retour user) —
    # plus de ListTile séparée pour Fichier.
    _fichier_icon_actions += [
        None,
        # Couleurs distinctes de Zipper (orange) juste à côté (retour user).
        ("Imprimer", ft.Icons.PRINT_OUTLINED, CARAMEL, _launch_print),
        ("Nombre d'impressions", ft.Icons.NUMBERS, CARAMEL,
         lambda e: _run_action(_set_print_count, list(selected))),
        None,
        # Zipper et IA juste avant la corbeille, comme dans la barre
        # d'outils de Hub (retour user).
        ("Zipper", ft.Icons.FOLDER_ZIP_OUTLINED, ORANGE,
         zipper_btn.on_click),
        ("Partager le lien", ft.Icons.LINK, BLUE,
         lambda e: _run_action(_share_link, list(selected))),
        ("Envoyer par mail", ft.Icons.MAIL_OUTLINE, MAGENTA,
         lambda e: _run_action(_mail_selected, list(selected))),
        ("Ajouter à une tâche", ft.Icons.TASK_OUTLINED, MINT,
         lambda e: _run_action(_task_selected, list(selected))),
        ("Ajouter à l'IA", ft.Icons.SMART_TOY_OUTLINED, YELLOW,
         ajouter_ia_btn.on_click),
        ("Supprimer", ft.Icons.DELETE_OUTLINE, RED,
         supprimer_btn.on_click),
        None,
        # Réservé à Charles : discret, en fin de rangée.
        ("Envoyer à Claude", ft.Icons.TERMINAL, LIGHT_GREY,
         lambda e: _send_to_claude()),
    ]
    # Pas d'entrée "Importer depuis téléphone" ici : le téléphone apparaît
    # dans le volet "Périphériques" du menu Ouvrir, au même endroit que les
    # clés USB et les cartes SD, ce qui est là où on le cherche (retour
    # user 2026-08-07). Cf. _phone_row.
    def _share_link(paths=()):
        """Lien fichiers.studiocleuze.be (Pi, Cloudflare Tunnel), nom
        nettoyé pour une URL. Déjà dans un dossier "partage" : renommé
        sur place. Ailleurs : envoyé par SFTP (Tailscale) dans
        ~/partage du Pi — même code sur Mac et Windows."""
        import unicodedata
        files = [p for p in paths if os.path.isfile(p)]
        if not files:
            _log_to_terminal("⚠ Sélectionne un fichier.", YELLOW)
            return

        def _clean(p):
            name = unicodedata.normalize("NFKD", os.path.basename(p))
            name = "".join(c for c in name if not unicodedata.combining(c))
            return re.sub(r"['’`\"]", "", name).replace(" ", "_")

        def _work():
            pi = next(s for s in CONSTANTS.SSH_SERVERS
                      if s["host"] == "pictorsomni")
            links, sftp, client = [], None, None
            try:
                for p in files:
                    name = _clean(p)
                    if os.path.basename(os.path.dirname(p)) == "partage":
                        target = os.path.join(os.path.dirname(p), name)
                        if target != p:
                            if os.path.exists(target):
                                _log_to_terminal(
                                    f"[ERREUR] {name} existe déjà.", RED)
                                continue
                            os.rename(p, target)
                    else:
                        if sftp is None:
                            import paramiko
                            pwd = _ai_get_credential(pi["host"],
                                                     pi["username"])
                            if pwd is None:
                                return
                            client = paramiko.SSHClient()
                            client.set_missing_host_key_policy(
                                paramiko.AutoAddPolicy())
                            client.connect(pi["host"],
                                           username=pi["username"],
                                           password=pwd, timeout=15)
                            sftp = client.open_sftp()
                        _log_to_terminal(f"Envoi de {name}…", BLUE)
                        sftp.put(p, f"partage/{name}")
                    links.append(f"https://fichiers.studiocleuze.be/{name}")
            except Exception as exc:
                _log_to_terminal(f"[ERREUR] Partage : {exc}", RED)
            finally:
                if client is not None:
                    client.close()
            if links:
                _liste_copy("\n".join(links))
                for link in links:
                    _log_to_terminal(f"[OK] Lien copié : {link}", GREEN)

            async def _refresh():
                _refresh_folder()
            _run_task(_refresh)

        threading.Thread(target=_work, daemon=True).start()

    def _pdf_vers_idml(paths=()):
        """PDF/Word sélectionnés -> idml/ (Affinity : vrais blocs)."""
        pdfs = [p for p in paths
                if p.lower().endswith((".pdf", ".docx", ".doc"))]
        if not pdfs:
            _log_to_terminal("⚠ Sélectionne un PDF ou un Word.", YELLOW)
            return

        def _work():
            import pdf_vers_idml
            for p in pdfs:
                try:
                    out = pdf_vers_idml.convert(p)
                    msg, col = f"[OK] {os.path.basename(out)} créé.", GREEN
                except Exception as exc:
                    msg, col = f"[ERREUR] {os.path.basename(p)} : {exc}", RED
                _log_to_terminal(msg, col)

            async def _refresh():
                _refresh_folder()
            _run_task(_refresh)

        threading.Thread(target=_work, daemon=True).start()

    def _vectorize_selected(e=None):
        """SVG en calques (Gemini NB3) pour toute image sélectionnée,
        pas seulement celles de la galerie IA (retour user). Le SVG est
        écrit à côté de l'image."""
        paths = [p for p in selected if os.path.splitext(p)[1].lower()
                 in CONSTANTS.ROTATABLE_EXTS]
        if not paths:
            _log_to_terminal("Sélectionne d'abord une image", YELLOW)
            return
        _close_actions()

        def _work():
            from ai_tools import nb3_tool
            for i, src in enumerate(paths, 1):
                _log_to_terminal(f"Image {i} sur {len(paths)}")
                try:
                    with open(src, "rb") as f:
                        results = nb3_tool("svg", f.read())
                except Exception as exc:
                    _log_to_terminal(f"[ERREUR] SVG : {exc}", RED)
                    continue
                base = os.path.splitext(src)[0]
                for j, (data, ext) in enumerate(results):
                    with open(f"{base}{'_' + str(j) if j else ''}{ext}",
                              "wb") as f:
                        f.write(data)
            _log_to_terminal("[OK] Vectorisation terminée", GREEN)

            async def _refresh():
                _refresh_folder()
            _run_task(_refresh)
        _run_bg_action("Vectorisation", _work)

    _ACTION_CATEGORIES = [
        ("Fichier", _fichier_icon_actions),
        ("Préparation", [
            ("Conversion JPG", ft.Icons.IMAGE_OUTLINED, BLUE,
             lambda e: _launch_conversion("jpg")),
            ("Conversion PNG", ft.Icons.IMAGE_OUTLINED, BLUE,
             lambda e: _launch_conversion("png")),
            ("PDF ou Word vers IDML", ft.Icons.PICTURE_AS_PDF_OUTLINED, BLUE,
             lambda e: _run_action(_pdf_vers_idml, list(selected))),
            ("Séparer RAW et JPG", ft.Icons.HIDE_IMAGE_OUTLINED, BLUE,
             lambda e: _launch_tool("Séparer RAW et JPG.py")),
            ("Transfert vers TEMP", ft.Icons.DRIVE_FILE_MOVE_OUTLINED, BLUE,
             lambda e: _launch_transfert_temp(e)),
            ("Rassembler sous-dossiers vers TEMP",
             ft.Icons.DRIVE_FOLDER_UPLOAD_OUTLINED, BLUE, _gather_subfolders),
            ("Rassembler INBOX par taille", ft.Icons.PHOTO_SIZE_SELECT_LARGE,
             BLUE, lambda e: _launch_tool("Rassembler INBOX.py")),
        ]),
        ("Renommage", [
            ("Renommer séquence", ft.Icons.SORT_BY_ALPHA, BLUE,
             _launch_renommer_sequence),
            ("Renuméroter", ft.Icons.FORMAT_LIST_NUMBERED, BLUE,
             lambda e: _launch_tool("Renuméroter.py")),
            ("Nettoyer noms Topaz", ft.Icons.DRIVE_FILE_RENAME_OUTLINE,
             BLUE, lambda e: _launch_tool("Nettoyer noms Topaz.py")),
            ("Retirer _OK", ft.Icons.LABEL_OFF_OUTLINED, BLUE,
             lambda e: _launch_tool("Retirer OK.py")),
        ]),
        # Ces quatre-là sont des copies vers un dossier : BLEU comme les
        # autres copies. Le JAUNE qu'elles portaient sert partout ailleurs
        # à désigner un dossier/fichier (icône de dossier, étoile favori),
        # jamais une action.
        ("Sélection", [
            ("Déplacer sélection → SELECTION", ft.Icons.FOLDER_COPY_OUTLINED, BLUE,
             _launch_copy_to_selection),
            ("Déplacer RAW → SELECTION", ft.Icons.IMAGE_SEARCH_OUTLINED, BLUE,
             lambda e: _launch_tool("Copier NEFs sélection.py")),
            ("Copier selon score IA → SELECTION",
             ft.Icons.WORKSPACE_PREMIUM_OUTLINED, BLUE, _launch_copy_scored),
            ("Fichiers identiques", ft.Icons.CONTENT_COPY, BLUE,
             lambda e: _launch_tool("Fichiers identiques.py")),
            ("Comparaison", ft.Icons.COMPARE_OUTLINED, BLUE,
             _launch_comparaison),
        ]),
        ("Kiosque", [
            ("Kiosque", ft.Icons.STOREFRONT_OUTLINED, ORANGE, _launch_kiosk),
        ]),
        ("Recadrage", [
            ("Recadrage manuel", ft.Icons.CROP_FREE, RED,
             recadrage_manuel_btn.on_click),
            ("Recadrage automatique", ft.Icons.CROP, RED,
             recadrage_auto_btn.on_click),
            ("2 en 1", ft.CupertinoIcons.SQUARE_SPLIT_2X1, RED,
             two_en_un_btn.on_click),
        ]),
        ("Retouche", [
            ("Retouche photo", ft.Icons.TUNE, YELLOW,
             lambda e: _launch_tool("Retouche photo.pyw")),
            ("Vectoriser (SVG)", ft.Icons.POLYLINE_OUTLINED, YELLOW,
             _vectorize_selected),
        ]),
        ("Montage", [
            ("Montage collage", ft.Icons.GRID_VIEW_OUTLINED, VIOLET,
             _launch_montage_collage),
        ]),
        ("Export & livrables", [
            ("Nettoyer métadonnées", ft.Icons.CLEANING_SERVICES_OUTLINED,
             ORANGE,
             lambda e: _launch_tool("Nettoyer metadonnées.py")),
            ("Redimensionner", ft.Icons.PHOTO_SIZE_SELECT_LARGE_OUTLINED, ORANGE,
             _launch_redimensionner),
            ("Redimensionner filigrane", ft.Icons.BRANDING_WATERMARK_OUTLINED,
             ORANGE, _launch_redimensionner_filigrane),
            ("Images en PDF", ft.Icons.PICTURE_AS_PDF_OUTLINED, ORANGE,
             _launch_images_en_pdf),
            ("Livret", ft.Icons.MENU_BOOK_OUTLINED, ORANGE,
             _launch_livret),
            ("Fiche commande", ft.Icons.RECEIPT_LONG_OUTLINED, ORANGE,
             lambda e: _launch_tool("Fiche commande.pyw")),
            # Icône d'urne : Remerciements sert aux faire-part de décès,
            # c'est le repère visuel que Charles reconnaît dans le menu.
            # Ne PAS « corriger » en icône cadeau/carte (retour user).
            ("Remerciements", ft.CupertinoIcons.BIN_XMARK_FILL, ORANGE,
             lambda e: _launch_tool("Remerciements.py")),
        ]),
        ("Maintenance", [
            ("Nettoyer anciens fichiers (> 60 jours)", ft.Icons.AUTO_DELETE,
             RED, lambda e: _launch_tool(
                 "Nettoyer anciens fichiers.py", is_local=True)),
            # COLOR_HOVER_YELLOW est un jeton de SURVOL, pas une couleur
            # d'icône : détourné ici, il rendait cette ligne unique dans
            # tout le panneau sans que ça veuille dire quoi que ce soit.
            ("Synchroniser avec un autre dossier", ft.Icons.SYNC, BLUE,
             lambda e: _run_task(_sync_two_folders, e)),
        ]),
    ]

    def _action_row(label, icon, color, handler, trailing=None):
        # Ligne de liste (ft.ListTile) plutôt qu'une carte en grille : plus
        # aucun calcul de colonnes/aspect ratio à faire tenir juste, fiable
        # quelle que soit la largeur — la grille précédente n'a jamais
        # correctement rendu ses hauteurs (retour user, plusieurs essais).
        # Pas de zébrage : GREY est aussi la couleur de survol, une ligne
        # sur deux paraîtrait survolée (retour user).
        return ft.ListTile(
            leading=ft.Icon(icon, color=color, size=CONSTANTS.ICON_LG),
            title=ft.Text(label, size=CONSTANTS.TEXT_SM, color=WHITE),
            trailing=trailing,
            on_click=handler, hover_color=GREY,
            content_padding=ft.Padding(left=8, top=4, right=8, bottom=4),
        )

    def _category_header(label, accent):
        # En-tête de catégorie : titre en capitales dans la couleur
        # d'accent, sur un fond très légèrement teinté de cette couleur,
        # coins arrondis — le libellé se détache nettement du fond DARK
        # de l'overlay et chaque catégorie se distingue de la suivante
        # (retour user). Même traitement que les sections de Retouche
        # par lot.
        # Barre colorée + titre, même look que les onglets et les
        # bandeaux Terminal / Bloc-notes (retour user).
        return ft.Column([
            ft.Container(height=4, bgcolor=accent, border_radius=2),
            ft.Container(
                content=ft.Text(label, size=CONSTANTS.TEXT_SM + 3,
                                color=accent, weight=ft.FontWeight.W_500),
                padding=ft.Padding(2, 2, 0, 0)),
        ], spacing=4, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)

    def _category_block(header, body, accent):
        # Filet vertical à gauche dans la couleur d'accent : relie
        # visuellement l'en-tête et ses lignes, et sépare la catégorie
        # de la précédente.
        return ft.Container(
            content=ft.Column([header, body], spacing=6,
                              horizontal_alignment=(
                                  ft.CrossAxisAlignment.STRETCH)),
        )

    _icon_btns = {}

    def _icon_row(tools):
        # Rangée d'icônes seules (sans texte) pour les actions fichier
        # les plus fréquentes — évite une longue liste de ListTile pour
        # ce qui est déjà reconnaissable à l'icône (retour user).
        # None = séparateur vertical.
        # Trop d'icônes pour une ligne : deux lignes centrées de largeur
        # proche, coupées au séparateur le plus près du milieu (retour
        # user).
        total = sum(t is not None for t in tools)
        cut, count, best = None, 0, total
        for i, t in enumerate(tools):
            if t is None:
                if total > 12 and abs(total - 2 * count) < best:
                    cut, best = i, abs(total - 2 * count)
            else:
                count += 1
        lines, row = [], []
        for i, t in enumerate(tools):
            if i == cut:
                lines.append(row)
                row = []
                continue
            if t is None:
                row.append(ft.Container(
                    ft.VerticalDivider(color=LIGHT_GREY), height=32))
                if row[0] is not row[-1] and len(row) == 2:
                    _icon_btns["sep_after_first"] = row[-1]
                continue
            _icon_btns[t[0]] = ft.IconButton(
                t[1], icon_color=t[2], icon_size=CONSTANTS.ICON_LG,
                tooltip=t[0], on_click=t[3])
            row.append(_icon_btns[t[0]])
        lines.append(row)
        return ft.Row([ft.Column(
            [ft.Row(r, spacing=0, tight=True) for r in lines], spacing=4,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER)],
            alignment=ft.MainAxisAlignment.CENTER)

    # Une couleur par catégorie, fixée ici plutôt que déduite de la 1re
    # action : deux catégories voisines partageaient souvent la couleur
    # de leurs outils (Préparation/Sélection en bleu, Retouche/Montage en
    # violet...) et se distinguaient mal l'une de l'autre (retour user).
    # Choisies pour qu'aucune catégorie adjacente ne partage sa couleur.
    _ACTION_CATEGORY_COLORS = {
        "Fichier": BLUE,
        "Préparation": VIOLET,
        "Sélection": GREEN,
        "Kiosque": CARAMEL,
        "Renommage": BLUE_DARK,
        "Recadrage": RED,
        "Retouche": YELLOW,
        "Montage": PINK,
        "Export & livrables": ORANGE,
        "Maintenance": LIGHT_GREY,
    }

    def _mail_selected(paths):
        files = [p for p in paths if os.path.isfile(p)]
        if files:
            _mails["new_mail"](files=files)

    def _task_selected(paths):
        """Joint les fichiers sélectionnés à une tâche choisie dans la
        liste des tâches en cours (retour user)."""
        files = [p for p in paths if os.path.isfile(p)]
        # Plus récentes d'abord (retour user).
        rows = sorted((r for r in kanban_state["rows"]
                       if r.get("etat") != "Terminé"),
                      key=lambda r: r.get("cree_le") or "", reverse=True)
        if not files or not rows:
            return

        def _pick(row):
            dlg.open = False
            page.update()

            def work():
                for p in files:
                    with open(p, "rb") as f:
                        hub_sync.file_req("PUT", row["page_id"],
                                          os.path.basename(p), f.read(),
                                          timeout=300)
                _log_to_terminal(
                    f"[Tâches] {len(files)} fichier(s) → {row['demande']}",
                    MINT)
            threading.Thread(target=work, daemon=True).start()

        dlg = ft.AlertDialog(
            modal=True,
            title=ft.Text("Ajouter à une tâche", color=WHITE),
            bgcolor=DARK,
            content=ft.Container(width=520, height=480, content=ft.ListView(
                [ft.ListTile(
                    title=ft.Text(r["demande"] or "Sans titre",
                                  color=WHITE, weight=ft.FontWeight.BOLD),
                    subtitle=ft.Text(r.get("etat", ""), color=MINT),
                    on_click=lambda e, r=r: _pick(r)) for r in rows])),
            actions=[ft.TextButton("Annuler", on_click=lambda e: (
                setattr(dlg, "open", False), page.update()))])
        ui_helpers.show_dialog(page, dlg)

    def _action_category(label, tools):
        # GREY sur le fond DARK de l'overlay est quasi illisible, deux
        # gris trop proches en luminance — cf. retour user.
        accent = _ACTION_CATEGORY_COLORS.get(
            label, tools[0][2] if tools else BLUE)
        if label == "Fichier":
            # Fichier garde la couleur propre à chaque action (Coller,
            # Renommer, rotations...), trop d'actions différentes pour
            # qu'un seul accent reste lisible (retour user).
            body = _icon_row(tools)
        else:
            body = ft.Column(
                [_action_row(t[0], t[1], accent,
                             _count_action(t[0], t[3])) for t in tools],
                spacing=0)
        return _category_block(_category_header(label, accent), body, accent)

    # "Ouvrir avec" — ex-menu clic-droit (cf. _with_ctx_menu), déplacé ici
    # car le clic droit ouvre désormais ce panneau au lieu d'un menu dédié.
    # Catégorie reconstruite à chaque ouverture (_open_actions) : la liste
    # de programmes vient d'open_with.json, modifiable via "Ajouter un
    # programme..." -> doit refléter les ajouts sans relancer le Hub.
    _open_with_category_col = ft.Column(spacing=6)

    def _remove_open_with_program(prog, event=None):
        programs = [p for p in _load_open_with_programs()
                   if not (p.get("label") == prog.get("label")
                           and p.get("exe") == prog.get("exe"))]
        _save_open_with_programs(programs)
        _rebuild_open_with_category()
        page.update()

    def _rebuild_open_with_category():
        rows = [
            _action_row(
                f"Ouvrir avec {p['label']}", ft.Icons.OPEN_IN_NEW, BLUE,
                lambda e, p=p: _run_action(_open_files_with, p, list(selected))
                               if selected else None,
                trailing=ft.IconButton(
                    ft.Icons.CLOSE, icon_color=RED,
                    icon_size=CONSTANTS.ICON_SM,
                    tooltip=f"Supprimer {p['label']}",
                    on_click=lambda e, p=p: _remove_open_with_program(p)))
            for p in _load_open_with_programs()
        ]
        rows.append(_action_row("Ajouter un programme...", ft.Icons.ADD,
                                GREEN, lambda e: _add_open_with_program()))
        _open_with_category_col.controls = [
            _category_block(
                _category_header("Ouvrir avec", BLUE),
                ft.Column(rows, spacing=0), BLUE),
        ]

    _rebuild_open_with_category()

    # Overlay en demi-largeur (retour user : le plein écran gaspillait
    # l'espace) — un Row avec deux enfants `expand=1` se partage 50/50 et
    # reste correct au redimensionnement, pas besoin de recalculer une
    # largeur en pixels. Le fond gauche est cliquable pour fermer (« tap
    # outside »), comme un vrai overlay/drawer.
    # Filtre (audit : Fiche commande, Recadrage… tout en bas de la liste).
    # On tape « fic », Entrée lance la première action trouvée.
    def _fold(text):
        return "".join(c for c in unicodedata.normalize("NFD", text.lower())
                       if not unicodedata.combining(c))

    def _actions_matches():
        q = _fold(actions_filter.value or "")
        return [t for _, tools in _ACTION_CATEGORIES for t in tools
                if t and q in _fold(t[0])]

    # Suggestions : outils adaptés à la sélection, triés par usage
    # (compteur persistant, incrémenté à chaque clic dans le panneau).
    _ACTION_USAGE_FILE = CONSTANTS.state_file(".action_usage.json")
    try:
        with open(_ACTION_USAGE_FILE, encoding="utf-8") as f:
            _action_usage = json.load(f)
    except (OSError, ValueError):
        _action_usage = {}

    def _count_action(label, handler):
        def _run(e):
            # Instant du dernier usage (plus un compteur) : suggestions =
            # ce qui sert au projet en cours (retour user).
            _action_usage[label] = time.time()
            try:
                with open(_ACTION_USAGE_FILE, "w", encoding="utf-8") as f:
                    json.dump(_action_usage, f)
            except OSError:
                pass
            return handler(e)
        return _run

    # Seulement ce qui n'est pas déjà visible d'emblée : Fichier,
    # Préparation et Renommer séquence sont exclus (retour user).
    _SUGGESTIONS = {
        "image": ["Retouche photo", "Redimensionner", "Recadrage manuel",
                  "Nettoyer métadonnées", "Redimensionner filigrane"],
        "images": ["Retouche photo", "Recadrage manuel", "Montage collage",
                   "Images en PDF", "Redimensionner",
                   "Redimensionner filigrane"],
        "pdf": [],
        "folder": ["Synchroniser avec un autre dossier"],
        "raw": ["Déplacer RAW → SELECTION", "Fichiers identiques"],
        "none": [],
    }

    def _selection_kind():
        paths = list(selected)
        if not paths:
            # Rien de sélectionné : on juge sur le contenu du dossier
            # (retour user : la liste fixe « INBOX » n'avait aucun sens
            # dans un dossier de projet).
            folder = state["folder"] or ""
            try:
                paths = [os.path.join(folder, f) for f in os.listdir(folder)
                         if os.path.isfile(os.path.join(folder, f))]
            except OSError:
                return "none"
            exts = {os.path.splitext(p)[1].lower() for p in paths}
            if exts & CONSTANTS.RAW_EXTS:
                return "raw"
            if exts & CONSTANTS.ROTATABLE_EXTS:
                return "images"
            return "none"
        if any(os.path.isdir(p) for p in paths):
            return "folder"
        exts = {os.path.splitext(p)[1].lower() for p in paths}
        if exts <= {".pdf", ".doc", ".docx"}:
            return "pdf"
        if exts <= CONSTANTS.ROTATABLE_EXTS | CONSTANTS.RAW_EXTS:
            return "images" if len(paths) > 1 else "image"
        return "none"

    def _suggestion_category():
        by_name = {t[0]: t for _, tools in _ACTION_CATEGORIES
                   for t in tools if t}
        # Pas de doublon avec Fichier, juste au-dessus (retour user).
        in_fichier = {t[0] for t in _fichier_icon_actions if t}
        # Ni Préparation, déjà visible sans défiler (retour user).
        in_fichier |= {t[0] for label, tools in _ACTION_CATEGORIES
                       if label == "Préparation" for t in tools if t}
        in_fichier.add("Renommer séquence")
        # Utilisées ces 3 dernières heures d'abord (le projet en cours),
        # puis les classiques du type de sélection (retour user : le
        # compteur global donnait des suggestions au hasard).
        # Récentes seulement si adaptées au contenu (retour user).
        kind = _selection_kind()
        fits = _SUGGESTIONS[kind]
        recent = sorted((n for n, t in _action_usage.items()
                         if t > time.time() - 3 * 3600 and n in fits),
                        key=lambda n: -_action_usage[n])
        names = [n for n in dict.fromkeys(recent + fits)
                 if n in by_name and n not in in_fichier]
        # Mêmes icônes que Fichier (retour user).
        tools = [(n, by_name[n][1], by_name[n][2],
                  _count_action(n, by_name[n][3])) for n in names[:6]]
        # Images : programmes « Ouvrir avec » aussi (Infinity…, retour
        # user).
        # PDF : seulement les programmes qui savent les ouvrir, reconnus
        # au nom (retour user : Affinity).
        # ponytail: liste de noms en dur, un réglage par programme si
        # d'autres logiciels PDF arrivent.
        pdf_ok = ("affinity", "acrobat", "illustrator", "indesign")
        if kind in ("image", "images", "pdf") and selected:
            tools += [
                (f"Ouvrir avec {p['label']}", ft.Icons.OPEN_IN_NEW, BLUE,
                 lambda e, p=p: _run_action(_open_files_with, p,
                                            list(selected)))
                for p in _load_open_with_programs()
                if kind != "pdf" or any(k in p["label"].lower()
                                        for k in pdf_ok)]
        if not tools:
            return ft.Container()
        return _category_block(_category_header("Suggestions", MINT),
                               _icon_row(tools), MINT)

    def _actions_all():
        # Fichier toujours tout en haut (retour user).
        cats = [_action_category(label, tools)
                for label, tools in _ACTION_CATEGORIES]
        return cats[:1] + [_suggestion_category()] + cats[1:] + [
            _open_with_category_col]

    def _actions_filter_change(e=None):
        if (actions_filter.value or "").strip():
            _actions_list.controls = [
                _action_row(t[0], t[1], t[2], t[3])
                for t in _actions_matches()]
        else:
            _actions_list.controls = _actions_all()
        _actions_list.update()

    def _actions_filter_submit(e):
        hits = _actions_matches()
        if (actions_filter.value or "").strip() and hits:
            hits[0][3](e)

    actions_filter = ft.TextField(
        hint_text="Filtrer", dense=True, width=220, color=WHITE,
        bgcolor=DARK, border=CONSTANTS.input_border(ORANGE),
        prefix_icon=ft.Icons.SEARCH, on_change=_actions_filter_change,
        on_submit=_actions_filter_submit, on_focus=_suspend_kb,
        on_blur=_resume_kb)
    _actions_list = ft.Column(_actions_all(), spacing=20,
                              scroll=ft.ScrollMode.AUTO, expand=True)

    actions_panel = ft.Container(
        content=ft.Column([
            ft.Container(height=6, bgcolor=ORANGE),
            ft.Container(
                content=ft.Row([
                    ft.Icon(ft.Icons.BOLT_OUTLINED, color=ORANGE,
                           size=CONSTANTS.ICON_SM),
                    ft.Text("Actions", size=CONSTANTS.TEXT_LG, color=ORANGE,
                           weight=ft.FontWeight.W_500, expand=True),
                    actions_filter,
                ], spacing=10),
                padding=ft.Padding(20, 16, 20, 16), bgcolor=BACKGROUND,
            ),
            ft.Divider(height=1, color=GREY),
            ft.Container(
                content=_actions_list,
                padding=20, expand=True,
            ),
        ], spacing=0, expand=True),
        bgcolor=DARK, width=760, border_radius=12,
        clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
        border=ft.Border.all(1, ui_helpers.CINE_ACCENT),
        shadow=ft.BoxShadow(blur_radius=28, spread_radius=1,
                            color=ft.Colors.with_opacity(
                                0.55, ui_helpers.CINE_ACCENT)),
        # Absorbe les clics dans le panneau (sinon ils fermeraient).
        on_click=lambda e: None, ink=False,
    )
    # Panneau centré, en retrait du haut et du bas, sur fond flouté
    # (retour user : effet « overlay » comme les dialogues).
    actions_overlay = ft.Stack([
        # Même flou que ui_helpers.busy_veil (retour user).
        ft.Container(ink=False, blur=10, left=0, top=0, right=0, bottom=0,
                     bgcolor=ft.Colors.with_opacity(0.3, "black")),
        # Clic à côté du panneau (marges comprises) = fermer (retour user).
        # GestureDetector, pas Container(on_click) : celui-ci ajoute un
        # voile de survol bleuté sur tout l'écran (retour user : halo qui
        # change selon la position de la souris).
        ft.GestureDetector(
            ft.Container(actions_panel, alignment=ft.Alignment(0, 0),
                         padding=ft.Padding(24, 60, 24, 60)),
            # Refermé sans action : la sélection reste (retour user).
            on_tap=lambda e: _close_actions(keep=True),
            left=0, top=0, right=0, bottom=0),
    ], expand=True)
    # Ajouté une fois, caché : l'ouvrir ne diffe plus toute la page
    # (gros dossiers en cours de miniatures : menu bloqué, retour user).
    actions_overlay.visible = False
    page.overlay.append(actions_overlay)

    def _open_folder_new_tab_from_menu():
        # Ferme Actions et vide la sélection du dossier parent AVANT de
        # mémoriser l'onglet : y revenir ne relance rien dessus.
        paths = list(selected)
        _close_actions()
        _open_folder_new_tab(paths)

    def _close_actions(event=None, keep=False):
        # Caché plutôt que retiré : update du seul panneau, pas de la
        # page entière (gros dossiers : ~1 s de diff par page.update).
        if actions_overlay.visible:
            actions_overlay.visible = False
            actions_overlay.update()
        # Action lancée : la sélection est vidée (chaque lanceur lit
        # `selected` avant). Simplement refermé (keep) : elle reste, pour
        # la compléter (retour user). Pas de _render() complet : voir
        # _clear_selection_visuals.
        if not keep:
            _clear_selection_visuals()
        _run_task(_focus_active_surface)

    def _run_action(fn, *args):
        # Ferme le panneau Actions AVANT de lancer quoi que ce soit — le
        # nom de l'action doit apparaître dans le terminal (avec la barre
        # de progression) une fois le panneau déjà retiré, jamais pendant
        # qu'il est encore affiché (retour user). `args` est capturé par
        # l'appelant AVANT cet appel (ex. list(selected)), puisque
        # _close_actions() vide `selected` — fn reçoit donc toujours les
        # bonnes données malgré la fermeture qui précède son exécution.
        #
        # Hub tourne en .pyw (pas de console) : une exception ici partait
        # avant dans le vide, sans aucun message ni sur la sortie standard
        # ni dans le terminal intégré — l'app semblait « plantée » alors
        # qu'elle avait juste échoué silencieusement (retour user). On
        # rend désormais toute erreur visible dans le terminal intégré.
        try:
            _close_actions()
            fn(*args)
        except Exception as exc:
            _log_to_terminal(f"[ERREUR] {fn.__name__} : {exc}", RED)
            try:
                page.update()
            except Exception:
                pass

    def _open_actions(event):
        _rebuild_open_with_category()   # reflète un programme ajouté entre-temps
        # Nouvel onglet : seulement si un dossier est explicitement sélectionné.
        # Liste reconstruite à chaque ouverture : les suggestions suivent
        # la sélection (les boutons icônes sont donc recréés aussi).
        actions_filter.value = ""
        _actions_list.controls = _actions_all()
        _icon_btns["Ouvrir dans un nouvel onglet"].visible = (
            _icon_btns["sep_after_first"].visible) = (
            len(selected) == 1 and os.path.isdir(selected[0]))
        # Flou d'arrière-plan coûteux sur des centaines de vignettes.
        actions_overlay.controls[0].blur = (
            10 if len(files_grid.controls) < 300 else None)
        actions_overlay.visible = True
        actions_overlay.update()
        # ponytail: pas de cascade ici, les lignes neuves de l'overlay
        # restaient invisibles (2e update perdue).
        page.run_task(actions_filter.focus)

    # ═════════════════════════════════════════════════════════════════════
    #  Terminal intégré — exécute une commande shell dans le dossier ouvert
    #  (même logique multiplateforme que Dashboard.pyw:4610-4666 : PowerShell
    #  sur Windows, zsh/bash ailleurs). Toute mise à jour UI passe par
    #  page.run_task (thread d'exécution -> cf. feedback_flet_rendering_gotchas
    #  point 5) ; ponytail : pas de debounce des mises à jour comme Dashboard
    #  (threading.Timer + lock), un run_task par ligne suffit à ce volume.
    # ═════════════════════════════════════════════════════════════════════
    terminal_output = ft.ListView(expand=True, spacing=2, auto_scroll=True)
    def _terminal_input_on_focus(event=None):
        _suspend_kb(event)
        _focused_input["name"] = "terminal"

    def _terminal_input_on_blur(event=None):
        _resume_kb(event)
        if _focused_input["name"] == "terminal":
            _focused_input["name"] = None
        _history_idx["terminal"] = None

    terminal_input = ft.TextField(
        hint_text="> Terminal", bgcolor=DARK,
        border=CONSTANTS.input_border(GREEN),
        color=WHITE,
        text_size=CONSTANTS.TERMINAL_FONT_SIZE, expand=True,
        content_padding=ft.Padding(10, 8, 10, 8),
        on_focus=_terminal_input_on_focus, on_blur=_terminal_input_on_blur)

    # Auto-affichage du terminal (retour user) : tout message y apparaissant
    # (action, copier/coller, outil lancé…) le fait apparaître, puis le
    # referme après quelques secondes de silence — même débounce que
    # _notes_autosave_after_delay (annule/relance un timer à chaque appel),
    # donc reste ouvert tant que des messages continuent d'arriver.
    # "pinned" = terminal ouvert manuellement (bouton Terminal) : reste
    # visible sans limite jusqu'à ce que l'utilisateur le referme lui-même,
    # après quoi l'auto-affichage/masquage reprend normalement.
    _terminal_autohide = {"task": None, "pinned": False}

    async def _terminal_autohide_after_delay(delay=None):
        await asyncio.sleep(
            delay if delay is not None else CONSTANTS.HUB_TERMINAL_AUTOHIDE_DELAY)
        terminal_panel.visible = False
        _sync_terminal_btn()
        page.update()

    def _show_terminal_and_schedule_hide(delay=None):
        # Sur l'onglet IA, ai_status_text/ai_progress_bar donnent déjà le
        # retour visuel — pas besoin du terminal en plus (retour user : il
        # « re-popait » à chaque étape de dictée). Un épinglage (manuel ou
        # _busy_start hors onglet IA) reste toujours prioritaire.
        if state["surface"] == "ia" and not _terminal_autohide["pinned"]:
            return
        if not terminal_panel.visible and shell_term.get("nudge"):
            shell_term["nudge"]()
        terminal_panel.visible = True
        _sync_terminal_btn()
        t = _terminal_autohide["task"]
        if t is not None and not t.done():
            t.cancel()
        if not _terminal_autohide["pinned"]:
            try:
                _terminal_autohide["task"] = _run_task(
                    _terminal_autohide_after_delay, delay)
            except RuntimeError:
                # Fenêtre déjà fermée (session détruite) : un thread
                # d'arrière-plan encore en cours essaie de mettre à jour
                # un panneau qui n'existe plus, rien à faire.
                pass

    # Compteur d'étapes en cours (enregistrement, transcription, attente de
    # réponse IA, lecture TTS…) : chaque étape s'annonce/se termine via
    # _busy_start/_busy_end plutôt que de figer pinned/la barre elle-même,
    # pour que des étapes qui s'enchaînent sans interruption gardent le
    # terminal ouvert en continu au lieu de clignoter fermé/rouvert entre
    # deux (retour user : un retour visuel pour CHAQUE étape, en continu).
    # L'épinglage forcé n'a de sens que si l'onglet IA n'est PAS affiché
    # (ai_status_text/ai_progress_bar donnent déjà le retour visuel sur cet
    # onglet, retour user) — _pinned_by_busy distingue "épinglé par nous"
    # de "épinglé manuellement" pour ne jamais écraser un épinglage user.
    _busy = {"count": 0, "was_pinned": False, "pinned_by_busy": False}

    def _busy_start():
        if _busy["count"] == 0:
            action_progress_bar.visible = True
            if state["surface"] != "ia":  # l'onglet IA a son statut
                _run_task(toasts.busy_start)
            try:
                page.update()
            except Exception:
                pass
        _busy["count"] += 1

    def _busy_end():
        _busy["count"] = max(0, _busy["count"] - 1)
        if _busy["count"] == 0:
            action_progress_bar.visible = False
            _run_task(toasts.busy_end)
            try:
                page.update()
            except Exception:
                pass

    _terminal_log_path = CONSTANTS.state_file(".hub_terminal.log")

    def _append_terminal_log(message):
        # Persisté en plus de l'affichage (retour user) : le panneau se vide
        # au bout de HUB_TERMINAL_MAX_LINES lignes et se ferme tout seul —
        # sans ce fichier, la trace d'un bug survenu avant qu'on la lise est
        # perdue.
        try:
            if (os.path.exists(_terminal_log_path)
                    and os.path.getsize(_terminal_log_path)
                    > CONSTANTS.HUB_TERMINAL_LOG_MAX_BYTES):
                # Ne garder que la deuxième moitié : inutile de conserver
                # tout l'historique, seules les dernières lignes servent à
                # comprendre un bug récent (retour user).
                with open(_terminal_log_path, "rb") as f:
                    f.seek(-CONSTANTS.HUB_TERMINAL_LOG_MAX_BYTES // 2, os.SEEK_END)
                    tail = f.read()
                with open(_terminal_log_path, "wb") as f:
                    f.write(tail)
            with open(_terminal_log_path, "a", encoding="utf-8") as f:
                f.write(f"{datetime.datetime.now().isoformat(timespec='seconds')} {message}\n")
        except Exception:
            pass

    def _terminal_add(ctrl):
        """Ajoute une ligne (ex. progression) au terminal depuis un thread
        de travail : passe par la boucle Flet comme _log_to_terminal —
        un append direct depuis le thread se croisait avec ses pop/clear
        (RangeError « 0..2: 4 » en supprimant un dossier, retour user)."""
        async def _do():
            terminal_output.controls.append(ctrl)
            if len(terminal_output.controls) > CONSTANTS.HUB_TERMINAL_MAX_LINES:
                terminal_output.controls.pop(0)
            page.update()
        try:
            _run_task(_do)
        except RuntimeError:
            pass

    def _terminal_set(ctrl, value):
        """Change le texte d'une ligne du terminal depuis un thread de
        travail, dans la boucle Flet (cf. _terminal_add) : la ligne peut
        avoir été retirée entre-temps par un clear/pop du terminal."""
        async def _do():
            ctrl.value = value
            if ctrl in terminal_output.controls:
                try:
                    page.update(ctrl)
                except Exception:
                    pass
        _run_task(_do)

    shell_term = {"term": None}   # vrai terminal (Hub compilé, cf. plus bas)
    toasts = hub_toasts.Toasts(page)

    def _log_to_terminal(message, color=None, clear=False):
        message = (message or "").strip()
        if not message:
            return
        _append_terminal_log(message)

        async def _do():
            if clear:
                # Chaque nouvelle action repart d'un terminal vide (retour
                # user) : l'historique complet reste de toute façon dans
                # _terminal_log_path ci-dessus, pas besoin de le garder
                # affiché en plus.
                terminal_output.controls.clear()
            terminal_output.controls.append(
                ft.Text(message, size=CONSTANTS.TERMINAL_FONT_SIZE,
                        color=color or WHITE, font_family="monospace",
                        selectable=True))
            if len(terminal_output.controls) > CONSTANTS.HUB_TERMINAL_MAX_LINES:
                terminal_output.controls.pop(0)
            page.update()
            # Messages en toasts (retour user) ; le terminal garde
            # l'historique et ne s'ouvre plus tout seul.
            # Lignes de décor (#####, ====, ───) : pas de toast.
            shown = message.strip("#=─━═-*_~ \t")
            if shown and not terminal_panel.visible:
                await toasts.show(shown, color)

        try:
            _run_task(_do)
        except RuntimeError:
            # Fenêtre déjà fermée (session détruite) : le message reste
            # dans _terminal_log_path ci-dessus, pas besoin de l'afficher.
            pass

    # Les fonctions _save_* sont au niveau module et ne voient pas
    # _log_to_terminal : on le leur branche ici, une fois pour toutes.
    _save_error_hook["fn"] = lambda msg: _log_to_terminal(msg, RED)

    def _export_terminal(to_notepad=False, event=None):
        text = re.sub(r"\x1b\[[0-9;]*m|\[[0-9;]*m", "", "\n".join(
            c.value for c in terminal_output.controls
            if isinstance(c, ft.Text) and c.value))
        if not text:
            return

        async def _copy():
            try:
                await ft.Clipboard().set(text)
                _log_to_terminal("[OK] Terminal copié dans le presse-papiers", BLUE)
            except Exception as exc:
                _log_to_terminal(f"[ERREUR] Copie terminal : {exc}", RED)
        _run_task(_copy)

        if to_notepad:
            current = notes_field.value or ""
            sep = ("\n\n" + "#" * CONSTANTS.AI_SEPARATOR_WIDTH + "\n\n"
                  if current.strip() else "")
            notes_field.value = current + sep + text
            _notes_save()
            if notes_is_preview["value"]:
                notes_preview.value = notes_field.value or ""
            _show_notes_panel()

    def _exec_terminal_command(command_text, sudo_password=None):
        cwd = state["folder"] or _APP_DIR
        _log_to_terminal(f"> {command_text}", YELLOW)
        if sudo_password is not None:
            # "-S" fait lire le mot de passe sur stdin plutôt que sur le
            # tty : seul moyen de le fournir sans l'exposer en argument de
            # commande (visible dans `ps`) ni dans les logs du terminal.
            rest = command_text.split(None, 1)
            command_text = "sudo -S " + (rest[1] if len(rest) > 1 else "")

        def _run():
            try:
                system = platform.system()
                if system == "Windows":
                    popen_kwargs = dict(
                        args=["powershell", "-NoProfile", "-NonInteractive",
                              "-Command", command_text],
                        shell=False)
                else:
                    shell_exe = ("/bin/zsh" if os.path.exists("/bin/zsh")
                                 else "/bin/bash")
                    popen_kwargs = dict(args=command_text, shell=True,
                                        executable=shell_exe)
                proc = subprocess.Popen(
                    **popen_kwargs, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.PIPE if sudo_password is not None else None,
                    text=True, encoding="utf-8",
                    errors="replace", cwd=cwd)
                if sudo_password is not None:
                    try:
                        proc.stdin.write(sudo_password + "\n")
                        proc.stdin.flush()
                    except Exception:
                        pass
                killed = {"value": False}

                def _kill_on_timeout():
                    if proc.poll() is None:
                        killed["value"] = True
                        proc.kill()
                        _log_to_terminal(
                            "[ERREUR] Commande interrompue (délai dépassé 30s)",
                            RED)

                watchdog = threading.Timer(30.0, _kill_on_timeout)
                watchdog.daemon = True
                watchdog.start()
                try:
                    had_output = False
                    for line in iter(proc.stdout.readline, ""):
                        if line.strip():
                            _log_to_terminal(line)
                            had_output = True
                    proc.wait()
                    if not killed["value"]:
                        if proc.returncode != 0:
                            _log_to_terminal(
                                f"[code retour {proc.returncode}]", RED)
                        elif not had_output:
                            _log_to_terminal("[aucun résultat]", GREY)
                finally:
                    watchdog.cancel()
            except FileNotFoundError:
                _log_to_terminal(f"[ERREUR] Dossier introuvable : {cwd}", RED)
            except Exception as error:
                _log_to_terminal(f"[ERREUR] {error}", RED)

        threading.Thread(target=_run, daemon=True).start()

    def _prompt_sudo_password(command_text):
        pwd_field = ft.TextField(
            hint_text="Mot de passe administrateur", password=True,
            can_reveal_password=True, autofocus=True, width=280,
            bgcolor=DARK, border=CONSTANTS.input_border(BLUE),
            text_size=CONSTANTS.TEXT_SM,
            height=CONSTANTS.HUB_DIALOG_FIELD_HEIGHT,
            content_padding=ft.Padding(8, 4, 8, 4))

        fired = {"done": False}

        def _cancel(event):
            dlg.open = False
            page.update()

        def _confirm(event):
            if fired["done"]:
                return
            fired["done"] = True
            pwd = pwd_field.value or ""
            pwd_field.value = ""
            dlg.open = False
            page.update()
            _exec_terminal_command(command_text, sudo_password=pwd)

        pwd_field.on_submit = _confirm
        dlg = _dialog(
            title=ft.Text("Mot de passe requis (sudo)", size=CONSTANTS.TEXT_SM, color=WHITE),
            content=pwd_field,
            actions=[
                _dlg_btn("Annuler", "cancel", on_click=_cancel),
                _dlg_btn("Exécuter", "primary", on_click=_confirm),
            ],
        )
        ui_helpers.show_dialog(page, dlg)
        _run_task(_focus_dialog_field, pwd_field)

    def _update_app(event=None):
        """Sauvegarde les fichiers utilisateur, git pull --rebase, vérifie
        les dépendances si requirements a changé, relance le Hub
        (cf. Dashboard.pyw:9792-10011, même logique de mise à jour)."""
        _log_to_terminal("Mise à jour en cours…", YELLOW)

        def _run_update():
            def run_git_command(*args):
                return subprocess.run(
                    ["git", *args], cwd=_APP_DIR, capture_output=True,
                    text=True, encoding="utf-8", errors="replace")

            user_data_filenames = [
                ".recent_folders.json", ".favorites.json",
                ".pip_cache.json", ".recadrage_auto_config.json",
            ]
            user_data_backups = {}
            for file_name in user_data_filenames:
                file_path = os.path.join(_APP_DIR, file_name)
                if os.path.isfile(file_path):
                    try:
                        with open(file_path, "r", encoding="utf-8") as f:
                            user_data_backups[file_name] = f.read()
                    except Exception:
                        pass

            def _restore_user_data_files():
                for file_name, content in user_data_backups.items():
                    file_path = os.path.join(_APP_DIR, file_name)
                    try:
                        with open(file_path, "w", encoding="utf-8") as f:
                            f.write(content)
                    except Exception:
                        pass

            try:
                stash_result = run_git_command("stash")
                had_local_changes = (
                    "No local changes" not in stash_result.stdout)

                git_pull_result = run_git_command(
                    "pull", "--rebase", "origin")
                github_output = ""
                if git_pull_result.returncode != 0:
                    # GitHub en panne : on passe par le Pi.
                    github_output = (git_pull_result.stdout
                                     + git_pull_result.stderr).strip()
                    run_git_command("rebase", "--abort")
                    git_pull_result = run_git_command(
                        "pull", "--rebase", auto_update.PI_REMOTE, "main")
                git_command_output = (
                    git_pull_result.stdout + git_pull_result.stderr).strip()
                if github_output and git_pull_result.returncode != 0:
                    git_command_output = (f"GitHub :\n{github_output}\n\n"
                                          f"Pi :\n{git_command_output}")

                if git_pull_result.returncode != 0:
                    if had_local_changes:
                        run_git_command("rebase", "--abort")
                        run_git_command("stash", "pop")
                    _restore_user_data_files()
                    _log_to_terminal(
                        f"[ERREUR] Erreur lors de la mise à jour.\n"
                        f"{git_command_output}", RED)
                    return

                if had_local_changes:
                    # "drop" jetait définitivement les modifs locales non
                    # listées dans user_data_filenames (ex. .notes.md,
                    # suivi par git malgré .gitignore) — perte de données
                    # constatée avec une clé API tapée dans le Bloc-notes
                    # (retour user). "pop" les réapplique ; en cas de
                    # conflit avec le rebase, le stash reste pour une
                    # fusion manuelle au lieu d'être perdu.
                    pop_result = run_git_command("stash", "pop")
                    if pop_result.returncode != 0:
                        _log_to_terminal(
                            "[ATTENTION] Mise à jour effectuée mais tes "
                            "modifications locales n'ont pas pu être "
                            "réappliquées (conflit) — elles restent dans "
                            "'git stash list', à fusionner à la main.\n"
                            + (pop_result.stdout + pop_result.stderr).strip(),
                            YELLOW)

                _restore_user_data_files()

                if ("Already up to date" in git_command_output
                        or "Déjà à jour" in git_command_output
                        or git_command_output == ""):
                    _log_to_terminal("[OK] Déjà à jour.", GREEN)
                else:
                    _log_to_terminal(
                        f"[OK] Code mis à jour.\n{git_command_output}",
                        GREEN)

                requirements_file_path = os.path.join(
                    _APP_DIR, "requirements.txt")
                pip_cache_file_path = CONSTANTS.state_file(".pip_cache.json")
                if not os.path.isfile(requirements_file_path):
                    _log_to_terminal(
                        "⚠ requirements.txt introuvable, installation "
                        "ignorée.", YELLOW)
                else:
                    with open(requirements_file_path, "rb") as f:
                        requirements_checksum = hashlib.sha256(
                            f.read()).hexdigest()

                    cached_checksum = None
                    try:
                        with open(pip_cache_file_path, "r",
                                  encoding="utf-8") as f:
                            cached_checksum = json.load(f).get("req_hash")
                    except Exception:
                        pass

                    # Python <= 3.11 (Mac) : le shim distutils de
                    # setuptools plante (AssertionError) et empêche de
                    # compiler pytoshop — forcer le distutils de Python,
                    # hérité par tous les pip lancés ici (retour user).
                    if sys.version_info < (3, 12):
                        os.environ.setdefault("SETUPTOOLS_USE_DISTUTILS",
                                              "stdlib")
                    # pip mis à jour avec flet : plus d'avis « new
                    # release of pip » dans le terminal (retour user).
                    os.environ["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
                    _log_to_terminal(
                        "🔌 Mise à jour de pip, flet et flet-desktop…",
                        YELLOW)
                    flet_upgrade_proc = subprocess.Popen(
                        [sys.executable, "-m", "pip", "install", "pip",
                         "flet", "flet-desktop", "--upgrade"],
                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                        text=True, encoding="utf-8", errors="replace",
                        cwd=_APP_DIR)
                    for line in flet_upgrade_proc.stdout:
                        line = line.rstrip()
                        if line:
                            _log_to_terminal(line, LIGHT_GREY)
                    flet_upgrade_proc.wait()
                    if flet_upgrade_proc.returncode == 0:
                        _log_to_terminal(
                            "[OK] pip, flet et flet-desktop mis à jour.",
                            GREEN)
                    else:
                        _log_to_terminal(
                            f"⚠ flet-desktop : pip a terminé avec le code "
                            f"{flet_upgrade_proc.returncode}.", YELLOW)

                    if cached_checksum == requirements_checksum:
                        _log_to_terminal(
                            "[OK] Dépendances inchangées, installation "
                            "ignorée.", GREEN)
                    else:
                        _log_to_terminal(
                            "📦 Nouvelles dépendances détectées, "
                            "installation en cours…", YELLOW)
                        pip_install_process = subprocess.Popen(
                            # Pas de --upgrade : sous Windows, pip ne peut pas
                            # remplacer numpy/cv2 déjà chargés par le Hub
                            # (« Accès refusé », retour user). Seul ce qui
                            # manque ou ne satisfait pas la version minimale
                            # est installé.
                            [sys.executable, "-m", "pip", "install", "-r",
                             requirements_file_path],
                            stdout=subprocess.PIPE,
                            stdin=subprocess.DEVNULL, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace",
                            cwd=_APP_DIR)
                        for line in pip_install_process.stdout:
                            line = line.rstrip()
                            if line:
                                _log_to_terminal(line, LIGHT_GREY)
                        pip_install_process.wait()
                        if pip_install_process.returncode == 0:
                            _log_to_terminal(
                                "[OK] Dépendances installées.", GREEN)
                            try:
                                with open(pip_cache_file_path, "w",
                                          encoding="utf-8") as f:
                                    json.dump(
                                        {"req_hash": requirements_checksum,
                                         "updated_at": time.strftime(
                                             "%Y-%m-%d %H:%M")},
                                        f, ensure_ascii=False, indent=2)
                            except Exception:
                                pass
                        else:
                            # pip -r est tout-ou-rien : un seul paquet en
                            # échec bloquait tous les autres (ex. pytoshop
                            # jamais installé, retour user). Reprise un par
                            # un pour installer tout ce qui peut l'être.
                            _log_to_terminal(
                                f"pip a terminé avec le code "
                                f"{pip_install_process.returncode} — "
                                f"reprise paquet par paquet…", YELLOW)
                            with open(requirements_file_path,
                                      encoding="utf-8") as f:
                                reqs = [ln.split("#", 1)[0].strip()
                                        for ln in f]
                            failed = []
                            # Python installé « pour tous » (Program
                            # Files) : écriture refusée sans droits admin,
                            # pip conseille alors --user. Hors venv
                            # seulement (--user y est interdit).
                            in_venv = sys.prefix != sys.base_prefix
                            for req in filter(None, reqs):
                                cmd = [sys.executable, "-m", "pip",
                                       "install", req,
                                       "--no-build-isolation"]
                                if subprocess.run(
                                        cmd, capture_output=True,
                                        cwd=_APP_DIR).returncode and (
                                        in_venv or subprocess.run(
                                            cmd + ["--user"],
                                            capture_output=True,
                                            cwd=_APP_DIR).returncode):
                                    failed.append(req)
                            if failed:
                                _log_to_terminal(
                                    "⚠ Échec d'installation : "
                                    + ", ".join(failed), YELLOW)
                            else:
                                _log_to_terminal(
                                    "[OK] Dépendances installées.", GREEN)

                _log_to_terminal("🔄 Redémarrage du Hub…", BLUE)

                async def _restart_after_update():
                    # await asyncio.sleep, pas time.sleep : coroutine
                    # planifiée sur la boucle asyncio, un sleep bloquant
                    # la gèlerait (retour audit, même correctif que
                    # _restart_async).
                    await asyncio.sleep(0.4)
                    auto_update.relaunch()
                    await asyncio.sleep(0.2)
                    try:
                        await page.window.close()
                    except Exception:
                        pass
                    os._exit(0)
                _run_task(_restart_after_update)
            except Exception as error:
                _log_to_terminal(f"[ERREUR] Mise à jour : {error}", RED)

        threading.Thread(target=_run_update, daemon=True).start()

    def _on_terminal_submit(event=None):
        command_text = (terminal_input.value or "").strip()
        if not command_text:
            return

        # ── Commandes internes (slash-commands, cf. Dashboard.pyw:4584) ──
        if command_text.lower() == "/update":
            terminal_input.value = ""
            page.update()
            _update_app()
            return
        if command_text.lower() == "/option":
            terminal_input.value = ""
            page.update()
            _open_path_in_notes(_constants_path)
            return

        _history_add("terminal", command_text)
        terminal_input.value = ""
        page.update()
        if (platform.system() != "Windows"
                and command_text.split(None, 1)[0] == "sudo"):
            _prompt_sudo_password(command_text)
            return
        _exec_terminal_command(command_text)

    terminal_input.on_submit = _on_terminal_submit

    terminal_msgs_btn = ft.IconButton(
        ft.Icons.VIEW_SIDEBAR, icon_color=YELLOW,
        icon_size=CONSTANTS.ICON_SM, tooltip="Masquer les messages",
        visible=False, on_click=lambda e: _toggle_msgs())

    terminal_copy_button = ft.IconButton(
        ft.Icons.COPY_ALL, icon_color=BLUE, icon_size=CONSTANTS.ICON_SM,
        tooltip="Copier le terminal",
        on_click=lambda e: _export_terminal(to_notepad=False))
    terminal_to_notepad_button = ft.IconButton(
        ft.Icons.SEND_TO_MOBILE, icon_color=VIOLET, icon_size=CONSTANTS.ICON_SM,
        tooltip="Transférer le terminal vers le bloc-notes",
        on_click=lambda e: _export_terminal(to_notepad=True))
    terminal_fullscreen_btn = ft.IconButton(
        ft.Icons.FULLSCREEN, icon_color=WHITE, icon_size=CONSTANTS.ICON_SM,
        tooltip="Terminal plein écran (Ctrl/Cmd+Maj+↑)",
        on_click=lambda e: _toggle_terminal_fullscreen())

    def _clear_terminal(event=None):
        terminal_output.controls.clear()
        page.update()

    terminal_clear_button = ft.IconButton(
        ft.Icons.CLEAR_ALL, icon_color=RED, icon_size=CONSTANTS.ICON_SM,
        tooltip="Effacer le terminal", on_click=_clear_terminal)

    def _cd_current_folder(event=None):
        path = (files_path.value or "").strip()
        if not (path and os.path.isdir(path)
                and shell_term.get("write")):
            return
        # PowerShell : -LiteralPath, sinon [ ] dans un nom = joker.
        cmd = ("Set-Location -LiteralPath '" + path.replace("'", "''")
               + "'" if os.name == "nt" else "cd " + shlex.quote(path))
        shell_term["write"]((cmd + "\r").encode())

    terminal_cd_button = ft.IconButton(
        ft.Icons.DRIVE_FOLDER_UPLOAD, icon_color=BLUE,
        icon_size=CONSTANTS.ICON_SM, tooltip="Aller au dossier en cours",
        on_click=_cd_current_folder)

    def _stop_running_tool(event=None):
        # Un seul outil externe à la fois via _launch_tool — terminate()
        # est TerminateProcess (immédiat) sous Windows, SIGTERM (arrêt
        # par défaut d'un process Python) sous macOS/Linux (retour user :
        # mauvais réglage repéré en plein batch, ex. Redimensionner).
        proc = running_proc["proc"]
        if proc is None:
            return
        running_proc["stopped"] = True
        try:
            proc.terminate()
        except Exception:
            pass

    terminal_stop_button = ft.IconButton(
        ft.Icons.STOP_CIRCLE, icon_color=RED, icon_size=CONSTANTS.ICON_SM,
        tooltip="Arrêter l'outil en cours", visible=False,
        on_click=_stop_running_tool)

    # Barre infinie (value=None) affichée pendant une action de fichiers
    # lancée en arrière-plan (copier/coller/dupliquer/zip/dézip/supprimer)
    # — même emplacement et même rôle que app_progress_bar dans
    # Dashboard.pyw (juste sous le terminal, au-dessus de la ligne de
    # saisie).
    action_progress_bar = ft.ProgressBar(value=None, visible=False,
                                         color=GREEN, height=2)

    _TERMINAL_MIN_HEIGHT, _TERMINAL_MAX_HEIGHT = 120, 700
    _terminal_fullscreen = {"active": False,
                            "last_height": CONSTANTS.HUB_TERMINAL_HEIGHT}

    def _on_terminal_resize(e):
        # Sans effet en plein écran : la hauteur y est pilotée par
        # `expand`, pas par un pixel fixe (cf. _toggle_terminal_fullscreen).
        if _terminal_fullscreen["active"]:
            return
        new_height = max(_TERMINAL_MIN_HEIGHT, min(
            _TERMINAL_MAX_HEIGHT, terminal_panel.height - e.local_delta.y))
        terminal_panel.height = new_height
        # Un seul bloc : Bloc-notes et terminal gardent la même hauteur.
        notes_panel.height = new_height
        _terminal_fullscreen["last_height"] = new_height
        page.update(terminal_panel, notes_panel)

    terminal_resize_handle = ft.GestureDetector(
        content=ft.Container(height=6, bgcolor=GREEN),
        mouse_cursor=ft.MouseCursor.RESIZE_UP_DOWN,
        on_pan_update=_on_terminal_resize,
        on_pan_end=lambda e: _sync_dock_inset(),
    )

    # Poignée du Bloc-notes : même réglage que celle du terminal.
    notes_panel.content.controls[0].on_pan_update = _on_terminal_resize
    notes_panel.content.controls[0].on_pan_end = (
        lambda e: _sync_dock_inset())

    terminal_title = ft.Text("Terminal", size=CONSTANTS.TEXT_LG,
                           color=GREEN,
                             weight=ft.FontWeight.W_500, expand=True, no_wrap=True)

    terminal_panel = ft.Container(
        content=ft.Column([
            terminal_resize_handle,
            # Barre de titre alignée sur celle du Bloc-notes (retour user) :
            # titre à gauche, icônes d'action à droite plutôt que mêlées à
            # la ligne de saisie.
            ft.Container(
                content=ft.Row([
                    terminal_title, terminal_stop_button,
                    terminal_cd_button, terminal_msgs_btn,
                    terminal_copy_button,
                    terminal_to_notepad_button, terminal_clear_button,
                    terminal_fullscreen_btn,
                ], spacing=4),
                padding=ft.Padding(8, 8, 8, 0),
                bgcolor=BACKGROUND,
            ),
            ft.Divider(height=1, color=GREY),
            ft.Container(content=terminal_output, expand=True, padding=8),
            action_progress_bar,
            ft.Container(content=terminal_input, padding=ft.Padding(8, 0, 8, 8)),
        ], spacing=0, expand=True),
        bgcolor=DARK, height=CONSTANTS.HUB_TERMINAL_HEIGHT, visible=False,
    )

    def _install_shell_terminal():
        """Hub compilé (HubApp) : vrai shell à la place de la liste de
        sortie + champ de saisie — pty sur macOS/Linux, ConPTY (pywinpty)
        sur Windows. Les messages de Hub y sont écrits en couleur
        (_log_to_terminal)."""
        if not os.environ.get("HUB_APP"):
            return
        try:
            from flet_terminal import Terminal, BUILTIN_THEMES
        except ImportError:
            return
        term = Terminal(theme=BUILTIN_THEMES.get("Dracula"),
                        font_size=CONSTANTS.TERMINAL_FONT_SIZE, expand=True)
        if os.name == "nt":
            try:
                from winpty import PtyProcess
            except ImportError:
                return
            proc = PtyProcess.spawn("powershell.exe -NoLogo",
                                    dimensions=(24, 100))

            def write(data):
                proc.write(data.decode("utf-8", "replace"))

            def read():
                return proc.read(65536).encode("utf-8")

            def resize(rows, cols):
                proc.setwinsize(rows, cols)
        else:
            import fcntl
            import pty
            import struct
            import termios
            pid, fd = pty.fork()
            if pid == 0:
                shell = os.environ.get("SHELL", "/bin/bash")
                os.execvp(shell, [shell, "-l"])

            def write(data):
                os.write(fd, data)

            def read():
                return os.read(fd, 65536)

            def resize(rows, cols):
                fcntl.ioctl(fd, termios.TIOCSWINSZ,
                            struct.pack("HHHH", rows, cols, 0, 0))
        raw_write = write
        last = {"data": b"", "t": 0.0}

        def write(data):
            # Cmd+V : xterm.dart colle déjà quand il a le focus, notre
            # raccourci recolle → on ignore le doublon immédiat.
            now = time.monotonic()
            if (len(data) > 1 and data == last["data"]
                    and now - last["t"] < 0.5
                    and now - shell_term.get("paste_at", 0) < 0.5):
                return
            last["data"], last["t"] = data, now
            raw_write(data)

        term.set_on_bytes(write)

        def _resize(e):
            d = json.loads(e.data)
            # Terminal réaffiché = widget xterm neuf, écran vide : une
            # taille différente puis la vraie force tmux/Claude à tout
            # redessiner (sinon caractères invisibles jusqu'à relance).
            shell_term["size"] = (d["rows"], d["cols"])
            resize(d["rows"], d["cols"])
        term.on_resize = _resize

        def _nudge(e=None):
            # Après le remontage du widget (délai), taille -1 puis vraie
            # taille, espacées : tmux/Claude redessinent tout l'écran.
            def _run():
                time.sleep(0.6)
                rows, cols = shell_term.get("size", (24, 100))
                resize(rows, max(2, cols - 1))
                time.sleep(0.3)
                resize(rows, cols)
            threading.Thread(target=_run, daemon=True).start()
        term.on_mount = _nudge
        shell_term["nudge"] = _nudge

        def _reader():
            while True:
                try:
                    data = read()
                except (OSError, EOFError):
                    break
                if not data:
                    break
                term.send_bytes(data)
        threading.Thread(target=_reader, daemon=True).start()
        # Pas d'événement focus : souris sur le terminal = frappe pour lui,
        # raccourcis globaux du Hub suspendus.
        def _term_hover(e):
            shell_term["hover"] = e.data in (True, "true")
            (_suspend_kb if shell_term["hover"] else _resume_kb)()
        # Molette en mode Claude : xterm.dart ne transmet pas la molette à
        # tmux → on envoie nous-mêmes les séquences souris SGR (64/65 =
        # molette haut/bas), tmux (mouse on) passe en défilement.
        def _term_scroll(e):
            ft.context.disable_auto_update()
            if not shell_term.get("claude"):
                return
            code = 64 if e.scroll_delta.y < 0 else 65
            write(f"\x1b[<{code};10;5M".encode() * 3)
        box = ft.Container(
            ft.GestureDetector(term, on_scroll=_term_scroll, expand=True),
            expand=True, padding=4, on_hover=_term_hover)
        col = terminal_panel.content.controls
        # Plus de colonne de messages : les toasts les montrent et les
        # erreurs ont un bouton Copier (retour user).
        col[:] = [box if getattr(c, "content", None) is terminal_output
                  else c for c in col
                  if getattr(c, "content", None) is not terminal_input]
        shell_term["term"] = term
        shell_term["write"] = write
        terminal_copy_button.visible = False
        terminal_to_notepad_button.visible = False
        _apply_msgs_width()

    # Messages affichés par défaut, masqués automatiquement si la fenêtre
    # est étroite (demi-écran, bloc-notes ouvert) ; le bouton bascule
    # pour la session.
    msgs_wanted = {"value": True}

    def _apply_msgs_width():
        if not shell_term.get("msgs"):
            return False
        handle, c = shell_term["msgs"]
        narrow = ((page.window.width or 0)
                  < CONSTANTS.HUB_TITLEBAR_NARROW_WIDTH)
        show = msgs_wanted["value"] and not narrow
        if c.visible == show:
            return False
        c.visible = handle.visible = show
        terminal_msgs_btn.icon = (ft.Icons.VIEW_SIDEBAR if show
                                  else ft.Icons.VIEW_SIDEBAR_OUTLINED)
        terminal_msgs_btn.tooltip = ("Masquer les messages" if show
                                     else "Afficher les messages")
        return True

    def _toggle_msgs(e=None):
        if not shell_term.get("msgs"):
            return
        msgs_wanted["value"] = not shell_term["msgs"][1].visible
        if not _apply_msgs_width() and msgs_wanted["value"]:
            # Fenêtre étroite : on force quand même l'affichage demandé.
            handle, c = shell_term["msgs"]
            c.visible = handle.visible = True
            terminal_msgs_btn.icon = ft.Icons.VIEW_SIDEBAR
            terminal_msgs_btn.tooltip = "Masquer les messages"
        page.update()

    _install_shell_terminal()

    def _toggle_terminal_fullscreen():
        # Bascule tout l'écran vers le terminal (cache la Row explorateur)
        # au lieu de juste afficher/masquer le panneau (_toggle_terminal,
        # Ctrl/Cmd+↑ sans Maj) — pratique pour lire une longue sortie sans
        # défiler dans la bande compacte façon snackbar (retour user :
        # ce bouton plein écran rend inutile un panneau compact plus haut).
        if not terminal_panel.visible:
            if shell_term.get("nudge"):
                shell_term["nudge"]()
            terminal_panel.visible = True
            _sync_terminal_btn()
        _terminal_fullscreen["active"] = not _terminal_fullscreen["active"]
        is_full = _terminal_fullscreen["active"]
        # Plein écran : le calque monte jusqu'en haut de la zone onglet.
        panels_dock.top = 0 if is_full else None
        # Le bandeau Mails a mis terminal/notes dans une Column « tight » :
        # sans expand, la hauteur libre du plein écran n'est pas bornée
        # et toute l'interface disparaît (retour user).
        panels_row.expand = is_full
        panels_dock.content.tight = not is_full
        panels_row.vertical_alignment = (
            ft.CrossAxisAlignment.STRETCH if is_full
            else ft.CrossAxisAlignment.END)
        terminal_panel.height = (
            None if is_full else _terminal_fullscreen["last_height"])
        terminal_fullscreen_btn.icon = (
            ft.Icons.FULLSCREEN_EXIT if is_full else ft.Icons.FULLSCREEN)
        terminal_fullscreen_btn.tooltip = (
            "Quitter le plein écran (Ctrl/Cmd+Maj+↑)" if is_full
            else "Terminal plein écran (Ctrl/Cmd+Maj+↑)")
        t = _terminal_autohide["task"]
        if is_full and t is not None and not t.done():
            t.cancel()
        page.update()

    # ═════════════════════════════════════════════════════════════════════
    #  Barre d'état — Terminal (centre) + curseur Taille (droite)
    # ═════════════════════════════════════════════════════════════════════
    status_left = ft.Text("", size=CONSTANTS.TEXT_SM, color=WHITE, expand=True)

    def _toggle_terminal(event):
        terminal_panel.visible = not terminal_panel.visible
        if terminal_panel.visible and shell_term.get("nudge"):
            shell_term["nudge"]()
        _terminal_autohide["pinned"] = terminal_panel.visible
        _sync_terminal_btn()
        t = _terminal_autohide["task"]
        if t is not None and not t.done():
            t.cancel()
        if not terminal_panel.visible and _terminal_fullscreen["active"]:
            _terminal_fullscreen["active"] = False
            panels_dock.top = None
            panels_row.expand = False
            panels_dock.content.tight = True
            panels_row.vertical_alignment = ft.CrossAxisAlignment.END
            terminal_panel.height = _terminal_fullscreen["last_height"]
            terminal_fullscreen_btn.icon = ft.Icons.FULLSCREEN
            terminal_fullscreen_btn.tooltip = "Terminal plein écran (Ctrl/Cmd+Maj+↑)"
        page.update()
        _run_task(_focus_active_surface, True)

    # Curseur de taille unique dans la statusbar (retour user) : pilote la
    # taille des vignettes en Fichiers, et la taille du texte en IA —
    # reconfiguré par _configure_size_control() plutôt que dupliqué par
    # onglet. Double-clic dessus -> retour à la valeur par défaut. Le
    # Bloc-notes n'étant plus une surface (bandeau détaché, cf.
    # notes_panel), son texte suit toujours state["font_size"] mais ne
    # pilote plus ce curseur.
    size_control_icon = ft.Icon(ft.Icons.PHOTO_SIZE_SELECT_LARGE,
                                size=CONSTANTS.ICON_SM, color=WHITE)
    size_control_slider = ft.Slider(width=140, active_color=BLUE)

    def _configure_size_control():
        if state["surface"] == "ia":
            size_control_icon.icon = ft.Icons.FORMAT_SIZE
            size_control_slider.min = 11
            size_control_slider.max = 24
            size_control_slider.value = state["font_size"]
            size_control_slider.on_change = lambda e: _apply_font_size(e.control.value)
            size_control_slider.tooltip = "Taille du texte (double-clic : réinitialiser)"
        else:
            size_control_icon.icon = ft.Icons.PHOTO_SIZE_SELECT_LARGE
            size_control_slider.min = 90
            size_control_slider.max = 320
            size_control_slider.value = state["thumb_size"]
            size_control_slider.on_change = lambda e: _apply_thumb_size(e.control.value)
            size_control_slider.tooltip = "Taille des vignettes (double-clic : réinitialiser)"

    def _reset_size_control(e=None):
        if state["surface"] == "ia":
            _apply_font_size(_DEFAULT_FONT_SIZE)
            size_control_slider.value = state["font_size"]
        else:
            _apply_thumb_size(_DEFAULT_THUMB_SIZE)
            size_control_slider.value = state["thumb_size"]
        size_control_slider.update()

    _configure_size_control()

    # Couleurs inversées quand le panneau associé est ouvert (retour
    # user) : plus visuel que le texte seul pour repérer sur quel bouton
    # appuyer. Même couleur que la poignée de redimensionnement du
    # panneau (GREEN terminal / VIOLET notes) pour que les deux se
    # répondent visuellement — distinct de l'ORANGE du bouton Actions
    # juste à côté (retour user).
    def _dock_btn(label, icon, color, on_click, tooltip=None):
        # Même traitement que la barre d'onglets à gauche : nom puis
        # icône colorée, ouvert = fond teinté + trait plein en bas
        # (retour user).
        text = ft.Text(label, size=CONSTANTS.TEXT_SM, color=LIGHT_GREY)
        ico = ft.Icon(icon, size=CONSTANTS.ICON_SM, color=LIGHT_GREY)
        btn = ft.Container(
            ft.Row([text, ico], spacing=6, tight=True),
            height=CONSTANTS.HUB_STATUSBAR_TAP_HEIGHT,
            padding=ft.Padding(12, 0, 12, 0), border_radius=10, ink=True,
            alignment=ft.Alignment(0, 0), on_click=on_click,
            tooltip=tooltip,
            border=ft.Border.all(1, ft.Colors.TRANSPARENT),
            animate=ft.Animation(200, ft.AnimationCurve.EASE_OUT))

        def sync(active):
            # Même recette que le rail gauche (retour user).
            btn.bgcolor = (ui_helpers.mix(color, ACTIVE_BASE, 0.25)
                           if active else None)
            btn.border = ft.Border.all(
                1, ft.Colors.with_opacity(0.6, color) if active
                else ft.Colors.TRANSPARENT)
            btn.shadow = (ft.BoxShadow(
                blur_radius=10, color=ft.Colors.with_opacity(0.35, color))
                if active else None)
            ico.color = color if active else LIGHT_GREY
            text.color = (ui_helpers.mix(color, "#FFFFFF", 0.45) if active
                          else LIGHT_GREY)
            text.weight = (ft.FontWeight.W_700 if active
                           else ft.FontWeight.NORMAL)
            try:
                btn.update()
            except RuntimeError:
                # Fenêtre déjà fermée (thread d'arrière-plan en cours).
                pass
        return btn, sync

    terminal_toggle_btn, _terminal_btn_sync = _dock_btn(
        "Terminal", ft.Icons.TERMINAL, GREEN,
        lambda e: _panel_anim(_toggle_terminal, e, terminal_panel))

    # Onglets raccourcis de la hauteur des bandeaux ouverts (Bloc-notes,
    # terminal épinglé) : on peut défiler jusqu'au bas d'une liste au
    # lieu qu'elle reste cachée sous le calque (retour user).
    _dock = {"box": None}

    def _sync_dock_inset():
        box = _dock["box"]
        if box is None:
            return
        hs = [0]
        if notes_panel.visible:
            hs.append(notes_panel.height or 0)
        mp = _mails["mails_panel"]
        if mp.visible:
            hs = [h + (mp.height or 0) for h in hs]
        if (terminal_panel.visible and _terminal_autohide["pinned"]
                and not _terminal_fullscreen["active"]):
            hs.append(terminal_panel.height or 0)
        inset = max(hs)
        if box.padding.bottom != inset:
            box.padding = ft.Padding.only(bottom=inset)
            try:
                box.update()
            except Exception:
                pass

    def _sync_terminal_btn():
        active = terminal_panel.visible
        _sync_dock_inset()
        _terminal_btn_sync(active)

    def _panel_anim(toggle, e, panel):
        """Panneaux du bas : glissement d'entrée du panneau entier.
        ponytail: pas d'opacité 0 — Flet perd la mise à jour qui suit le
        montage et le panneau restait invisible (retour user). Si le
        glissement se perd, le panneau reste juste visible."""
        # Double appui (« ai-je bien cliqué ? ») : le 2e clic refermait
        # le panneau à peine ouvert (retour user).
        # Mesuré depuis la fin du précédent : sur gros dossier le 2e clic
        # n'est traité que ~0,8 s après la fin du 1er (file d'événements).
        if time.monotonic() - getattr(panel, "_hub_last_toggle", 0) < 1.2:
            return
        panel._hub_last_toggle = time.monotonic()
        was = panel.visible
        if not was:
            panel.animate_offset = ft.Animation(0)
            panel.offset = ft.Offset(0, 0.25)
        toggle(e)
        panel._hub_last_toggle = time.monotonic()
        if was or not panel.visible:
            return

        def _slide():
            time.sleep(0.05)
            for _ in range(2):   # 2e envoi : rattrape une perte
                panel.animate_offset = ft.Animation(
                    260, ft.AnimationCurve.EASE_OUT)
                panel.offset = ft.Offset(0, 0)
                try:
                    panel.update()
                except Exception:
                    pass
                time.sleep(0.3)
        threading.Thread(target=_slide, daemon=True).start()

    notes_toggle_btn, _notes_btn_sync = _dock_btn(
        "Notes", ft.Icons.EDIT_NOTE_OUTLINED, VIOLET,
        lambda e: _panel_anim(_toggle_notes, e, notes_panel),
        "Bloc-notes — Ctrl/Cmd+↓")

    def _sync_notes_btn():
        _sync_dock_inset()
        _notes_btn_sync(notes_panel.visible)

    mails_toggle_btn, _mails_btn_sync = _dock_btn(
        "Mails", ft.Icons.MAIL_OUTLINE, MAGENTA,
        lambda e: _panel_anim(_mails["toggle_mails"], e,
                              _mails["mails_panel"]))

    def _sync_mails_btn():
        _sync_dock_inset()
        _mails_btn_sync(_mails["mails_panel"].visible)

    _mails["sync_btn"] = _sync_mails_btn

    # → Data/hub_depot.py (fichiers envoyés depuis la web app)
    _open_depot = hub_depot.build(
        SimpleNamespace(**{**globals(), **locals()}))
    depot_btn, _ = _dock_btn("Dépôt", ft.Icons.MOVE_TO_INBOX_OUTLINED,
                             ORANGE, _open_depot)

    # Barre plus haute (56 au lieu de 40) + cibles tactiles agrandies pour
    # Terminal/Actions/curseur de taille — accès écran tactile (retour user).
    statusbar = ft.Container(
        content=ft.Row([
            status_left,
            actions_btn,
            terminal_toggle_btn,
            notes_toggle_btn,
            _files_drop(mails_toggle_btn, lambda ps: _mail_selected(ps)),
            _files_drop(depot_btn, _open_depot.upload),
            ft.Container(
                content=ft.Row([
                    tariff_wrap,
                    ft.Container(ft.VerticalDivider(color=LIGHT_GREY),
                                 height=CONSTANTS.HUB_TOOLBAR_H),
                    size_control_icon,
                    ft.GestureDetector(on_double_tap=_reset_size_control,
                                      content=size_control_slider),
                ], spacing=4, tight=True),
                expand=True, alignment=ft.Alignment.CENTER_RIGHT,
            ),
        ], vertical_alignment=ft.CrossAxisAlignment.CENTER),
        height=CONSTANTS.HUB_STATUSBAR_HEIGHT,
        padding=ft.Padding(12, 0, 12, 0), bgcolor=GREY,
    )

    # ═════════════════════════════════════════════════════════════════════
    #  Barre de titre (sans cadre) + assemblage
    # ═════════════════════════════════════════════════════════════════════
    async def _close(event):
        await page.window.close()

    def _minimize(event):
        page.window.minimized = True

    def _toggle_maximize(event):
        page.window.maximized = not page.window.maximized
        page.update()

    # (large, replié) : un seul des deux visible à la fois, selon la
    # largeur. Seules les icônes dupliquées dans le panneau Actions
    # (_fichier_actions/_ACTION_CATEGORIES) se replient (retour user) —
    # accessory_row/menu = barre de titre ; launcher_row/menu = lanceurs
    # d'outils dupliqués dans Actions (ligne 1, Fichiers) ; edit_btns_row/
    # menu = barre copier/coller (tous dupliqués dans Actions) ;
    # print_count_btn/menu = seul élément dupliqué dans Actions de la
    # ligne sélection/commande — tout le reste de cette ligne-là reste
    # toujours visible. Tout défini ailleurs dans main(), résolu au moment
    # de l'appel (comme les autres closures de main() référencées en
    # avance).
    def _narrow_bar_pairs():
        return [
            (accessory_row, accessory_menu),
            (launcher_row, launcher_menu),
            (edit_btns_row, edit_btns_menu),
            (print_count_btn, print_count_menu),
        ]

    def _apply_titlebar_width():
        narrow = (page.window.width or 0) < CONSTANTS.HUB_TITLEBAR_NARROW_WIDTH
        changed = False
        for row, menu in _narrow_bar_pairs():
            if row.visible != (not narrow):
                row.visible = not narrow
                menu.visible = narrow
                changed = True
        if _apply_msgs_width():
            changed = True
        if changed:
            page.update()

    def _on_window_event(event):
        # Flet 0.86 : `WindowEvent` expose `.type` (WindowEventType), pas
        # `.data` (chaîne) comme dans les versions précédentes — l'ancien
        # code testait `event.data`, qui n'existe plus sur cette version et
        # levait une AttributeError avalée silencieusement par Flet à
        # chaque clic sur "Fermer"/redimension (retour user : le bouton
        # Fermer ne répondait plus du tout).
        if event.type == ft.WindowEventType.CLOSE:
            os._exit(0)
        elif event.type == ft.WindowEventType.FOCUS:
            _window_focus["value"] = True
        elif event.type == ft.WindowEventType.BLUR:
            _window_focus["value"] = False
        elif event.type == ft.WindowEventType.RESIZED:
            _apply_titlebar_width()
            if viewer_overlay in page.overlay:
                # Le viewport de la visionneuse a une taille explicite (cf.
                # _set_drawer_space) : la rafraîchir au resize, sinon elle
                # reste calée sur la taille de fenêtre au moment de
                # l'ouverture.
                _set_drawer_space(viewer_image_wrap.right or 0)
            page.update()

    page.window.on_event = _on_window_event
    _window_focus = {"value": True}

    # Boutons latéraux de souris (retour user) : précédent = dossier
    # parent, suivant = redescendre dans le dossier qu'on vient de quitter.
    # Flet n'expose pas ces boutons -> écoute globale pynput, filtrée sur
    # le focus de la fenêtre Hub.
    _forward_stack = []

    def _mouse_back():
        folder = state["folder"]
        parent = os.path.dirname(folder) if folder else ""
        if parent and parent != folder:
            _forward_stack.append(folder)
            _navigate(parent)

    def _mouse_forward():
        if not _forward_stack:
            return
        target = _forward_stack.pop()
        if os.path.dirname(target) != state["folder"]:
            _forward_stack.clear()  # on a navigué ailleurs entre-temps
        elif os.path.isdir(target):
            _navigate(target)

    def _mouse_buttons_start():
        try:
            from pynput import mouse as _pynput_mouse
        except Exception as exc:
            _log_to_terminal(f"[WARN] Boutons souris indisponibles : {exc}")
            return

        def _fire(fn):
            if _window_focus["value"]:
                async def _go():
                    fn()
                _run_task(_go)

        kwargs = {}
        if sys.platform == "darwin":
            # pynput range tous les boutons "autres" en `middle` sur mac :
            # on lit le numéro du bouton dans l'événement Quartz brut.
            import Quartz

            def _intercept(event_type, event):
                if event_type == Quartz.kCGEventOtherMouseDown:
                    num = Quartz.CGEventGetIntegerValueField(
                        event, Quartz.kCGMouseEventButtonNumber)
                    if num == 3:
                        _fire(_mouse_back)
                    elif num == 4:
                        _fire(_mouse_forward)
                return event
            kwargs["darwin_intercept"] = _intercept
        else:
            back = {getattr(_pynput_mouse.Button, n, None)
                    for n in ("x1", "button8")} - {None}
            fwd = {getattr(_pynput_mouse.Button, n, None)
                   for n in ("x2", "button9")} - {None}

            def _on_click(x, y, button, pressed, *_):
                if pressed and button in back:
                    _fire(_mouse_back)
                elif pressed and button in fwd:
                    _fire(_mouse_forward)
            kwargs["on_click"] = _on_click
        try:
            listener = _pynput_mouse.Listener(**kwargs)
            listener.daemon = True
            listener.start()
        except Exception as exc:
            _log_to_terminal(f"[WARN] Boutons souris : {exc}")

    def _open_browser(event=None):
        webbrowser.open("https://www.google.com")
        if not _strip_state["active"]:
            _toggle_strip()

    def _send_to_claude(event=None):
        """Copie les fichiers sélectionnés dans ~/hub_inbox du Pi (scp, ou
        copie locale sur le Pi) et tape leurs chemins dans la conversation
        Claude (sans Entrée : on ajoute son message). Retour user."""
        import shutil
        import socket
        # Lue avant _close_actions(), qui vide la sélection.
        files = [p for p in selected if os.path.isfile(p)]
        _close_actions()
        if not files:
            _log_to_terminal("[ERREUR] Sélectionne d'abord un ou des "
                             "fichiers", RED)
            return
        inbox = "/home/pictorsomni/hub_inbox"
        local = socket.gethostname().startswith("pictorsomni")

        def _run():
            _log_to_terminal(f"▶ Envoi de {len(files)} fichier(s) à "
                             "Claude…", BLUE, clear=True)
            try:
                if local:
                    os.makedirs(inbox, exist_ok=True)
                    for f in files:
                        shutil.copy2(f, inbox)
                else:
                    flags = (subprocess.CREATE_NO_WINDOW
                             if os.name == "nt" else 0)
                    subprocess.run(["ssh", "pi", "mkdir", "-p", inbox],
                                   check=True, timeout=30,
                                   creationflags=flags)
                    subprocess.run(["scp", "-q", *files, f"pi:{inbox}/"],
                                   check=True, timeout=600,
                                   creationflags=flags)
            except Exception as exc:
                _log_to_terminal(f"[ERREUR] Envoi à Claude : {exc}", RED)
                return
            paths = " ".join(f'"{inbox}/{os.path.basename(f)}"'
                             for f in files)
            if shell_term.get("claude") and shell_term.get("write"):
                shell_term["write"]((paths + " ").encode())
                _log_to_terminal("[OK] Chemins tapés dans la conversation "
                                 "— ajoute ton message", GREEN)
            else:
                async def _clip():
                    await ft.Clipboard().set(paths)
                _run_task(_clip)
                _log_to_terminal(f"[OK] Sur le Pi : {paths} (copié dans "
                                 "le presse-papiers)", GREEN)
        threading.Thread(target=_run, daemon=True).start()

    def _open_in_file_explorer(event=None):
        # Comme Dashboard.pyw:4721-4736 (open_in_file_explorer) : ouvre le
        # dossier COURANT, sans dépendre d'une sélection — contrairement à
        # l'ancien bouton "Afficher" (touch_actions_row), qui ne faisait
        # rien tant qu'aucun fichier n'était coché.
        folder = state["folder"]
        if not folder or not os.path.isdir(folder):
            _log_to_terminal("[ERREUR] Aucun dossier sélectionné", RED)
            return
        try:
            system = platform.system()
            if system == "Windows":
                subprocess.Popen(f'explorer "{folder}"')
            elif system == "Darwin":
                subprocess.Popen(["open", folder])
            else:
                subprocess.Popen(["xdg-open", folder])
            _log_to_terminal(f"[OK] Ouverture du dossier : {os.path.basename(folder)}",
                             GREEN)
        except Exception as exc:
            _log_to_terminal(f"[ERREUR] Ouverture de l'explorateur : {exc}", RED)
            return
        if not _strip_state["active"]:
            _toggle_strip()

    def _toggle_strip(event=None):
        # Réduction en bandeau (écran tactile) : ne garde que la barre de
        # titre, comme Dashboard.pyw _toggle_strip — pratique pour garder
        # Hub visible/accessible pendant qu'on utilise l'explorateur, le
        # bluetooth, l'impression ou le navigateur.
        is_mac = platform.system() == "Darwin"
        if not _strip_state["active"]:
            _strip_state["was_maximized"] = bool(page.window.maximized)
            _strip_state["saved_height"] = page.window.height or CONSTANTS.WINDOW_HEIGHT
            _strip_state["active"] = True
            if is_mac and _strip_state["was_maximized"]:
                page.window.maximized = False
            body.visible = False
            page.window.height = STRIP_HEIGHT
            strip_btn.icon = ft.Icons.UNFOLD_MORE
            strip_btn.tooltip = "Restaurer la fenêtre"
            strip_btn.icon_color = BLUE
        else:
            _strip_state["active"] = False
            body.visible = True
            if is_mac and _strip_state["was_maximized"]:
                page.window.maximized = True
            else:
                page.window.height = _strip_state["saved_height"]
            strip_btn.icon = ft.Icons.UNFOLD_LESS
            strip_btn.tooltip = "Réduire en bandeau (écran tactile)"
            strip_btn.icon_color = WHITE
        page.update()

    strip_btn = ft.IconButton(ft.Icons.UNFOLD_LESS, icon_size=CONSTANTS.ICON_SM, icon_color=WHITE,
                              on_click=_toggle_strip,
                              tooltip="Réduire en bandeau (écran tactile)")

    # Container extérieur à hauteur fixe = STRIP_HEIGHT : le mode bandeau
    # (_toggle_strip) réduit la fenêtre à cette hauteur pour ne garder que
    # cette barre, donc les deux doivent rester synchronisées. Cibles
    # tactiles Bluetooth/Impression/Navigateur/Explorateur agrandies
    # (22 -> 30, height= explicite) pour un accès plus facile à l'écran
    # tactile (retour user).
    # Icônes accessoires de la barre de titre (Bluetooth, impression,
    # navigateur, explorateur, terminal SSH) : repliées dans un menu "..."
    # sous CONSTANTS.HUB_TITLEBAR_NARROW_WIDTH plutôt que de déborder hors
    # de la fenêtre (retour user : invisibles en demi-écran sur écran
    # High-DPI avec zoom Windows — la Row de la barre de titre ne wrap pas).
    def _open_identifiants(event=None):
        """Clés et identifiants (Gemini, Notion, synchro, mail) saisis ici,
        enregistrés pour l'utilisateur (credentials.save_secrets) — rien à
        déposer à la main sur une nouvelle machine."""
        current = {**credentials.existing_secrets(),
                   **credentials.load_secrets()}
        fields = {
            key: ft.TextField(
                hint_text=hint or None, data=label,
                hint_style=ft.TextStyle(
                    color=ft.Colors.with_opacity(0.35, WHITE)),
                value=current.get(key, ""), password=hidden,
                on_change=lambda e: _mark(e.control),
                can_reveal_password=hidden, width=420, bgcolor=DARK,
                border=CONSTANTS.input_border(GREY), color=WHITE,
                text_size=CONSTANTS.TEXT_SM)
            for key, label, hidden, hint in credentials.SECRETS}

        def _mark(field, update=True):
            # Pastille verte = champ rempli (retour user).
            filled = bool((field.value or "").strip())
            field.prefix_icon = ft.Icon(
                ft.Icons.CHECK_CIRCLE if filled
                else ft.Icons.RADIO_BUTTON_UNCHECKED,
                color=GREEN if filled else GREY, size=CONSTANTS.ICON_SM)
            field.border = CONSTANTS.input_border(GREEN if filled else GREY)
            if update:
                field.update()

        for f in fields.values():
            _mark(f, update=False)

        # Thème : appliqué au prochain lancement (couleurs lues au
        # démarrage par tous les modules).
        theme_names = list(hub_theme.THEMES)
        theme_cols = [BLUE_DARK, BLUE]
        theme_cells = ui_helpers.seg_cells(theme_names, 420)

        def _theme_change(e):
            ui_helpers.seg_paint(theme_seg, theme_cells, theme_cols)
            theme_seg.update()
        theme_seg = ft.CupertinoSlidingSegmentedButton(
            selected_index=theme_names.index(hub_theme.load()),
            controls=theme_cells, on_change=_theme_change, width=420)
        ui_helpers.seg_paint(theme_seg, theme_cells, theme_cols)

        def _save(e):
            theme = theme_names[theme_seg.selected_index or 0]
            theme_changed = theme != hub_theme.load()
            if theme_changed:
                hub_theme.save(theme)
            credentials.save_secrets(
                {k: f.value or "" for k, f in fields.items()})
            credentials.export_env()
            import ai_tools as _ai
            _ai._GEMINI_API_KEY_CACHE = None
            notion_rest.TOKEN = (credentials.get_secret("notion")
                                 or notion_rest.TOKEN)
            dlg.open = False
            page.update()
            _log_to_terminal("[OK] Identifiants enregistrés", GREEN,
                             clear=True)
            if theme_changed:
                _log_to_terminal(f"Thème {theme} : relancer Hub pour "
                                 "l'appliquer", BLUE)

        def _cancel(e):
            dlg.open = False
            page.update()

        dlg = _dialog(
            title=ft.Text("Identifiants"),
            # Libellé au-dessus (pas en label flottant) : l'exemple
            # reste visible dans le champ vide (retour user).
            content=ft.Column(
                [ft.Column([ft.Text(f.data, size=CONSTANTS.TEXT_SM,
                                    color=LIGHT_GREY), f], spacing=4)
                 for f in fields.values()]
                + [ft.Column([ft.Text("Thème", size=CONSTANTS.TEXT_SM,
                                      color=LIGHT_GREY), theme_seg],
                             spacing=4, visible=False)],   # Mobile seul
                tight=True, spacing=CONSTANTS.SPACE_SM),
            actions=[_dlg_btn("Annuler", "cancel", on_click=_cancel),
                     _dlg_btn("Enregistrer", "primary", on_click=_save)])
        konami["dlg"], konami["keys"] = dlg, []
        ui_helpers.show_dialog(page, dlg)

    konami = {"dlg": None, "keys": []}

    def _konami(key):
        """↑↑↓↓←→←→BA dans la fenêtre Identifiants."""
        if not (konami["dlg"] and konami["dlg"].open):
            return
        keys = konami["keys"] = (
            konami["keys"] + [key.replace("Arrow", "").strip()])[-10:]
        if keys == ["Up", "Up", "Down", "Down", "Left", "Right", "Left",
                    "Right", "B", "A"]:
            konami["dlg"].open = False   # rien d'enregistré
            _pictor_toggle()

    def _open_pictor(e=None):
        """PictorSomni dans sa fenêtre, à côté de Hub (pas un outil de
        lot : ni barre de progression, ni STOP)."""
        def _run():
            env = {k: v for k, v in os.environ.items()
                   if not k.startswith("FLET_")}  # cf. _launch_tool
            data = os.path.join(_APP_DIR, "Data")
            try:
                code = subprocess.run(
                    [sys.executable, os.path.join(data, "PictorSomni.pyw")],
                    env=env, cwd=data, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL).returncode
            except OSError:
                code = 1
            if code == 3:
                _log_to_terminal("PictorSomni : mets d'abord Hub à jour",
                                 YELLOW)
            elif code > 0:
                _log_to_terminal("[ERREUR] PictorSomni ne s'est pas "
                                 "ouvert", RED)
        threading.Thread(target=_run, daemon=True).start()

    _TITLEBAR_ACCESSORY_TOOLS = [
        (ft.Icons.KEY_OUTLINED, "Identifiants", YELLOW, _open_identifiants),
        (ft.Icons.BLUETOOTH, "Recevoir un fichier via Bluetooth", BLUE,
         _launch_bluetooth),
        (ft.Icons.PRINT_OUTLINED,
         "Imprimer · clic droit : impressions récentes",
         CARAMEL, _launch_print),
        (ft.Icons.OPEN_IN_NEW, "Ouvrir l'explorateur", GREEN,
         _open_in_file_explorer),
    ]
    # Boutons carrés neutres, icône colorée, liseré fin (retour user).
    _TOOL_BTN_STYLE = ft.ButtonStyle(
        bgcolor={ft.ControlState.HOVERED: ui_helpers.mix(
                     "#FFFFFF", GREY, 0.08),
                 ft.ControlState.DEFAULT: GREY},
        shape=ft.RoundedRectangleBorder(radius=10),
        side=ft.BorderSide(1, ft.Colors.with_opacity(0.14, WHITE)))
    accessory_row = ft.Container(
        content=ft.Row([
            (lambda b, h: _files_drop(ft.GestureDetector(
                b, on_secondary_tap_up=_print_history),
                lambda ps: _launch_print())
             if h is _launch_print else b)(ft.IconButton(
                icon, icon_size=CONSTANTS.ICON_LG,
                height=CONSTANTS.HUB_TITLEBAR_TAP_HEIGHT,
                icon_color=color, on_click=handler, tooltip=tip,
                style=_TOOL_BTN_STYLE), handler)
            for icon, tip, color, handler in _TITLEBAR_ACCESSORY_TOOLS
        ], spacing=6, tight=True),
        margin=ft.Margin(0, 0, 8, 0),
    )
    accessory_menu = ft.Container(
        content=ft.PopupMenuButton(
            icon=ft.Icons.MORE_HORIZ, icon_color=ORANGE,
            icon_size=CONSTANTS.ICON_LG,
            tooltip="Autres actions",
            items=[
                ft.PopupMenuItem(
                    content=ft.Row([
                        ft.Icon(icon, color=color, size=CONSTANTS.ICON_SM),
                        ft.Text(tip, size=CONSTANTS.TEXT_SM, color=WHITE),
                    ], spacing=8),
                    on_click=handler)
                for icon, tip, color, handler in _TITLEBAR_ACCESSORY_TOOLS
            ],
        ),
        border=ft.Border.all(1, ORANGE), border_radius=8,
        margin=ft.Margin(0, 0, 8, 0), visible=False,
    )

    titlebar = ui_helpers.cine_glass(
        bgcolor=BACKGROUND, blur=False,
        height=STRIP_HEIGHT,
        padding=ft.Padding(0, 0, 8, 0),
        content=ft.WindowDragArea(
            ft.Row([
                ft.Container(
                    content=ft.Row([
                        ft.Icon(ft.Icons.HUB_OUTLINED, color=ORANGE, size=CONSTANTS.ICON_SM),
                        ft.Text(f"HUB  {CONSTANTS.APP_VERSION}", size=CONSTANTS.TEXT_LG,
                                color=WHITE, weight=ft.FontWeight.W_500),
                    ], spacing=6),
                    padding=ft.Padding(16, 0, 0, 0),
                ),
                ft.IconButton(
                    icon=ft.Icons.SYSTEM_UPDATE_ALT,
                    tooltip="Mettre à jour (git pull --rebase)",
                    on_click=_update_app,
                    icon_color=LIGHT_GREY,
                    icon_size=CONSTANTS.ICON_SM,
                ),
                ft.Container(width=12),
                open_menu_btn,
                files_path,
                # Accès tactile : toujours visibles, quelle que soit la surface
                # active (écran tactile = pas de fallback clavier/raccourci).
                # accessory_row/accessory_menu : un seul des deux visible à
                # la fois, basculé par _apply_titlebar_width (resize).
                accessory_row,
                accessory_menu,
                strip_btn,
                ft.Row([
                    ft.IconButton(ft.Icons.REMOVE, icon_size=CONSTANTS.ICON_SM, icon_color=YELLOW,
                                  on_click=_minimize, tooltip="Réduire"),
                    ft.IconButton(ft.Icons.FULLSCREEN, icon_size=CONSTANTS.ICON_SM, icon_color=BLUE,
                                  on_click=_toggle_maximize,
                                  tooltip="Maximiser / Restaurer"),
                    ft.IconButton(ft.Icons.CLOSE, icon_size=CONSTANTS.ICON_SM, icon_color=RED,
                                  on_click=_close, tooltip="Fermer"),
                ], spacing=0),
            ], vertical_alignment=ft.CrossAxisAlignment.CENTER),
        ),
    )

    # Seul l'onglet est raccourci sous les bandeaux : le rail des
    # onglets garde toute la hauteur (retour user).
    center_box = ft.Container(ft.Stack([
        ft.Container(center, left=0, top=0, right=0, bottom=0),
        pictor_box]), expand=True,
                              padding=ft.Padding.only(bottom=0))
    main_row = ft.Row([left_rail, center_box], expand=True, spacing=0,
                      vertical_alignment=ft.CrossAxisAlignment.STRETCH)
    # Bloc-notes + Terminal en calque par-dessus l'onglet (retour user :
    # ne plus écraser les onglets), côte à côte quand les deux sont
    # ouverts. left=60 : le rail gauche reste entièrement visible.
    notes_panel.expand = True
    terminal_panel.expand = True
    # Terminal à gauche, Bloc-notes à droite : même ordre que les
    # boutons de la barre du bas (retour user).
    panels_row = ft.Row([terminal_panel, notes_panel], spacing=4,
                        vertical_alignment=ft.CrossAxisAlignment.END)
    # Mails en bandeau à part, au-dessus du terminal/notes (retour user).
    panels_dock = ft.Container(content=ft.Column(
        [_mails["mails_panel"], panels_row], spacing=4, tight=True,
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
        left=60, right=0,
                               bottom=0)
    main_box = ft.Container(main_row, left=0, top=0, right=0, bottom=0)
    _dock["box"] = center_box
    body = ft.Column([
        ft.Divider(height=1, color=GREY),
        # main_row positionné plein cadre : contraintes fixes (un enfant
        # non positionné d'un Stack reçoit des contraintes lâches).
        ft.Stack([main_box, panels_dock], expand=True),
        statusbar,
    ], expand=True, spacing=0)

    # ═════════════════════════════════════════════════════════════════════
    #  Raccourcis clavier globaux — mêmes gestes que Dashboard.pyw
    #  (Ctrl+A/C/X/V/I/N/R, Suppr, Ctrl+↑ terminal). Actifs seulement sur la
    #  surface Fichiers, hors saisie texte (recherche/terminal) et dialogue
    #  ouvert ; la visionneuse installe son propre handler par-dessus
    #  celui-ci (_prev_keyboard) et le restaure à la fermeture.
    # ═════════════════════════════════════════════════════════════════════
    def _dialog_open():
        return any(getattr(o, "open", False) for o in page.overlay)

    _US_VK = {"-": 0xBD, "=": 0xBB, ",": 0xBC, ".": 0xBE, "/": 0xBF,
              ";": 0xBA, "'": 0xDE, "[": 0xDB, "]": 0xDD, "\\": 0xDC,
              "`": 0xC0, " ": 0x20}

    def _win_key_char(event):
        """Libellé US Flutter → caractère selon la disposition de la
        fenêtre active (ToUnicodeEx ; celle du thread Python est US). "" pour une touche morte ou non textuelle.
        ponytail: état des touches mortes tenu par Windows par thread."""
        import ctypes
        k = event.key
        vk = (_US_VK.get(k) or (ord(k) if len(k) == 1 and k.isalnum()
                                and k.isascii() else None))
        if vk is None:
            return ""
        u = ctypes.windll.user32
        st = (ctypes.c_ubyte * 256)()
        if event.shift:
            st[0x10] = 0x80
        if event.ctrl and event.alt:
            st[0x11] = st[0x12] = 0x80
        st[0x14] = u.GetKeyState(0x14) & 1  # Verr. Maj
        buf = ctypes.create_unicode_buffer(8)
        n = u.ToUnicodeEx(vk, u.MapVirtualKeyW(vk, 0), st, buf, 8, 0,
                          u.GetKeyboardLayout(u.GetWindowThreadProcessId(
                              u.GetForegroundWindow(), None)))
        return buf.value[:n] if n > 0 else ""

    def _on_global_key(event):
        ctrl = event.ctrl or event.meta
        # Windows : xterm.dart ne reçoit pas le texte tapé (seules les
        # touches spéciales passent) → on relaie les caractères au shell
        # quand la souris est sur le terminal. Flutter donne le libellé
        # US de la touche physique : on retraduit avec la disposition
        # Windows active (AZERTY, AltGr, accents morts).
        # Ctrl+Maj+C / Ctrl+Maj+V : copier la sélection / coller (Ctrl+C
        # reste l'interruption du shell).
        # Mac : Cmd+C / Cmd+V (Ctrl+C reste l'interruption).
        if _dialog_open():
            # Un dialogue a la main : rien vers le terminal ni l'arrière-
            # plan, la frappe va au champ du dialogue (retour user).
            return
        if (shell_term.get("hover") and event.key in ("C", "V")
                and ((event.ctrl and event.shift) or event.meta)):
            term = shell_term["term"]
            if event.key == "V":
                shell_term["paste_at"] = time.monotonic()
                term.paste()
                return

            async def _copy_sel():
                text = await term.get_selection_async()
                if text:
                    await ft.Clipboard().set(text)
                    await term.clear_selection_async()
            _run_task(_copy_sel)
            return
        if (os.name == "nt" and shell_term.get("hover")
                and (not (event.ctrl or event.alt)
                     or (event.ctrl and event.alt))):  # Ctrl+Alt = AltGr
            ch = _win_key_char(event)
            if ch:
                shell_term["write"](ch.encode())
                return
        # Échap efface la recherche active de la surface courante, QUE le
        # champ ait le focus ou non : l'usage normal est de chercher un
        # fichier puis de cliquer dessus pour le sélectionner, ce qui fait
        # perdre le focus du champ (retour user : Échap ne faisait plus
        # rien une fois la sélection commencée). Vérifié avant le
        # garde-fou _kb_suspend plus bas (qui ne s'applique qu'aux
        # raccourcis Ctrl+…/Suppr, pas à celui-ci) et avant tout dialogue
        # ouvert, pour ne pas voler l'Échap qui lui est destiné.
        if not ctrl and event.key == "Escape" and not _dialog_open():
            if state["surface"] == "files" and state.get("search"):
                _clear_search()
                return
            if state["surface"] == "liste" and liste_search["value"]:
                _liste_clear_search()
                return
        # Précédent/Suivant de la souris : sur Mac, le pilote de la souris
        # les envoie souvent comme raccourcis clavier (Cmd+[ / Cmd+], ou
        # Cmd+←/→) et non comme boutons (retour user). Hors champ de saisie
        # pour ne pas voler Cmd+← (début de ligne).
        # Clavier AZERTY : la touche US « [ » / « ] » que le pilote simule
        # arrive en « ^ » / « $ » (même touche physique).
        if state["surface"] == "files" and not _focused_input["name"] and (
                (ctrl and event.key in ("[", "]", "^", "$", "Arrow Left",
                                        "ArrowLeft", "Arrow Right",
                                        "ArrowRight"))
                or event.key in ("Browser Back", "Browser Forward")):
            if event.key in ("[", "^", "Arrow Left", "ArrowLeft",
                             "Browser Back"):
                _mouse_back()
            else:
                _mouse_forward()
            return
        if ctrl and event.shift and event.key in ("Arrow Up", "ArrowUp"):
            _toggle_terminal_fullscreen()
            return
        if ctrl and event.key in ("Arrow Up", "ArrowUp"):
            _toggle_terminal(None)
            return
        if ctrl and event.key in ("Arrow Down", "ArrowDown"):
            _toggle_notes(None)
            return
        if ctrl and event.key in ("Arrow Right", "ArrowRight"):
            _toggle_msgs()
            return
        if not ctrl and event.key in ("Arrow Up", "ArrowUp", "Arrow Down", "ArrowDown"):
            focused = _focused_input["name"]
            # Un champ non vide peut être une réponse multi-lignes en cours
            # de correction : les flèches doivent alors juste déplacer le
            # curseur, jamais écraser le texte par l'historique (retour
            # user, par sécurité). Exception : si on est déjà en train de
            # naviguer l'historique (idx non None), le champ contient un
            # message rappelé et pas un brouillon — les flèches doivent
            # continuer à faire défiler, sinon on resterait bloqué au
            # premier message rappelé.
            if (focused == "terminal"
                    and (not (terminal_input.value or "").strip()
                         or _history_idx["terminal"] is not None)):
                _history_navigate("terminal", event.key, terminal_input)
                return
            if (focused == "ai"
                    and (not (ai_input_field.value or "").strip()
                         or _history_idx["ai"] is not None)):
                _history_navigate("ai", event.key, ai_input_field)
                return
        # Ctrl+1..7 : onglets dans l'ordre du rail (audit, comptoir).
        if (ctrl and not event.shift and not _focused_input["name"]
                and (event.key or "") in "1234567" and event.key):
            i = int(event.key) - 1
            if i < len(SURFACES):
                _select_surface(SURFACES[i][0])
            return
        if (_kb_suspend["count"] > 0 or _dialog_open()
                # Survol Fichiers : passe-droit seulement pour sa propre
                # recherche. Notes/Mails en saisie : jamais (retour user,
                # Ctrl+V collait des fichiers en tapant du texte).
                or (_text_focused() and not (
                    _files_hover_state["on"]
                    and _TEXT_FOCUS_ONLY(search_field))
                    and not _files_owns_keys())
                or state["surface"] != "files"):
            return
        key = (event.key or "").upper()
        if event.key == "F2" and selected:
            _rename_item(list(selected))
            return
        if ctrl:
            if key == "A":
                _toggle_all(None)
            elif key == "C" and selected:
                _do_copy(list(selected))
            elif key == "X" and selected:
                _do_cut(list(selected))
            elif key == "V":
                _do_paste()
            elif key == "I":
                _invert(None)
            elif key == "D":
                _select_same_date(None)
            elif key == "N":
                _create_folder_here()
            elif key == "R":
                _refresh_folder()
            elif key == "P" and selected:
                _launch_print()
            elif key == "M" and selected:
                _mail_selected(list(selected))
            elif key == "T" and selected:
                _task_selected(list(selected))
        elif event.key == "Delete" and selected:
            _do_delete(list(selected))

    def _on_key_escape(event):
        _konami(event.key or "")
        # Simple lettre tapée : rien à redessiner. Sinon Flet compare
        # toute la page à chaque frappe (cf. _hover des tuiles).
        if len(event.key or "") == 1 and not (event.ctrl or event.meta):
            ft.context.disable_auto_update()
        # Échap ferme dialogue / fiche sans enregistrer, avant le reste.
        if event.key == "Escape" and ui_helpers.escape_close(page):
            return
        _on_global_key(event)

    page.on_keyboard_event = _on_key_escape

    # Pi injoignable : données servies par le PC du magasin.
    secours_banner = ft.Container(
        content=ft.Row([
            ft.Icon(ft.Icons.WIFI_OFF, color="#1A0000",
                    size=CONSTANTS.ICON_SM),
            ft.Text("Mode secours", color="#1A0000",
                    weight=ft.FontWeight.BOLD, size=CONSTANTS.TEXT_SM),
        ], alignment=ft.MainAxisAlignment.CENTER, spacing=8),
        bgcolor=RED, padding=ft.Padding(0, 6, 0, 6), visible=False)

    def _secours_changed(on):
        async def _do():
            secours_banner.visible = on
            secours_banner.update()
            toasts_msg = "Mode secours" if on else "Pi revenu"
            await toasts.show(toasts_msg, RED if on else GREEN)
        _run_task(_do)

    hub_secours.on_change(_secours_changed)

    page.add(ft.Column([
        titlebar,
        secours_banner,
        body,
    ], expand=True, spacing=0))
    _apply_titlebar_width()   # état initial : pas d'attente du 1er resize
    hub_secours.start()

    def _auto_update():
        started = time.monotonic()
        done = auto_update.pull()
        if not done:
            return

        async def _relaunch():
            _log_to_terminal(f"🔄 Mise à jour {done[0]} → {done[1]}, "
                             "redémarrage…", BLUE)
            await asyncio.sleep(0.4)
            auto_update.relaunch()
            await asyncio.sleep(0.2)
            try:
                await page.window.close()
            except Exception:
                pass
            os._exit(0)

        # Juste après le lancement : on relance d'office. Si le pull a
        # traîné (réseau lent), Charles travaille peut-être déjà : on
        # propose plutôt de relancer.
        if time.monotonic() - started < 20:
            _run_task(_relaunch)
            return

        async def _tell():
            def _close(e):
                dlg.open = False
                page.update()

            def _now(e):
                _close(e)
                _run_task(_relaunch)
            dlg = _dialog(
                title=ft.Text("Hub mis à jour"),
                content=ft.Text(f"{done[0]} → {done[1]}", color=WHITE),
                actions=[_dlg_btn("Plus tard", "cancel", on_click=_close),
                         _dlg_btn("Relancer", "primary", on_click=_now)])
            ui_helpers.show_dialog(page, dlg)
        _run_task(_tell)

    threading.Thread(target=_auto_update, daemon=True).start()

    # Aucun dossier sélectionné au lancement -> restaure les onglets
    # laissés ouverts à la fermeture précédente (retour user : un
    # redémarrage/une mise à jour ne doit pas faire perdre les dossiers
    # ouverts volontairement en cours de travail). À défaut, repli sur le
    # dernier dossier ouvert, sinon un dossier standard multiplateforme
    # (retour user : demander à l'IA de générer une image juste après le
    # lancement, sans dossier ouvert, faisait clignoter l'interface et
    # perdre le message — un dossier toujours ouvert évite cet état).
    async def _isdir_within(path, timeout=5.0):
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(os.path.isdir, path), timeout)
        except asyncio.TimeoutError:
            _log_to_terminal(f"[WARN] Injoignable, ignoré : {path}")
            return False

    if not state["folder"]:
        async def _initial_navigate():
            # Différé après le premier rendu : naviguer en synchrone ici
            # retardait l'apparition de la fenêtre de plusieurs secondes
            # quand le dernier dossier ouvert est un partage NAS lent
            # (os.path.isdir + scandir réseau AVANT le premier paint).
            # La coquille s'affiche d'abord, le dossier se remplit juste
            # derrière.
            # Voile d'abord, le temps que la fenêtre s'agrandisse ; le
            # dossier se charge ensuite puis apparaît en cascade (retour
            # user : rien ne doit bouger pendant l'agrandissement).
            ui_helpers.set_busy_veil(files_veil, True)
            page.update()
            await asyncio.sleep(0.9 if CONSTANTS.MAXIMIZED else 0.05)
            await _first_load()
            if state["surface"] == "files":
                _cascade_in(_cascade_target("files"),
                            head=_files_head())

        async def _first_load():
            saved_folders, saved_active = _startup_tabs, _startup_tabs_active
            # isdir() sur un partage injoignable (Pi éteint, hors réseau)
            # bloquait toute l'interface jusqu'au timeout de l'OS, parfois
            # plus d'une minute (retour user) : vérif en thread, 5 s max
            # par dossier, puis on passe au suivant.
            saved_folders = [p for p in saved_folders
                             if p and await _isdir_within(p)]
            if saved_folders:
                # Le tout premier onglet (créé plus haut, vide) accueille
                # le premier dossier sauvegardé ; les suivants sont
                # ajoutés dans l'ordre où ils étaient ouverts. Contenu/
                # sélection restent chargés à la demande (cf. commentaire
                # de tête sur `tabs`), donc rien n'est scanné ici pour les
                # onglets qu'on ne restaure pas en tant qu'onglet actif.
                tabs[0]["folder"] = saved_folders[0]
                for folder in saved_folders[1:]:
                    _next_tab_id["n"] += 1
                    tabs.append({"id": _next_tab_id["n"], "folder": folder,
                                "selected": []})
                active_idx = (saved_active if 0 <= saved_active < len(tabs)
                              else 0)
                _restore_tab(tabs[active_idx]["id"])
                return
            # Seul le dernier dossier est tenté : sinon dossier utilisateur
            # (retour user), plutôt que 5 s d'attente par récent mort.
            recent = _load_recent()[:1]
            default_folder = (recent[0] if recent
                              and await _isdir_within(recent[0])
                              else os.path.expanduser("~"))
            _navigate(default_folder)

        _run_task(_initial_navigate)

    _run_task(_focus_active_surface)
    _mic_hotkey_start()
    _mouse_buttons_start()

    # Scan initial synchrone (rapide, cf. _get_removable_drives) puis
    # relais par le thread de fond toutes les 3 s (comme Dashboard.pyw) :
    # le menu Ouvrir a donc toujours une liste prête, même au tout
    # premier clic après le lancement de Hub.
    drives_state["list"] = _get_removable_drives()
    threading.Thread(target=_poll_removable_drives, daemon=True).start()

    # Identifiants : plus d'ouverture automatique au démarrage.

    if CONSTANTS.MAXIMIZED:
        async def _delayed_maximize():
            # Même délai que Dashboard.pyw:10874-10883 : `maximized=True`
            # fixé trop tôt (avant que la fenêtre soit réellement affichée)
            # ne prend pas toujours effet.
            await asyncio.sleep(0.15)
            if platform.system() == "Darwin":
                page.window.maximized = False
                page.update()
                await asyncio.sleep(0.05)
            page.window.maximized = True
            page.update()

        _run_task(_delayed_maximize)


def _install_crash_logger():
    # Le terminal se ferme souvent avant que Charles ait pu copier une
    # trace en cas de plantage (crash de l'event loop Flet, thread IA...) —
    # on la persiste donc dans un fichier pour pouvoir la relire après coup.
    import traceback as _tb
    log_path = CONSTANTS.state_file(".hub_crash.log")

    def _log_exc(exc_type, exc_value, exc_tb):
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"\n{'=' * 70}\n{datetime.datetime.now().isoformat()}\n")
            f.writelines(_tb.format_exception(exc_type, exc_value, exc_tb))
        sys.__excepthook__(exc_type, exc_value, exc_tb)

    sys.excepthook = _log_exc

    def _log_thread_exc(args):
        _log_exc(args.exc_type, args.exc_value, args.exc_traceback)

    threading.excepthook = _log_thread_exc


if __name__ == "__main__":
    _install_crash_logger()
    ft.run(main)
