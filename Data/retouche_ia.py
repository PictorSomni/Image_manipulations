# -*- coding: utf-8 -*-
"""
Retouche IA par sélection — onglet « IA » de Retouche photo.pyw
================================================================

Sélectionnez une zone d'une image et envoyez-la à Gemini (Nano Banana 2.1 /
gemini-3.1-flash-image-preview) pour la modifier, puis réintégrez le résultat
dans l'image originale à taille exacte.

Flux de travail :
  1. L'image s'ouvre depuis FOLDER_PATH / SELECTED_FILES (env) ou via Ouvrir…
  2. Sélectionnez une zone :
       - clic gauche + glisser -> rectangle littéral (ex. zone à combler)
       - clic simple (sans glisser) -> masque précis de l'objet sous le
         curseur, via SAM2 (ex. remplacer un objet)
  3. Décrivez la retouche dans le champ texte
  4. Cliquez « Envoi à l'IA »
  5. La zone modifiée est réintégrée dans l'image à ses dimensions exactes
  6. Annulez (Ctrl+Z) ou Enregistrez / Enregistrez sous… (Ctrl+S)

Raccourcis clavier (Cmd ou Ctrl indifféremment) :
  Ctrl+Z  : annuler la dernière retouche
  Ctrl+S  : enregistrer
  Échap   : abandonner l'envoi Gemini en cours, sinon effacer la sélection

Dépendances :
  flet, Pillow, google-genai (pip install google-genai)
  torch, sam2 (optionnel — sélection d'objet au clic ; sans eux, seul le
  rectangle glisser-déposer reste disponible, cf. SAM2_AVAILABLE)

Variables d'environnement reconnues :
  GEMINI_API_KEY  — clé d'API Gemini (ou fichier .env)
  FOLDER_PATH     — dossier source des images
  SELECTED_FILES  — noms de fichiers séparés par « | »
"""


import flet as ft
import flet.canvas as cv
import os
import io
import base64
import asyncio
import contextlib
import functools
import importlib.util
import json
import threading
import time
import shutil
from pathlib import Path
import sys
import requests
import credentials

sys.path.insert(0, str(Path(__file__).resolve().parent))
import CONSTANTS
import ai_ops
import image_ops
import ui_helpers
import meta_ai
from ai_tools import _gemini_generate_image

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps

###############################################################
#                        PALETTE                              #
###############################################################
DARK       = CONSTANTS.COLOR_DARK
BG_UI      = CONSTANTS.COLOR_BACKGROUND
GREY       = CONSTANTS.COLOR_GREY
LIGHT_GREY = CONSTANTS.COLOR_LIGHT_GREY
BLUE       = CONSTANTS.COLOR_BLUE
VIOLET     = CONSTANTS.COLOR_VIOLET
GREEN      = CONSTANTS.COLOR_GREEN
ORANGE     = CONSTANTS.COLOR_ORANGE
YELLOW     = CONSTANTS.COLOR_YELLOW
RED        = CONSTANTS.COLOR_RED
WHITE      = CONSTANTS.COLOR_WHITE

def input_border(color, focused_color=None):
    """OutlineInputBorder helper (border_color/focused_border_color
    are deprecated since Flet 1.0.0)."""
    # Trait plus épais au focus (retour user), comme CONSTANTS.input_border.
    return {
        ft.ControlState.DEFAULT: ft.OutlineInputBorder(
            side=ft.BorderSide(color=color)),
        ft.ControlState.FOCUSED: ft.OutlineInputBorder(
            side=ft.BorderSide(2, focused_color or color)),
    }


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tiff", ".tif", ".bmp", ".webp"}
DPI = CONSTANTS.DPI

# ---- Modèles IA locaux (.pth / .safetensors via spandrel) ----
_MODELS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")
os.makedirs(_MODELS_DIR, exist_ok=True)

ESRGAN_AVAILABLE = (
    importlib.util.find_spec("torch")    is not None
    and importlib.util.find_spec("spandrel") is not None
)
REMBG_AVAILABLE = importlib.util.find_spec("rembg") is not None
_SAM2_CKPT_PATH = os.path.join(_MODELS_DIR, CONSTANTS.SAM2_CHECKPOINT)
_SAM2_PKG_MISSING = (
    importlib.util.find_spec("torch") is None
    or importlib.util.find_spec("sam2") is None
)
SAM2_AVAILABLE = (
    not _SAM2_PKG_MISSING and os.path.isfile(_SAM2_CKPT_PATH)
)


def _sam2_unavailable_reason() -> str:
    """Message précis (paquet vs checkpoint) pour guider l'installation."""
    if _SAM2_PKG_MISSING:
        return (
            "Sélection d'objet indisponible : pip install "
            "git+https://github.com/facebookresearch/sam2.git — "
            "glissez pour un rectangle")
    return (
        "Sélection d'objet indisponible : téléchargez "
        f"{CONSTANTS.SAM2_CHECKPOINT} depuis "
        "https://dl.fbaipublicfiles.com/segment_anything_2/092824/"
        f"{CONSTANTS.SAM2_CHECKPOINT} et placez-le dans "
        f"{_MODELS_DIR} — glissez pour un rectangle")


# Logique partagée avec Hub.pyw (tiroir IA) : device torch + liste des
# modèles locaux, extraits dans ai_ops.py pour ne plus être dupliqués.
_pick_torch_device = ai_ops._pick_torch_device
_list_pth_models = ai_ops.list_pth_models

###############################################################
#                       UTILITAIRES                           #
###############################################################

def image_to_b64(img: Image.Image, fmt: str = "JPEG", quality: int = 92) -> str:
    buf = io.BytesIO()
    if fmt == "JPEG" and img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGB")
    img.save(buf, format=fmt, quality=quality)
    return base64.b64encode(buf.getvalue()).decode("utf-8")


class _LazyState(dict):
    """État de l'outil dont l'image de travail peut être « en attente » :
    `bake` (fonction sans argument) la calcule en pleine résolution.
    Toute lecture de ``state["work_img"]`` la calcule d'abord si besoin
    (synchrone) ; `peek` lit sans calculer (aperçu, tailles). Écrire
    ``state["work_img"]`` annule l'attente. `derived` = l'image de
    travail est le composite du détourage (aperçu rendu à part)."""

    bake = None
    derived = False

    def __getitem__(self, key):
        if key == "work_img" and self.bake is not None:
            self.flush(self.bake())
        return super().__getitem__(key)

    def __setitem__(self, key, value):
        if key == "work_img":
            self.bake = None
            self.derived = False
        super().__setitem__(key, value)

    def flush(self, img) -> None:
        self.bake = None
        super().__setitem__("work_img", img)

    def peek(self, key):
        return super().__getitem__(key)


# ── Prompts fréquents + historique (fichiers locaux, non versionnés) ─────
_APP_DIR = os.path.dirname(os.path.abspath(__file__))
_PROMPT_PRESETS_FILE = CONSTANTS.state_file(".ai_prompt_presets.json")
_PROMPT_HISTORY_FILE = CONSTANTS.state_file(".ai_prompt_history.json")
_PROMPT_HISTORY_MAX = 20
_DEFAULT_PROMPT_PRESETS = [
    "Supprime cet objet et reconstruis l'arrière-plan",
    "Enlève les reflets",
    "Enlève les taches et imperfections de la peau",
    "Lisse la peau naturellement, sans effet plastique",
    "Blanchis légèrement les dents",
    "Remplace le ciel par un ciel bleu léger",
]


def _load_prompt_presets() -> list:
    """Puces de prompts : liste éditable par l'utilisateur dans le JSON —
    créé avec des valeurs par défaut au premier lancement."""
    try:
        with open(_PROMPT_PRESETS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return [p for p in data if isinstance(p, str) and p.strip()]
    except Exception:
        try:
            with open(_PROMPT_PRESETS_FILE, "w", encoding="utf-8") as f:
                json.dump(_DEFAULT_PROMPT_PRESETS, f,
                          ensure_ascii=False, indent=2)
        except OSError:
            pass
        return list(_DEFAULT_PROMPT_PRESETS)


def _load_prompt_history() -> list:
    try:
        with open(_PROMPT_HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return [p for p in data if isinstance(p, str) and p.strip()]
    except Exception:
        return []


def _save_prompt_history(history: list) -> None:
    try:
        with open(_PROMPT_HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(history[:_PROMPT_HISTORY_MAX], f,
                      ensure_ascii=False, indent=2)
    except OSError:
        pass


###############################################################
#                       INTERFACE                             #
###############################################################

async def main(page: ft.Page) -> None:
    # Intégré comme onglet « IA » de Retouche photo.pyw (page = proxy
    # _TabPage) : pas de barre de titre propre, pas de maximisation.
    embedded = getattr(page, "embedded", False)
    page.title = f"Retouche IA par sélection  v{CONSTANTS.APP_VERSION}"
    page.theme_mode = ft.ThemeMode.DARK
    # Même arrondi de boutons que le Hub (CONSTANTS.BUTTON_RADIUS).
    _btn_style = ft.ButtonStyle(shape=ft.RoundedRectangleBorder(
        radius=CONSTANTS.BUTTON_RADIUS))
    page.dark_theme = page.theme = ft.Theme(
        button_theme=ft.ButtonTheme(style=_btn_style),
        icon_button_theme=ft.IconButtonTheme(style=_btn_style),
        text_button_theme=ft.TextButtonTheme(style=_btn_style),
        outlined_button_theme=ft.OutlinedButtonTheme(style=_btn_style),
        filled_button_theme=ft.FilledButtonTheme(style=_btn_style))

    def _seg(options, value, color=BLUE, on_change=None, **kwargs):
        # Boutons glissants à la place des menus déroulants ;
        # options = [(valeur, libellé)], valeur lue par _seg_value().
        texts = [ft.Text(label, size=12) for _v, label in options]

        def _restyle():
            for i, t in enumerate(texts):
                t.color = DARK if i == seg.selected_index else WHITE

        def _changed(e):
            _restyle()
            seg.update()
            if on_change:
                on_change(e)

        seg = ft.CupertinoSlidingSegmentedButton(
            selected_index=[v for v, _l in options].index(value),
            controls=texts, thumb_color=color, bgcolor=DARK,
            on_change=_changed, data=[v for v, _l in options], **kwargs)
        _restyle()
        return seg

    def _seg_value(seg):
        return seg.data[seg.selected_index]

    # Boutons d'overlay colorés comme dans le Hub (_dlg_btn).
    _DLG_COLORS = {"primary": BLUE, "cancel": CONSTANTS.COLOR_BLUE_DARK,
                   "danger": RED}

    def _dlg_btn(label, kind="primary", **kwargs):
        return ft.Button(label, bgcolor=_DLG_COLORS[kind], color=DARK,
                         **kwargs)
    page.bgcolor = BG_UI
    # Flet ajoute 10px de marge par défaut sur les 4 côtés de la page
    # (View.padding), non comptés par _LEFT_CHROME_W/_TITLEBAR_H plus bas
    # -> décalage systématique entre l'image affichée et les coordonnées
    # de sélection calculées (retour user).
    page.padding = 0
    page.window.title_bar_hidden = True
    page.window.title_bar_buttons_hidden = True
    await page.window.to_front()

    # ── Collecte des images ──────────────────────────────────────────────────
    source_folder: str = os.environ.get(
        "FOLDER_PATH", os.path.dirname(os.path.abspath(__file__))
    )
    selected_env: str = os.environ.get("SELECTED_FILES", "")

    all_images: list[str] = []
    if os.path.isdir(source_folder):
        preferred = set(selected_env.split("|")) if selected_env else set()
        all_images = sorted(
            [
                e.path
                for e in os.scandir(source_folder)
                if os.path.splitext(e.name)[1].lower() in IMAGE_EXTENSIONS
                and (not preferred or os.path.basename(e.path) in preferred)
            ],
            key=lambda p: os.path.basename(p).lower(),
        )

    # ── État ─────────────────────────────────────────────────────────────────
    state = _LazyState({
        "index":        0,
        "source_path":  None,
        "orig_img":     None,
        "work_img":     None,
        "undo_img":     None,
        # Appel Gemini en vol, pour pouvoir l'abandonner (cf. _gemini_wait).
        "gemini_task":  None,
        "selection":    None,   # (x1, y1, x2, y2) en coordonnées IMAGE
        "selection_mask": None, # masque PIL "L" (objet SAM2), taille = sélection, ou None si rectangle
        "drag_start":   None,   # (cx, cy) canvas — début rubber band
        "drag_current": None,   # (cx, cy) canvas — position courante
        "render_info":  None,   # (tw, th, ox, oy, sx, sy)
        "view_size":    (1200, 800),
        "working":      False,
        "sel_mode":     False,  # True = sélection, False = navigation
        "modified":     False,  # True si des modifications n'ont pas été enregistrées
        "rembg_active": False,  # True si le fond a été supprimé
        "rembg_rgba":   None,   # Image RGBA résultat rembg (conservé pour changer le fond)
        "rembg_before": None,   # work_img avant suppression du fond
        "bg_pick_active": False,  # True = pipette (mode Instantané) armée, attend un clic-glissé
        # Cache de la dernière retouche Gemini pour réajuster le fondu à la volée
        "retouch_fit":  None,   # Image RGB brute Gemini, redimensionnée à la sélection
        "retouch_base": None,   # Image de travail avant collage de la retouche
        "retouch_sel":  None,   # (x1, y1, x2, y2) de la retouche
        "retouch_mask": None,   # masque PIL "L" (objet SAM2) pour le fondu, ou None si rectangle
    })

    # Cache spandrel : un objet ModelDescriptor par fichier modèle
    _custom_model_cache: dict = {}

    # ── SAM2 : segmentation d'objet au clic ─────────────────────────────────
    # Le prédicteur (chargement du checkpoint) et l'encodage de l'image
    # courante sont coûteux — mis en cache pour que seuls les clics suivants
    # sur la MÊME image restent quasi-instantanés (predict() seul, sans
    # re-passer par l'encodeur).
    _sam2_state: dict = {"predictor": None, "embedded_img_id": None}
    # Verrou : le préchauffage en arrière-plan (_sam2_prewarm) et un clic
    # utilisateur (_sam2_segment_point, via asyncio.to_thread) peuvent se
    # chevaucher — jamais deux set_image/predict concurrents.
    _sam2_lock = threading.Lock()

    def _get_sam2_predictor():
        if _sam2_state["predictor"] is not None:
            return _sam2_state["predictor"]
        from sam2.build_sam import build_sam2
        from sam2.sam2_image_predictor import SAM2ImagePredictor
        device = _pick_torch_device()
        ckpt = os.path.join(_MODELS_DIR, CONSTANTS.SAM2_CHECKPOINT)
        model = build_sam2(CONSTANTS.SAM2_CONFIG, ckpt_path=ckpt, device=device)
        predictor = SAM2ImagePredictor(model)
        _sam2_state["predictor"] = predictor
        return predictor

    def _sam2_embed(img: Image.Image) -> None:
        """Encode `img` dans le prédicteur si ce n'est pas déjà fait.
        À appeler sous _sam2_lock."""
        import numpy as _np
        predictor = _get_sam2_predictor()
        img_id = id(img)
        if _sam2_state["embedded_img_id"] != img_id:
            predictor.set_image(_np.array(img.convert("RGB")))
            _sam2_state["embedded_img_id"] = img_id

    def _sam2_segment_point(img: Image.Image, ix: int, iy: int) -> Image.Image | None:
        """Masque PIL "L" (255 = objet) de l'objet sous le point (ix, iy) en
        coordonnées image, ou None en cas d'échec. Appeler hors thread UI
        (asyncio.to_thread) : l'encodage + la prédiction sont bloquants."""
        import numpy as _np
        with _sam2_lock:
            _sam2_embed(img)
            masks, scores, _logits = _sam2_state["predictor"].predict(
                point_coords=_np.array([[ix, iy]]),
                point_labels=_np.array([1]),
                multimask_output=True,
            )
        best = masks[int(_np.argmax(scores))]
        return Image.fromarray((best * 255).astype("uint8"), mode="L")

    def _sam2_prewarm(img: Image.Image) -> None:
        """Charge le checkpoint + encode l'image courante en arrière-plan
        dès le chargement d'une photo : le premier clic objet devant un
        client ne paie plus ni le chargement du modèle ni l'encodage
        (plusieurs secondes à froid — retour user sur la latence)."""
        try:
            with _sam2_lock:
                if (state.peek("work_img") or state["orig_img"]) is not img:
                    return   # l'utilisateur a déjà changé d'image
                _sam2_embed(img)
        except Exception:
            pass   # préchauffage best-effort : le clic réel réessaiera

    # ── Éléments UI ──────────────────────────────────────────────────────────
    status_text    = ft.Text("", size=12, color=LIGHT_GREY)
    image_label    = ft.Text("—", size=13, color=WHITE, expand=True,
                             text_align=ft.TextAlign.CENTER)
    counter_text   = ft.Text("", size=12, color=LIGHT_GREY)
    progress_bar   = ft.ProgressBar(color=BLUE, bgcolor=GREY, visible=False)
    sel_info       = ft.Text(
        "Aucune sélection — clic pour un objet, glisser pour une zone",
        size=11, color=LIGHT_GREY,
    )

    # Slider de fondu des bords, visible seulement après une retouche Gemini.
    feather_slider = ft.Slider(
        min=0, max=0.4, divisions=40,
        value=CONSTANTS.AI_RETOUCH_FEATHER_RATIO,
        label="{value}", active_color=BLUE,
    )
    feather_row = ft.Column(
        [ft.Text("Fondu des bords", size=11, color=LIGHT_GREY), feather_slider],
        spacing=0, visible=False,
    )

    # Curseur dédié à l'objet SAM2 (masque, pas rectangle) : élargit le
    # masque AVANT d'écrire la retouche (retour user — voir et ajuster la
    # zone affectée avant de décrire ce qu'on veut à cet endroit, pas
    # après). Vit dans inpaint_dialog (cf. plus bas), visible seulement
    # pour une retouche par objet — un rectangle n'a pas de "contour" à
    # élargir. Valeur = fraction du plus petit côté de l'OBJET détecté
    # (pas des px fixes, cf. CONSTANTS.SAM2_MASK_DILATE_RATIO*).
    dilate_slider = ft.Slider(
        min=0, max=CONSTANTS.SAM2_MASK_DILATE_RATIO_MAX, divisions=50,
        value=CONSTANTS.SAM2_MASK_DILATE_RATIO,
        label="{value}", active_color=BLUE,
    )
    dilate_row = ft.Column(
        [ft.Text("Taille du masque", size=11, color=LIGHT_GREY), dilate_slider],
        spacing=0, visible=False,
    )

    # Qualité Gemini pour la retouche : une petite zone (ex. 200 px) n'a
    # pas besoin de 4K (coût/temps), une grande zone en profite (retour
    # user : impression, la qualité prime dès que la zone est grande).
    retouch_quality_dropdown = _seg(
        [(q, q) for q in ("1K", "2K", "4K")], "1K")

    # Modèle de retouche : NB3 ou NB2.1 (Gemini).
    # Muse masqué (code gardé) : remettre ("muse-image-1.0", "Muse").
    retouch_model_dropdown = _seg(
        [("gemini-nano-banana-3", "NB3"),
         ("gemini-nano-banana-2.1", "NB2.1")],
        "gemini-nano-banana-3", color=VIOLET,
        on_change=lambda e: (
            setattr(retouch_quality_dropdown, "visible",
                    _seg_value(retouch_model_dropdown) != "muse-image-1.0"),
            retouch_quality_dropdown.update()))

    prompt_field = ft.TextField(
        label="Décrivez la retouche souhaitée",
        hint_text='ex : "Remplace le ciel par un coucher de soleil"',
        multiline=True,
        min_lines=3,
        max_lines=6,
        bgcolor=GREY,
        border=input_border(LIGHT_GREY, BLUE),
        color=WHITE,
        label_style=ft.TextStyle(color=LIGHT_GREY),
    )

    # ── Puces de prompts fréquents + historique des derniers envois ──────
    # Moins de frappe devant un client : un clic remplit le champ, la
    # description reste modifiable avant l'envoi. Liste éditable dans
    # .ai_prompt_presets.json, historique persisté par _prompt_history_add.
    _prompt_history: list = _load_prompt_history()
    preset_chips_row = ft.Row(wrap=True, spacing=6, run_spacing=6)
    history_menu = ft.PopupMenuButton(
        icon=ft.Icons.HISTORY,
        icon_color=LIGHT_GREY,
        tooltip="Derniers prompts envoyés",
        items=[],
    )
    prompt_aids = ft.Column(
        [
            ft.Row(
                [ft.Text("Suggestions", size=11, color=LIGHT_GREY),
                 history_menu],
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            preset_chips_row,
        ],
        spacing=2,
    )

    def _apply_prompt_text(text: str) -> None:
        prompt_field.value = text
        send_btn.disabled = not (state["selection"] is not None
                                 and bool(text.strip()))
        page.update()

    def _prompt_chip(text: str) -> ft.Container:
        # Libellé raccourci sur la puce, texte complet en tooltip.
        label = text if len(text) <= 34 else text[:32] + "…"
        return ft.Container(
            content=ft.Text(label, size=11, color=WHITE),
            padding=ft.Padding(10, 5, 10, 5),
            border_radius=14,
            bgcolor=GREY,
            ink=True,
            tooltip=text,
            on_click=lambda e, t=text: _apply_prompt_text(t),
        )

    def _refresh_prompt_aids() -> None:
        preset_chips_row.controls = [
            _prompt_chip(p) for p in _load_prompt_presets()]
        history_menu.items = [
            ft.PopupMenuItem(
                content=ft.Text(p if len(p) <= 60 else p[:58] + "…",
                                size=12),
                on_click=lambda e, t=p: _apply_prompt_text(t),
            )
            for p in _prompt_history
        ] or [ft.PopupMenuItem(
            content=ft.Text("Aucun prompt envoyé", size=12,
                            color=LIGHT_GREY))]

    def _prompt_history_add(text: str) -> None:
        text = text.strip()
        if not text:
            return
        if text in _prompt_history:
            _prompt_history.remove(text)
        _prompt_history.insert(0, text)
        del _prompt_history[_PROMPT_HISTORY_MAX:]
        _save_prompt_history(_prompt_history)
        _refresh_prompt_aids()

    _refresh_prompt_aids()

    preview_img = ft.Image(
        src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGBgAAAABQABpfZFQAAAAABJRU5ErkJggg==",
        fit=ft.BoxFit.CONTAIN,
        gapless_playback=True,
        visible=False,
    )

    sel_canvas = cv.Canvas(expand=True, shapes=[])

    # Feedback visuel pendant la segmentation SAM2 (retour user : "je ne
    # sais pas si ça travaille") — anneau natif positionné exactement au
    # point cliqué, plus visible qu'un simple changement de texte.
    busy_ring = ft.ProgressRing(width=26, height=26, stroke_width=3, color=BLUE)
    busy_ring_wrap = ft.Container(content=busy_ring, left=0, top=0, visible=False)

    preview_placeholder = ft.Container(
        content=ft.Column(
            [
                ft.Icon(ft.Icons.PHOTO_CAMERA, size=56, color=LIGHT_GREY),
                ft.Text("Aucune image chargée", color=LIGHT_GREY, size=13),
                ft.Text(
                    "Ouvrez une image ou placez-en dans le dossier lancé",
                    color=LIGHT_GREY, size=11,
                ),
            ],
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            alignment=ft.MainAxisAlignment.CENTER,
            spacing=12,
        ),
        expand=True,
        alignment=ft.Alignment(0, 0),
        border=ft.Border.all(1, GREY),
        border_radius=8,
        bgcolor=DARK,
    )

    send_btn = ft.Button(
        "Envoi à l'IA",
        icon=ft.Icons.AUTO_FIX_HIGH,
        bgcolor=BLUE,
        color=DARK,
        disabled=True,
        tooltip="Envoyer la sélection à l'IA pour modification",
    )
    # Un appel Gemini peut durer une à deux minutes ; jusqu'ici le bouton se
    # désactivait et il n'existait aucune sortie avant le délai d'expiration
    # (2 min en retouche, 5 en extension). Ce bouton prend sa place pendant
    # l'attente — même principe que l'arrêt du lot dans Retouche par lot.
    cancel_gemini_btn = ft.Button(
        "Annuler l'envoi",
        icon=ft.Icons.STOP,
        bgcolor=RED,
        color=DARK,
        visible=False,
        tooltip="Abandonner l'attente et reprendre la main",
    )
    undo_btn = ft.Button(
        "Annuler la retouche",
        icon=ft.Icons.UNDO,
        bgcolor=GREY,
        color=ORANGE,
        disabled=True,
        tooltip="Revenir à l'état avant la dernière retouche IA",
    )
    save_btn = ft.Button(
        "Enregistrer",
        icon=ft.Icons.SAVE,
        style=ft.ButtonStyle(
            bgcolor={
                ft.ControlState.DEFAULT:  GREEN,
                ft.ControlState.DISABLED: GREY,
            },
            color={
                ft.ControlState.DEFAULT:  WHITE,
                ft.ControlState.DISABLED: LIGHT_GREY,
            },
        ),
        disabled=True, visible=not embedded,
        tooltip="Enregistrer dans le sous-dossier Retouche/",
    )
    open_btn = ft.Button(
        "Ouvrir une image",
        icon=ft.Icons.FOLDER_OPEN,
        bgcolor=GREY,
        color=WHITE,
    )
    prev_btn = ft.IconButton(
        icon=ft.Icons.CHEVRON_LEFT,
        icon_color=WHITE,
        bgcolor=GREY,
        disabled=True,
        tooltip="Image précédente",
    )
    next_btn = ft.IconButton(
        icon=ft.Icons.CHEVRON_RIGHT,
        icon_color=WHITE,
        bgcolor=GREY,
        disabled=True,
        tooltip="Image suivante",
    )
    clear_sel_btn = ft.TextButton(
        "Effacer la sélection",
        icon=ft.Icons.CLEAR,
        style=ft.ButtonStyle(color=LIGHT_GREY),
    )

    # ── Helpers de rendu ─────────────────────────────────────────────────────

    def _compute_render_info() -> None:
        img = state.peek("work_img") or state["orig_img"]
        if img is None:
            state["render_info"] = None
            return
        vw, vh = state["view_size"]
        ow, oh = img.size
        scale = min(vw / ow, vh / oh)
        tw = round(ow * scale)
        th = round(oh * scale)
        ox = (vw - tw) // 2
        oy = (vh - th) // 2
        state["render_info"] = (tw, th, ox, oy, scale, scale)

    def _display_to_image(cx: float, cy: float) -> tuple[int | None, int | None]:
        info = state["render_info"]
        if info is None:
            return None, None
        _, _, ox, oy, sx, sy = info
        img = state["orig_img"]
        ix = max(0, min(round((cx - ox) / sx), img.width  - 1))
        iy = max(0, min(round((cy - oy) / sy), img.height - 1))
        return ix, iy

    def _display_to_image_excl(
            cx: float, cy: float) -> tuple[int | None, int | None]:
        """Comme _display_to_image, mais borne haute EXCLUSIVE (jusqu'à
        img.width/img.height, pas -1) : pour le coin bas-droit d'une
        sélection rectangle, qui doit pouvoir atteindre le vrai bord de
        l'image (cf. usage en borne exclusive dans .crop()/sel[2]-sel[0])
        — sinon un glisser jusqu'au bord perd 1 px et le fondu de bord
        de la retouche IA croit encore avoir de la marge à droite/en bas
        (retour user : dégradé résiduel visible sur le bord bas)."""
        info = state["render_info"]
        if info is None:
            return None, None
        _, _, ox, oy, sx, sy = info
        img = state["orig_img"]
        ix = max(0, min(round((cx - ox) / sx), img.width))
        iy = max(0, min(round((cy - oy) / sy), img.height))
        return ix, iy

    def _image_to_display(ix: int, iy: int) -> tuple[float, float]:
        info = state["render_info"]
        if info is None:
            return 0.0, 0.0
        _, _, ox, oy, sx, sy = info
        return ix * sx + ox, iy * sy + oy

    def _dilated_mask(raw: Image.Image, ratio: float) -> Image.Image:
        """Dilate `raw` (masque "L") de `ratio` × le plus petit côté de
        l'OBJET détecté (son bbox à l'intérieur du crop, pas le crop
        lui-même, qui a déjà une marge) — même principe qu'AI_RETOUCH_
        FEATHER_RATIO, pour qu'un objet fin reçoive une dilatation
        proportionnellement significative plutôt qu'un plafond fixe en px
        (retour user : un objet étroit n'était presque pas couvert même
        au maximum de l'ancien curseur en pixels)."""
        bbox = raw.getbbox()
        if bbox is None or ratio <= 0:
            return raw
        obj_w, obj_h = bbox[2] - bbox[0], bbox[3] - bbox[1]
        dilate_px = int(min(obj_w, obj_h) * ratio)
        if dilate_px <= 0:
            return raw
        return raw.filter(ImageFilter.MaxFilter(dilate_px * 2 + 1))

    # Base d'aperçu réduite mise en cache par image de travail : l'ancien
    # _render_preview reconvertissait + réencodait la PLEINE résolution à
    # chaque appel (des centaines de ms, ressenti comme un blocage — cf.
    # commentaire du dilate_slider). On ne paie le resize LANCZOS qu'une
    # fois par work_img ; la teinte du masque et le fondu se composent sur
    # la base réduite. `src` garde une référence forte à l'image source :
    # comparaison par identité (is), pas par id() réutilisable.
    _PREVIEW_MAX_PX = 3000
    _preview_base_cache = {"src": None, "base": None, "scale": 1.0}
    _preview_b64_cache = {"src": None, "b64": None}

    def _flatten_reduced(img: Image.Image) -> tuple[Image.Image, float]:
        """RGB aplati (fond gris si RGBA) réduit à _PREVIEW_MAX_PX max."""
        if img.mode == "RGBA":
            flat = Image.new("RGB", img.size, (180, 180, 180))
            flat.paste(img.convert("RGB"), mask=img.split()[3])
        else:
            flat = img.convert("RGB")
        ow, oh = flat.size
        if max(ow, oh) > _PREVIEW_MAX_PX:
            scale = _PREVIEW_MAX_PX / max(ow, oh)
            flat = flat.resize((round(ow * scale), round(oh * scale)),
                               Image.Resampling.LANCZOS)
        else:
            scale = 1.0
        return flat, scale

    def _preview_base() -> tuple[Image.Image, float]:
        if (state["rembg_active"] and state.derived
                and state["rembg_rgba"] is not None):
            return _rembg_preview()
        img = state.peek("work_img") or state["orig_img"]
        if _preview_base_cache["src"] is not img:
            base, scale = _flatten_reduced(img)
            _preview_base_cache.update(src=img, base=base, scale=scale)
            _preview_b64_cache["src"] = None
        return _preview_base_cache["base"], _preview_base_cache["scale"]

    def _render_preview() -> None:
        img = state.peek("work_img") or state["orig_img"]
        if img is None:
            return
        # Onglet intégré : « Valider N » à jour sans changer d'onglet.
        _stage(final=False)
        _compute_render_info()
        info = state["render_info"]
        if info is None:
            return
        vw, vh = state["view_size"]

        base, scale = _preview_base()

        # Teinte du masque SAM2 en cours d'ajustement (dilate_slider) —
        # brûlée directement dans les MÊMES pixels que l'aperçu affiché
        # (à l'échelle de la base réduite) : élimine tout risque de
        # décalage entre le calque et l'image (retour user — un calque
        # séparé positionné par coordonnées d'affichage tombait à côté).
        raw_mask = state["selection_mask"]
        sel      = state["selection"]
        if raw_mask is not None and sel is not None:
            mask = raw_mask
            if scale != 1.0:
                # Réduit AVANT dilatation : MaxFilter à l'échelle preview,
                # jamais en pleine résolution (rayon proportionnel au
                # masque, donc mis à l'échelle automatiquement).
                mask = mask.resize(
                    (max(1, round(mask.width * scale)),
                     max(1, round(mask.height * scale))),
                    Image.Resampling.BILINEAR)
            mask = _dilated_mask(mask, dilate_slider.value)
            full_mask = Image.new("L", base.size, 0)
            full_mask.paste(mask, (round(sel[0] * scale),
                                   round(sel[1] * scale)))
            tint = Image.new("RGB", base.size, (30, 144, 255))
            img_for_preview = Image.composite(
                tint, base, full_mask.point(lambda v: v * 140 // 255))
            b64 = image_to_b64(
                image_ops.compensate_for_display(img_for_preview))
        else:
            # Sans teinte, l'encodage JPEG de la base est lui aussi mis en
            # cache : re-render (resize fenêtre, sélection annulée...)
            # sans réencoder 3000px à chaque fois.
            if _preview_b64_cache["src"] is not base:
                _preview_b64_cache.update(
                    src=base,
                    b64=image_to_b64(image_ops.compensate_for_display(base)))
            b64 = _preview_b64_cache["b64"]

        preview_img.src = f"data:image/jpeg;base64,{b64}"
        preview_img.width        = vw
        preview_img.height       = vh
        preview_img.visible      = True
        sel_canvas.width         = vw
        sel_canvas.height        = vh
        image_gesture.width      = vw
        image_gesture.height     = vh
        inner_container.width    = vw
        inner_container.height   = vh
        preview_placeholder.visible = False
        _update_sel_canvas()
        page.update()

    def _update_sel_canvas() -> None:
        """Redessine le rectangle de sélection sur le canvas overlay Flet."""
        info = state["render_info"]
        sel_canvas.shapes.clear()
        if info is None:
            sel_canvas.update()
            return
        vw, vh = state["view_size"]

        sel_display: tuple | None = None
        if state["drag_start"] is not None and state["drag_current"] is not None:
            x1 = min(state["drag_start"][0],  state["drag_current"][0])
            y1 = min(state["drag_start"][1],  state["drag_current"][1])
            x2 = max(state["drag_start"][0],  state["drag_current"][0])
            y2 = max(state["drag_start"][1],  state["drag_current"][1])
            sel_display = (x1, y1, x2, y2)
        elif state["selection"] is not None:
            dx1, dy1 = _image_to_display(state["selection"][0], state["selection"][1])
            dx2, dy2 = _image_to_display(state["selection"][2], state["selection"][3])
            sel_display = (dx1, dy1, dx2, dy2)

        if sel_display is not None:
            x1, y1, x2, y2 = sel_display
            # Bornes = tout le canvas (0..vw/vh), PAS le rectangle rendu
            # de l'image (ox..ox+tw) : un glisser dans la marge sombre
            # (lettrboxing d'une image qui ne remplit pas tout le canvas)
            # sélectionne bien le bord de l'image (cf. _display_to_image,
            # qui clampe indépendamment), mais l'ancien clamp ici gelait
            # le rectangle visuellement pile au bord de la photo — aucun
            # retour visuel en continuant à glisser, ce qui donnait
            # l'impression que le bord n'était pas atteignable (retour
            # user : "le rectangle s'arrête net avant le bord de la
            # photo"). Le clamp au canvas entier permet au rectangle de
            # continuer à grandir visiblement dans la marge.
            x1 = max(0, x1);  y1 = max(0, y1)
            x2 = min(vw, x2);  y2 = min(vh, y2)
            if x2 > x1 and y2 > y1:
                w, h = x2 - x1, y2 - y1
                sel_canvas.shapes.append(
                    cv.Rect(x=x1, y=y1, width=w, height=h,
                            paint=ft.Paint(
                                color=ft.Colors.with_opacity(0.18, ft.Colors.BLUE_400),
                                style=ft.PaintingStyle.FILL))
                )
                sel_canvas.shapes.append(
                    cv.Rect(x=x1, y=y1, width=w, height=h,
                            paint=ft.Paint(
                                color=ft.Colors.BLUE_400,
                                style=ft.PaintingStyle.STROKE,
                                stroke_width=2.0))
                )
        sel_canvas.update()

    # ── Chargement d'image ───────────────────────────────────────────────────

    def _decode_image(path: str) -> Image.Image:
        img = Image.open(path)
        icc_profile = img.info.get("icc_profile")
        img.load()
        # Photo verticale : couchée, l'IA ne reconnaissait pas la personne.
        img = ImageOps.exif_transpose(img)
        # Normalisation sRGB dès le chargement (Display P3 des iPhone,
        # Adobe RGB, JPEG CMJN d'imprimerie...) : sans elle, l'aperçu, les
        # crops envoyés à Gemini ET le fichier enregistré gardaient les
        # valeurs de l'espace source — couleurs fausses par rapport à
        # Aperçu/Photos (retour user).
        was_cmyk = img.mode == "CMYK"
        if icc_profile or was_cmyk:
            img = image_ops.convert_to_srgb(img, icc_profile)
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGB")
        # Rangé dans .info (pas de changement de signature) : l'enregistrement
        # se fait toujours en RVB sRGB (_save_to/image_ops), donc une source
        # CMJN (ex. FOGRA29, usage B2B) perd son profil colorimétrique —
        # à signaler avant que ça surprenne côté client (retour user).
        if was_cmyk:
            img.info["_was_cmyk"] = True
        return img

    async def _load_image_path(path: str, pre_decoded=None) -> None:
        async with ui_helpers.slow_veil(page, load_veil):
            await _load_image_path_inner(path, pre_decoded)

    def _stage(final: bool = True) -> None:
        """Onglet intégré : la retouche part dans la réserve de l'hôte,
        écrite sur disque seulement à « Valider ». `final=False`
        (aperçu) : attend la fin du calcul pleine résolution en cours
        plutôt que de le faire ici (cf. `_bake_later`)."""
        if not final and state.bake is not None:
            return
        if (embedded and state["modified"]
                and state.peek("work_img") is not None):
            page.on_staged(os.path.basename(state["source_path"]),
                           state["work_img"].copy())
            state["modified"] = False

    if embedded:
        page.stage_current = _stage

    async def _load_image_path_inner(path, pre_decoded) -> None:
        try:
            _stage()
            staged = (page.staged.get(os.path.basename(path))
                      if embedded else None)
            img = (staged.copy() if staged is not None
                   else pre_decoded if pre_decoded is not None
                   else await asyncio.to_thread(_decode_image, path))
            state["source_path"]     = path
            state["orig_img"]        = img.copy()
            state["work_img"]        = img.copy()
            state["undo_img"]        = None
            state["modified"]        = False
            state["selection"]       = None
            state["drag_start"]      = None
            state["drag_current"]    = None
            state["zoom"]            = 1.0
            state["pan_offset"]      = (0.0, 0.0)
            state["pan_drag_origin"] = None

            image_label.value  = os.path.basename(path)
            status_text.value  = f"{img.width} × {img.height} px"
            if img.info.get("_was_cmyk"):
                status_text.value += (
                    "  |  ⚠ source CMJN, sera enregistrée en RVB sRGB")
            sel_info.value     = "Aucune sélection — clic pour un objet, glisser pour une zone"
            send_btn.disabled  = True
            undo_btn.disabled  = True
            save_btn.disabled   = True
            inpaint_btn.disabled = False
            expand_btn.disabled  = False
            rembg_apply_btn.disabled = not (REMBG_AVAILABLE or _rembg_mode[0] == 2)
            state["rembg_active"] = False
            state["rembg_rgba"]   = None
            state["rembg_before"] = None
            _mask_reset()
            _bg_pick_cancel()
            _pipette.reset()
            _sync_pipette_sign_btn()
            rembg_apply_btn.content    = "Supprimer le fond"
            rembg_apply_btn.bgcolor = GREY if REMBG_AVAILABLE else GREY
            rembg_status.value = ""
            _render_preview()
            if SAM2_AVAILABLE:
                # Préchauffage SAM2 hors thread UI : premier clic objet
                # quasi instantané (cf. _sam2_prewarm).
                threading.Thread(
                    target=_sam2_prewarm,
                    args=(state["work_img"] or state["orig_img"],),
                    daemon=True).start()
        except Exception as ex:
            status_text.value = f"[ERREUR] {ex}"
            page.update()

    async def _load_image(index: int, pre_decoded=None) -> None:
        if not all_images or not (0 <= index < len(all_images)):
            return
        state["index"] = index
        counter_text.value  = f"{index + 1} / {len(all_images)}"
        prev_btn.disabled   = (index == 0)
        next_btn.disabled   = (index >= len(all_images) - 1)
        await _load_image_path(all_images[index], pre_decoded=pre_decoded)
        # Onglet intégré : l'hôte suit la photo courante (miniatures).
        on_shown = getattr(page, "on_file_shown", None)
        if on_shown:
            on_shown(os.path.basename(all_images[index]))

    # ── Rubber band ──────────────────────────────────────────────────────────

    # ── Rubber band (mode sélection uniquement) ──────────────────────────────

    def _on_pan_down(e) -> None:
        """Contact initial du clic pipette (mode Instantané, Fond IA) —
        `on_pan_down` se déclenche instantanément, contrairement à
        `on_pan_start` qui n'est reconnu par Flutter qu'après un léger
        mouvement (retour user sur Recadrage manuel.pyw : la sélection
        tombait à côté du point cliqué). N'agit que si la pipette est
        armée, sinon ne fait rien (le rubber band démarre via
        `_on_pan_start`, geste distinct)."""
        if _mask["tool"]:
            _stroke_begin(float(e.local_position.x),
                          float(e.local_position.y))
            return
        if not state["bg_pick_active"]:
            return
        cx, cy = float(e.local_position.x), float(e.local_position.y)
        _pipette_start[0] = (cx, cy)
        _pipette.start_drag()
        # Aperçu dès l'appui, à la tolérance courante : sans ça, rien ne
        # s'affichait avant le premier mouvement (retour user).
        _pipette_drag_tick(_pipette.live_tolerance())

    def _pipette_drag_tick(tol: int) -> None:
        """Tolérance affichée + aperçu throttlé (cf.
        `_pipette_live_preview`)."""
        _pipette_tolerance_label.value = f"Tol. {tol}"
        with contextlib.suppress(RuntimeError):  # retiré de la page
            _pipette_tolerance_label.update()
        if _pipette.try_start_live():
            cx, cy = _pipette_start[0]
            ix, iy = _display_to_image(cx, cy)
            if ix is not None and iy is not None:
                page.run_task(_pipette_live_preview, ix, iy, tol)
            else:
                _pipette.live_busy = False  # clic hors image

    def _on_pan_start(e) -> None:
        if not state["sel_mode"] or state["orig_img"] is None or state["working"]:
            return
        cx, cy = float(e.local_position.x), float(e.local_position.y)
        state["drag_start"]   = (cx, cy)
        state["drag_current"] = (cx, cy)

    def _on_pan_update(e) -> None:
        if _mask["tool"]:
            _stroke_move(float(e.local_position.x),
                         float(e.local_position.y))
            return
        if state["bg_pick_active"]:
            if _pipette_start[0] is not None:
                _pipette_drag_tick(_pipette.drag(e.local_delta.x))
            return
        if not state["sel_mode"] or state["drag_start"] is None or state["working"]:
            return
        # local_position = position courante en espace content (pré-transform IV)
        state["drag_current"] = (float(e.local_position.x), float(e.local_position.y))
        _update_sel_canvas()

    def _cancel_selection_ui(message: str) -> None:
        """Aucune sélection exploitable (rectangle trop petit, clic hors
        image, SAM2 n'a rien trouvé) : reste en mode sélection, juste un
        message et un statut vidé, contrairement à _open_inpaint_dialog_
        for_selection qui valide une sélection et ouvre le dialogue."""
        state["selection"]      = None
        state["selection_mask"] = None
        sel_info.value    = message
        send_btn.disabled = True
        sel_info.update()
        _render_preview()

    def _open_inpaint_dialog_for_selection(w_sel: int, h_sel: int) -> None:
        has_prompt = bool(prompt_field.value and prompt_field.value.strip())
        send_btn.disabled = not has_prompt
        state["sel_mode"]          = False
        inpaint_btn.content           = "Retouche IA"
        inpaint_btn.icon           = ft.Icons.AUTO_FIX_HIGH
        inpaint_btn.bgcolor        = VIOLET
        image_gesture.visible      = False
        preview_viewer.pan_enabled = True
        has_mask = state["selection_mask"] is not None
        dilate_row.visible = has_mask
        if has_mask:
            dilate_slider.value = CONSTANTS.SAM2_MASK_DILATE_RATIO
        _refresh_prompt_aids()   # reflète une édition manuelle du JSON
        inpaint_dialog.open        = True
        sel_info.update()
        _render_preview()

    async def _select_object_at(cx: float, cy: float) -> None:
        """Clic (sans glisser) en mode sélection : segmente l'objet sous le
        curseur avec SAM2 plutôt que de tracer un rectangle."""
        if not SAM2_AVAILABLE:
            _cancel_selection_ui(_sam2_unavailable_reason())
            return
        ix, iy = _display_to_image(cx, cy)
        img = state["work_img"] or state["orig_img"]
        if ix is None or iy is None or img is None:
            _cancel_selection_ui("Clic hors image — recommencez")
            return
        sel_info.value = "Segmentation de l'objet (SAM2)…"
        sel_info.update()
        busy_ring_wrap.left    = cx - busy_ring.width / 2
        busy_ring_wrap.top     = cy - busy_ring.height / 2
        busy_ring_wrap.visible = True
        busy_ring_wrap.update()
        try:
            mask = await asyncio.to_thread(_sam2_segment_point, img, ix, iy)
        except Exception as exc:
            mask = None
            status_text.value = f"[ERREUR] SAM2 : {exc}"
        finally:
            busy_ring_wrap.visible = False
            busy_ring_wrap.update()
        if mask is None or not mask.getbbox():
            _cancel_selection_ui("Aucun objet détecté sous le clic — recommencez")
            return

        bx1, by1, bx2, by2 = mask.getbbox()
        # Marge = la dilatation MAX possible via le curseur "Taille du
        # masque" (proportionnelle au plus petit côté de l'OBJET, pas la
        # valeur par défaut) : sinon un masque dilaté en butée du curseur
        # serait tronqué au bord de ce crop.
        obj_w, obj_h = bx2 - bx1, by2 - by1
        pad = int(min(obj_w, obj_h) * CONSTANTS.SAM2_MASK_DILATE_RATIO_MAX)
        bx1 = max(0, bx1 - pad)
        by1 = max(0, by1 - pad)
        bx2 = min(img.width,  bx2 + pad)
        by2 = min(img.height, by2 + pad)

        # Masque brut (non dilaté) stocké tel quel — la dilatation est
        # appliquée à chaque aperçu/recollage (_dilated_mask), pilotée par
        # dilate_slider, pas figée ici (retour user : curseur réglable).
        state["selection"]      = (bx1, by1, bx2, by2)
        state["selection_mask"] = mask.crop((bx1, by1, bx2, by2))
        w_sel, h_sel = bx2 - bx1, by2 - by1
        sel_info.value = f"Objet sélectionné (SAM2) — {w_sel} × {h_sel} px"
        _open_inpaint_dialog_for_selection(w_sel, h_sel)

    def _on_pan_end(e) -> None:
        if _mask["tool"]:
            _stroke_end()
            return
        if state["bg_pick_active"]:
            if _pipette_start[0] is None:
                return
            cx, cy = _pipette_start[0]
            _pipette_start[0] = None
            ix, iy = _display_to_image(cx, cy)
            tol = _pipette.end_drag()
            if ix is not None and iy is not None:
                page.run_task(_apply_pipette_pick, ix, iy, tol)
            return
        # Un clic quasi immobile ne termine pas toujours un geste "pan" côté
        # Flutter (le glisser exige un minimum de mouvement pour être
        # reconnu comme tel) — c'est `on_tap_up`/_on_tap_click, un geste
        # dédié, qui gère le clic -> SAM2, pas une détection de mouvement
        # ici (retour user : la segmentation ne se déclenchait pas, ou très
        # rarement, avec l'ancienne détection par seuil).
        if not state["sel_mode"] or state["drag_start"] is None:
            return
        x1d, y1d = state["drag_start"]
        x2d, y2d = state["drag_current"] or state["drag_start"]
        state["drag_start"]   = None
        state["drag_current"] = None

        state["selection_mask"] = None
        ix1, iy1 = _display_to_image(min(x1d, x2d), min(y1d, y2d))
        ix2, iy2 = _display_to_image_excl(max(x1d, x2d), max(y1d, y2d))

        if (ix1 is not None and ix2 is not None and
                iy1 is not None and iy2 is not None and
                (ix2 - ix1) > 8 and (iy2 - iy1) > 8):
            state["selection"] = (ix1, iy1, ix2, iy2)
            w_sel = ix2 - ix1
            h_sel = iy2 - iy1
            sel_info.value = (
                f"Sélection : ({ix1}, {iy1}) → ({ix2}, {iy2})  —  "
                f"{w_sel} × {h_sel} px"
            )
            _open_inpaint_dialog_for_selection(w_sel, h_sel)
        else:
            _cancel_selection_ui("Sélection trop petite — recommencez")

    def _on_pan_cancel(e) -> None:
        # Clic sans mouvement : pan_down puis pan_cancel (pas pan_end) —
        # un trait d'un point, ou un pick pipette à la tolérance
        # courante, à valider aussi (la pipette ignorait ce cas : il
        # fallait bouger la souris pour voir le résultat, retour user).
        if _mask["tool"]:
            _stroke_end()
            return
        if state["bg_pick_active"] and _pipette_start[0] is not None:
            _on_pan_end(e)
            return
        _pipette_start[0]      = None
        state["drag_start"]   = None
        state["drag_current"] = None
        _update_sel_canvas()

    def _on_tap_click(e) -> None:
        """Clic (tap, pas glisser) en mode sélection -> objet SAM2. Geste
        séparé du pan (cf. _on_pan_end) : un clic immobile ne remonte pas
        forcément par onPanStart/End côté Flutter, alors qu'un tap le fait
        toujours, mouvement ou non."""
        if not state["sel_mode"] or state["orig_img"] is None or state["working"]:
            return
        page.run_task(
            _select_object_at, float(e.local_position.x), float(e.local_position.y))

    # ── Envoi à Gemini ───────────────────────────────────────────────────────

    def _rect_feather_mask(w, h, feather, sel, img_w, img_h):
        """Masque rectangulaire dégradé, sans fondu sur les bords de
        `sel` qui coïncident avec le bord réel de l'image (sel[0]==0,
        sel[1]==0, sel[2]==img_w, sel[3]==img_h) : là, il n'y a pas de
        contenu original à faire réapparaître en dégradé, donc la
        retouche doit rester à pleine opacité jusqu'au bord (retour
        user — dégradé visible/original qui persiste sur bord gauche
        et bas d'une sélection collée au bord de la photo).
        """
        left   = 0 if sel[0] <= 0 else feather
        top    = 0 if sel[1] <= 0 else feather
        right  = 0 if sel[2] >= img_w else feather
        bottom = 0 if sel[3] >= img_h else feather
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).rectangle(
            (left, top, w - right, h - bottom), fill=255,
        )
        return mask.filter(ImageFilter.GaussianBlur(feather))

    def _composite_retouch(ratio: float) -> None:
        """Recolle la retouche Gemini cachée avec un fondu de bords `ratio`.

        Opération légère (paste + flou gaussien) : aucun appel réseau.
        Utilisé au premier collage puis à chaque mouvement du slider de
        fondu. La dilatation du masque (dilate_slider), elle, est déjà
        décidée et appliquée AVANT l'envoi à Gemini (cf. _render_mask_
        overlay / on_send_gemini) — retouch_mask est donc déjà à sa
        taille finale ici, seul le flou reste ajustable après coup.
        """
        fit  = state["retouch_fit"]
        base = state["retouch_base"]
        sel  = state["retouch_sel"]
        if fit is None or base is None or sel is None:
            return
        w, h = fit.size
        feather = max(
            CONSTANTS.AI_RETOUCH_FEATHER_MIN,
            int(min(w, h) * ratio),
        )
        feather = min(feather, min(w, h) // 2)   # jamais au-delà du centre
        obj_mask = state["retouch_mask"]
        if obj_mask is not None:
            # Silhouette précise (SAM2) : bords déjà nets, un fondu bien
            # plus fin qu'un rectangle suffit (retour user — éviter de
            # "manger" l'objet avec un flou trop large).
            mask_feather = max(1, feather // CONSTANTS.SAM2_MASK_FEATHER_DIVISOR)
            mask = obj_mask.filter(ImageFilter.GaussianBlur(mask_feather))
        else:
            mask = _rect_feather_mask(w, h, feather, sel, base.width,
                                      base.height)
        new_work = base.copy()
        new_work.paste(fit, (sel[0], sel[1]), mask)
        state["work_img"] = new_work
        state["modified"] = True

    # Aperçu live du fondu : composé sur la base réduite (cf.
    # _flatten_reduced), sans jamais toucher la pleine résolution pendant
    # le glissement — l'ancien on_change faisait un base.copy() + paste
    # pleine résolution + réencodage complet à CHAQUE tick du slider.
    _retouch_prev = {"src": None, "base": None, "fit": None, "mask": None,
                     "pos": (0, 0), "sel": None, "img_size": (0, 0),
                     "scale": 1.0}

    def _prepare_retouch_preview() -> None:
        base_img = state["retouch_base"]
        fit = state["retouch_fit"]
        sel = state["retouch_sel"]
        if base_img is None or fit is None or sel is None:
            _retouch_prev["src"] = None
            return
        base, scale = _flatten_reduced(base_img)
        sx1, sy1 = round(sel[0] * scale), round(sel[1] * scale)
        w = max(1, round(sel[2] * scale) - sx1)
        h = max(1, round(sel[3] * scale) - sy1)
        fit_prev = fit.resize((w, h), Image.Resampling.BILINEAR)
        mask = state["retouch_mask"]
        mask_prev = (mask.resize((w, h), Image.Resampling.BILINEAR)
                     if mask is not None else None)
        _retouch_prev.update(src=base_img, base=base, fit=fit_prev,
                             mask=mask_prev, pos=(sx1, sy1), sel=sel,
                             img_size=(base_img.width, base_img.height),
                             scale=scale)

    def _composite_retouch_preview(ratio: float) -> None:
        if _retouch_prev["src"] is not state["retouch_base"]:
            _prepare_retouch_preview()
        base = _retouch_prev["base"]
        fit = _retouch_prev["fit"]
        if base is None or fit is None:
            return
        w, h = fit.size
        # Même plancher qu'en pleine résolution (_composite_retouch),
        # mis à l'échelle de l'aperçu réduit : sans ça, au minimum du
        # curseur, l'aperçu live paraissait net (aucun plancher) alors
        # que le recollage final gardait encore AI_RETOUCH_FEATHER_MIN
        # px de flou — retour user, le bord semblait net pendant le
        # glissement du curseur puis se re-floutait au relâchement.
        floor = max(1, round(
            CONSTANTS.AI_RETOUCH_FEATHER_MIN * _retouch_prev["scale"]))
        feather = max(floor, int(min(w, h) * ratio))
        feather = min(feather, max(1, min(w, h) // 2))
        obj_mask = _retouch_prev["mask"]
        if obj_mask is not None:
            mask_feather = max(
                1, feather // CONSTANTS.SAM2_MASK_FEATHER_DIVISOR)
            mask = obj_mask.filter(ImageFilter.GaussianBlur(mask_feather))
        else:
            img_w, img_h = _retouch_prev["img_size"]
            mask = _rect_feather_mask(
                w, h, feather, _retouch_prev["sel"], img_w, img_h)
        shown = base.copy()
        shown.paste(fit, _retouch_prev["pos"], mask)
        shown = image_ops.compensate_for_display(shown)
        preview_img.src = f"data:image/jpeg;base64,{image_to_b64(shown)}"
        preview_img.update()

    def on_feather_change(e) -> None:
        _composite_retouch_preview(feather_slider.value)

    def on_feather_change_end(e) -> None:
        # Recollage réel (pleine résolution) une seule fois, au relâchement.
        _composite_retouch(feather_slider.value)
        _render_preview()

    def on_dilate_change_end(e) -> None:
        # Barre indéterminée pendant le recalcul (retour user : aucun signe
        # que ça travaille sinon) — affichée AVANT l'appel bloquant, pour
        # qu'elle soit bien à l'écran pendant que _render_preview() tourne.
        progress_bar.value   = None
        progress_bar.visible = True
        page.update()
        try:
            _render_preview()
        finally:
            progress_bar.visible = False
            page.update()

    feather_slider.on_change     = on_feather_change
    feather_slider.on_change_end = on_feather_change_end
    # Le tick de drag passe par _composite_retouch_preview (base réduite,
    # léger) ; le recollage pleine résolution n'a lieu qu'au relâchement.
    # Pour le masque SAM2, _render_preview travaille désormais lui aussi
    # sur la base réduite : un seul recalcul au relâchement reste le bon
    # compromis (MaxFilter peut rester sensible sur un gros masque).
    dilate_slider.on_change_end  = on_dilate_change_end

    def _gemini_wait(coro, timeout):
        """Attend un appel Gemini en laissant la main pour l'abandonner.

        La tâche est mémorisée dans state["gemini_task"] pour que
        `on_cancel_gemini` puisse l'annuler ; le bouton d'abandon apparaît
        dans le panneau latéral, sous le compteur de secondes (le dialogue
        d'envoi, lui, s'est déjà refermé).

        ponytail: annuler la tâche rend la main à l'interface mais ne tue
        pas le thread — asyncio.to_thread n'est pas interruptible, la
        requête HTTP se termine dans son coin et son résultat est jeté.
        C'est sans conséquence ici (aucun fichier n'est écrit avant le
        retour) ; il faudrait un client HTTP annulable pour aller plus loin.
        """
        task = asyncio.ensure_future(asyncio.wait_for(coro, timeout=timeout))
        state["gemini_task"] = task
        cancel_gemini_btn.visible = True
        cancel_gemini_btn.disabled = False
        page.update()
        return task

    def _gemini_wait_done():
        state["gemini_task"] = None
        cancel_gemini_btn.visible = False

    def on_cancel_gemini(e) -> None:
        task = state.get("gemini_task")
        if task is not None and not task.done():
            task.cancel()
            cancel_gemini_btn.disabled = True
            status_text.value = "Abandon…"
            page.update()

    cancel_gemini_btn.on_click = on_cancel_gemini

    async def on_send_gemini(e) -> None:
        if state["orig_img"] is None or state["selection"] is None or state["working"]:
            return
        prompt_text = (prompt_field.value or "").strip()
        if not prompt_text:
            status_text.value = "Saisissez une description de la retouche souhaitée"
            page.update()
            return

        state["working"]     = True
        send_btn.disabled    = True
        undo_btn.disabled    = True
        save_btn.disabled    = True
        progress_bar.value   = None
        progress_bar.visible = True
        status_text.value    = "Envoi à l'IA… (0s)"

        sel = state["selection"]
        sel_w = sel[2] - sel[0]
        sel_h = sel[3] - sel[1]
        sel_mask = state["selection_mask"]   # capturé avant reset ci-dessous
        if sel_mask is not None:
            # Dilatation déjà choisie/aperçue via dilate_slider avant
            # l'envoi (cf. _dilated_mask) — appliquée ici une fois pour
            # toutes, _composite_retouch ne s'occupe plus que du flou.
            sel_mask = _dilated_mask(sel_mask, dilate_slider.value)

        # Effacer la sélection et repasser en mode navigation immédiatement
        inpaint_dialog.open        = False
        state["selection"]         = None
        state["selection_mask"]    = None
        state["drag_start"]        = None
        state["drag_current"]      = None
        state["sel_mode"]          = False
        inpaint_btn.content           = "Retouche IA"
        inpaint_btn.icon           = ft.Icons.AUTO_FIX_HIGH
        inpaint_btn.bgcolor        = VIOLET
        image_gesture.visible      = False
        preview_viewer.pan_enabled = True
        _update_sel_canvas()

        page.update()

        # Recadrage de la zone sélectionnée avec une marge de contexte
        # (~18 % de chaque côté, bornée à l'image) : Gemini voit
        # l'environnement immédiat (lumière, textures, perspective) et
        # raccorde bien mieux — seule la zone centrale est recollée, la
        # marge est jetée au retour. Surcoût de tokens image modeste.
        work_rgb = (state["work_img"] or state["orig_img"]).convert("RGB")
        pad_x = round(sel_w * 0.18)
        pad_y = round(sel_h * 0.18)
        ctx = (max(0, sel[0] - pad_x), max(0, sel[1] - pad_y),
               min(work_rgb.width, sel[2] + pad_x),
               min(work_rgb.height, sel[3] + pad_y))
        crop = work_rgb.crop(ctx)

        full_prompt = (
            CONSTANTS.AI_RETOUCH_SYSTEM_PROMPT + prompt_text
            + "\n\nL'image fournie inclut une marge de contexte autour de "
              "la zone à retoucher : applique la retouche demandée en "
              "restant parfaitement cohérent avec les bords de l'image."
        )
        _prompt_history_add(prompt_text)

        quality = _seg_value(retouch_quality_dropdown)
        gemini_model = (_seg_value(retouch_model_dropdown)
                        or "gemini-nano-banana-3")

        def _do_gemini():
            buf = io.BytesIO()
            crop.save(buf, format="JPEG", quality=95)
            if gemini_model.startswith("muse"):
                # Muse (~1K max) : taille choisie selon l'orientation de
                # la zone, résultat redimensionné ensuite comme pour NB2.
                return meta_ai.generate_image(
                    full_prompt, input_image_bytes=buf.getvalue(),
                    aspect_ratio=f"{crop.width}:{crop.height}")
            return _gemini_generate_image(
                full_prompt, input_image_bytes=buf.getvalue(),
                resolution=quality, model=gemini_model)

        _elapsed = {"s": 0}

        async def _tick():
            while state["working"]:
                await asyncio.sleep(1)
                _elapsed["s"] += 1
                if state["working"]:
                    status_text.value = f"Envoi à l'IA… ({_elapsed['s']}s)"
                    page.update()

        _timer_task = asyncio.create_task(_tick())

        try:
            async with _veiled("Retouche IA en cours…"):
                text_resp, image_bytes = await _gemini_wait(
                    asyncio.to_thread(_do_gemini),
                    CONSTANTS.AI_GEMINI_IMAGE_TIMEOUT)

            if image_bytes is None:
                status_text.value = f"[Gemini] {text_resp or 'Aucune image reçue.'}"
                page.update()
                return

            # Charge le résultat Gemini, le remet aux dimensions du crop
            # avec contexte, puis extrait la zone de sélection exacte (la
            # marge de contexte est jetée ici).
            gemini_img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
            ctx_w, ctx_h = ctx[2] - ctx[0], ctx[3] - ctx[1]
            gemini_ctx = gemini_img.resize((ctx_w, ctx_h),
                                            Image.Resampling.LANCZOS)
            gemini_fit = gemini_ctx.crop(
                (sel[0] - ctx[0], sel[1] - ctx[1],
                 sel[0] - ctx[0] + sel_w, sel[1] - ctx[1] + sel_h))

            # Sauvegarde de l'état pour annulation
            base = (state["work_img"] or state["orig_img"]).copy()
            state["undo_img"] = base.copy()

            # Cache pour réajuster le fondu à la volée via le slider (sans
            # rappeler Gemini), puis premier collage au fondu par défaut.
            state["retouch_fit"]  = gemini_fit
            state["retouch_base"] = base
            state["retouch_sel"]  = sel
            state["retouch_mask"] = sel_mask   # déjà dilaté ci-dessus si objet SAM2
            feather_slider.value  = CONSTANTS.AI_RETOUCH_FEATHER_RATIO
            feather_row.visible   = True
            _composite_retouch(CONSTANTS.AI_RETOUCH_FEATHER_RATIO)

            undo_btn.disabled   = False
            save_btn.disabled   = False

            gemini_dims = f"{gemini_img.width}×{gemini_img.height}"
            status_text.value = (
                f"[OK] Retouche appliquée  —  Gemini : {gemini_dims} px  →  "
                f"replacé à {sel_w}×{sel_h} px"
            )
            if text_resp:
                status_text.value += f"  |  « {text_resp[:80]} »"

        except asyncio.CancelledError:
            status_text.value = "Envoi annulé — la sélection et le prompt sont conservés"
        except asyncio.TimeoutError:
            status_text.value = "[ERREUR] Gemini n'a pas répondu en 2 minutes. Vérifiez votre connexion ou réessayez."
        except Exception as ex:
            status_text.value = f"[ERREUR] {ex}"
        finally:
            _timer_task.cancel()
            _gemini_wait_done()
            state["working"]     = False
            progress_bar.visible = False
            has_sel    = state["selection"] is not None
            has_prompt = bool(prompt_field.value and prompt_field.value.strip())
            send_btn.disabled = not (has_sel and has_prompt)
            _render_preview()

    # ── Prompt global : toute l'image (remplace Topaz dans l'onglet) ────────
    global_prompt_field = ft.TextField(
        hint_text="Demande pour toute l'image", multiline=True,
        min_lines=1, max_lines=4, dense=True,
        on_change=lambda e: _global_sync())
    global_btn = ft.Button("Appliquer à l'image", icon=ft.Icons.AUTO_AWESOME,
                           bgcolor=YELLOW, color=DARK, disabled=True)

    def _global_sync():
        global_btn.disabled = state["working"] or not (
            global_prompt_field.value or "").strip()
        global_btn.update()

    async def on_global_prompt(e) -> None:
        text = (global_prompt_field.value or "").strip()
        src = state["work_img"] or state["orig_img"]
        if not text or src is None or state["working"]:
            return
        state["working"] = True
        global_btn.disabled = True
        page.update()
        rgb = src.convert("RGB")
        gemini_model = (_seg_value(retouch_model_dropdown)
                        or "gemini-nano-banana-3")
        quality = _seg_value(retouch_quality_dropdown)
        _prompt_history_add(text)

        def _do():
            buf = io.BytesIO()
            rgb.save(buf, format="JPEG", quality=95)
            ar = f"{rgb.width}:{rgb.height}"
            if gemini_model.startswith("muse"):
                return meta_ai.generate_image(
                    text, input_image_bytes=buf.getvalue(), aspect_ratio=ar)
            return _gemini_generate_image(
                text, input_image_bytes=buf.getvalue(), aspect_ratio=ar,
                resolution=quality, model=gemini_model)
        try:
            async with _veiled("Retouche IA en cours…"):
                text_resp, image_bytes = await _gemini_wait(
                    asyncio.to_thread(_do), CONSTANTS.AI_GEMINI_IMAGE_TIMEOUT)
            if image_bytes is None:
                status_text.value = f"[IA] {text_resp or 'Aucune image.'}"
            else:
                out = Image.open(io.BytesIO(image_bytes)).convert("RGB")
                state["undo_img"] = src.copy()
                state["work_img"] = out.resize(rgb.size,
                                               Image.Resampling.LANCZOS)
                state["modified"] = True
                undo_btn.disabled = save_btn.disabled = False
                status_text.value = "[OK] Image retouchée"
        except asyncio.CancelledError:
            status_text.value = "Envoi annulé"
        except Exception as ex:
            status_text.value = f"[ERREUR] {ex}"
        finally:
            _gemini_wait_done()
            state["working"] = False
            _global_sync()
            _render_preview()

    global_btn.on_click = on_global_prompt

    # ── Annulation ───────────────────────────────────────────────────────────

    def on_undo(e) -> None:
        if state["undo_img"] is None:
            return
        state["work_img"] = state["undo_img"]
        state["undo_img"] = None
        state["modified"] = True
        state["retouch_fit"]  = None   # cache obsolète après annulation
        state["retouch_mask"] = None
        state["expand_gemini_canvas"] = None   # idem pour l'extension
        state["expand_orig_rgb"]      = None
        state["expand_margins"]       = None
        feather_row.visible        = False
        expand_feather_row.visible = False
        undo_btn.disabled = True
        status_text.value = "Retouche annulée"
        _render_preview()

    # ── Enregistrement ───────────────────────────────────────────────────────

    async def _save_to(path: str) -> bool:
        img = state["work_img"]
        if img is None:
            return False
        try:
            ext = os.path.splitext(path)[1].lower()
            rgb = img.convert("RGB")
            # Profil sRGB embarqué : l'image de travail est normalisée en
            # sRGB au chargement (_decode_image) — sans le profil dans le
            # fichier, les visionneuses gérées l'interpréteraient par
            # convention seulement.
            srgb_icc = image_ops._SRGB_ICC
            if ext in (".jpg", ".jpeg"):
                await asyncio.to_thread(
                    rgb.save, path,
                    format="JPEG", dpi=(DPI, DPI),
                    quality=100, subsampling=0, icc_profile=srgb_icc,
                )
            elif ext == ".png":
                await asyncio.to_thread(
                    img.save, path,
                    format="PNG", dpi=(DPI, DPI), icc_profile=srgb_icc,
                )
            elif ext in (".tif", ".tiff"):
                await asyncio.to_thread(
                    rgb.save, path,
                    format="TIFF", dpi=(DPI, DPI), icc_profile=srgb_icc,
                )
            else:
                path += ".jpg"
                await asyncio.to_thread(
                    rgb.save, path,
                    format="JPEG", dpi=(DPI, DPI),
                    quality=100, subsampling=0, icc_profile=srgb_icc,
                )
            state["source_path"] = path
            state["modified"]    = False
            status_text.value = f"[OK] Enregistré : {os.path.basename(path)}"
            page.update()
            return True
        except Exception as ex:
            status_text.value = f"[ERREUR] Enregistrement : {ex}"
            page.update()
            return False

    async def _advance_after_save() -> None:
        next_index = state["index"] + 1
        if next_index < len(all_images):
            await _load_image(next_index)
        else:
            await page.window.close()  # type: ignore[misc]

    def _save_path() -> str | None:
        # Enregistre dans le dossier courant, à côté de l'original — plus
        # de sous-dossier Retouche/ qui finissait par s'imbriquer au fil
        # des retouches successives (retour user).
        src = state["source_path"]
        if not src:
            return None
        basename = os.path.basename(src)
        if state["rembg_active"] and _seg_value(rembg_dropdown) == "Transparent":
            basename = os.path.splitext(basename)[0] + ".png"
        return os.path.join(os.path.dirname(src), basename)

    def _backup_original(src: str) -> None:
        # Copie l'original dans ORIGINAUX/ avant la première retouche —
        # une seule fois : les retouches suivantes du même fichier
        # n'écrasent jamais cette sauvegarde initiale (retour user).
        originaux_dir = os.path.join(os.path.dirname(src), "ORIGINAUX")
        dest = os.path.join(originaux_dir, os.path.basename(src))
        if os.path.exists(dest):
            return
        os.makedirs(originaux_dir, exist_ok=True)
        shutil.copy2(src, dest)

    async def _save_current() -> bool:
        if state.peek("work_img") is None:
            return False
        await _bake_pending()
        src  = state["source_path"]
        path = _save_path()
        if not path:
            return False
        if src:
            _backup_original(src)
            # Le nom change (ex. export PNG transparent) : l'ancien
            # fichier reste sinon en double dans le dossier courant,
            # alors qu'il est déjà préservé dans ORIGINAUX/.
            if src != path and os.path.exists(src):
                try:
                    os.remove(src)
                except OSError:
                    pass
        return await _save_to(path)

    async def on_save(e) -> None:
        if await _save_current():
            await _advance_after_save()

    # ── Ouverture manuelle ───────────────────────────────────────────────────

    async def on_open(e) -> None:
        files = await ft.FilePicker().pick_files(
            dialog_title="Ouvrir une image",
            allowed_extensions=["jpg", "jpeg", "png", "bmp",
                                 "tiff", "tif", "webp"],
            allow_multiple=False,
        )
        if files and files[0].path:
            await _load_image_path(files[0].path)

    # ── Effacement de la sélection ───────────────────────────────────────────

    def on_clear_selection(e) -> None:
        state["selection"]      = None
        state["selection_mask"] = None
        state["drag_start"]     = None
        state["drag_current"]   = None
        sel_info.value    = "Sélection effacée — clic pour un objet, glisser pour une zone"
        send_btn.disabled = True
        _render_preview()

    # ── Prompt ───────────────────────────────────────────────────────────────

    def on_prompt_change(e) -> None:
        has_prompt = bool(prompt_field.value and prompt_field.value.strip())
        send_btn.disabled = not (has_prompt and state["selection"] is not None)
        send_btn.update()

    # ── Navigation ───────────────────────────────────────────────────────────

    async def on_prev(e) -> None:
        await _load_image(state["index"] - 1)

    async def on_next(e) -> None:
        await _load_image(state["index"] + 1)

    # ── Éléments UI — modèles locaux ────────────────────────────────────────

    def _build_model_options() -> list[ft.dropdown.Option]:
        names = _list_pth_models()
        if not names:
            return [ft.dropdown.Option(key="", text="Aucun modèle (.pth / .safetensors) dans models/")]
        return [ft.dropdown.Option(key=n, text=n) for n in names]

    model_dropdown = ft.Dropdown(
        options=_build_model_options(),
        value=(_list_pth_models() or [""])[0],
        bgcolor=GREY,
        color=WHITE,
        border=input_border(LIGHT_GREY),
        text_size=11,
        dense=True,
        expand=True,
        disabled=not ESRGAN_AVAILABLE,
    )
    # Un seul modèle local utilisé : bouton direct plutôt que liste
    # (model_dropdown reste hors écran, il porte le nom du fichier).
    run_model_btn = ft.FilledButton(
        "DeJPG",
        icon=ft.Icons.AUTO_FIX_NORMAL,
        bgcolor=BLUE if ESRGAN_AVAILABLE else GREY,
        color=DARK,
        disabled=not ESRGAN_AVAILABLE or not _list_pth_models(),
    )
    refresh_models_btn = ft.IconButton(
        icon=ft.Icons.REFRESH,
        icon_color=WHITE,
        bgcolor=GREY,
        tooltip="Rafraîchir la liste des modèles",
    )
    enhance_progress_bar = ft.ProgressBar(color=BLUE, bgcolor=GREY, visible=False)
    enhance_status = ft.Text("", size=11, color=LIGHT_GREY)

    # ── Callbacks — modèles locaux ───────────────────────────────────────────

    def on_refresh_models(e) -> None:
        model_dropdown.options = _build_model_options()
        names = _list_pth_models()
        model_dropdown.value   = names[0] if names else ""
        run_model_btn.disabled = not ESRGAN_AVAILABLE or not names
        page.update()

    async def on_run_model(e) -> None:
        base = state["work_img"] or state["orig_img"]
        model_name = model_dropdown.value
        if base is None or state["working"] or not model_name:
            return

        state["working"]             = True
        run_model_btn.disabled       = True
        refresh_models_btn.disabled  = True
        send_btn.disabled            = True
        enhance_progress_bar.value   = None
        enhance_progress_bar.visible = True
        enhance_status.value         = f"Chargement de {model_name}…"
        page.update()

        has_alpha = (base.mode == "RGBA")
        alpha     = base.split()[3] if has_alpha else None

        def _progress_cb(value, label: str = "") -> None:
            enhance_progress_bar.value = value
            if label:
                enhance_status.value = label
            page.update()

        def _do_run():
            import torch as _torch
            import numpy as _np
            from spandrel import ModelLoader as _ModelLoader
            model_path = os.path.join(_MODELS_DIR, model_name)
            if model_name not in _custom_model_cache:
                _dev = _pick_torch_device()
                _progress_cb(None, f"Chargement de {model_name}…")
                desc = _ModelLoader().load_from_file(model_path)
                use_fp16 = (_dev == "cuda") and desc.supports_half
                desc.to(_dev, _torch.float16 if use_fp16 else _torch.float32)
                desc.model.eval()
                _custom_model_cache[model_name] = desc
            desc  = _custom_model_cache[model_name]
            _dev  = next(iter(desc.model.parameters())).device
            use_fp16 = (desc.dtype == _torch.float16)

            rgb = _np.array(base.convert("RGB")).astype(_np.float32) / 255.0
            h, w = rgb.shape[:2]

            TILE    = 512 if _dev.type == "cuda" else (384 if _dev.type == "mps" else 256)
            OVERLAP = TILE // 16
            STEP    = TILE - OVERLAP

            def _scale_factor():
                probe = _torch.zeros(1, 3, 4, 4, device=_dev)
                if use_fp16:
                    probe = probe.half()
                with _torch.inference_mode():
                    return desc(probe).shape[-1] // 4

            scale       = _scale_factor()
            out_h, out_w = h * scale, w * scale
            out_np_full = _np.zeros((out_h, out_w, 3), dtype=_np.float32)
            weight_map  = _np.zeros((out_h, out_w, 1), dtype=_np.float32)

            def _make_weight(th, tw):
                wy  = _np.ones(th, dtype=_np.float32)
                wx  = _np.ones(tw, dtype=_np.float32)
                fade = min(OVERLAP, th // 2, tw // 2)
                ramp = _np.linspace(0.0, 1.0, fade, dtype=_np.float32)
                wy[:fade] = ramp;  wy[-fade:] = ramp[::-1]
                wx[:fade] = ramp;  wx[-fade:] = ramp[::-1]
                return _np.outer(wy, wx)[:, :, _np.newaxis]

            ys = list(range(0, h - TILE, STEP)) + [max(0, h - TILE)]
            xs = list(range(0, w - TILE, STEP)) + [max(0, w - TILE)]
            if h <= TILE and w <= TILE:
                ys, xs = [0], [0]

            total_tiles = len(ys) * len(xs)
            done_tiles  = 0
            _progress_cb(0.0, f"Traitement — tuile 0/{total_tiles}")

            with _torch.inference_mode():
                for y0 in ys:
                    y1 = min(y0 + TILE, h)
                    for x0 in xs:
                        x1 = min(x0 + TILE, w)
                        tile_np = rgb[y0:y1, x0:x1]
                        tile_t  = _torch.from_numpy(tile_np).permute(2, 0, 1).unsqueeze(0).to(_dev)
                        if use_fp16:
                            tile_t = tile_t.half()
                        out_tile = desc(tile_t).squeeze(0).permute(1, 2, 0).clamp(0, 1)
                        if use_fp16:
                            out_tile = out_tile.float()
                        out_tile_np = out_tile.cpu().numpy()
                        oy0, ox0 = y0 * scale, x0 * scale
                        oy1, ox1 = oy0 + out_tile_np.shape[0], ox0 + out_tile_np.shape[1]
                        w_tile = _make_weight(out_tile_np.shape[0], out_tile_np.shape[1])
                        out_np_full[oy0:oy1, ox0:ox1] += out_tile_np * w_tile
                        weight_map  [oy0:oy1, ox0:ox1] += w_tile
                        done_tiles += 1
                        _progress_cb(
                            done_tiles / total_tiles,
                            f"Traitement — tuile {done_tiles}/{total_tiles}",
                        )

            out_np = ((_np.array(out_np_full) / _np.maximum(weight_map, 1e-6)).clip(0, 1) * 255).astype(_np.uint8)
            out = Image.fromarray(out_np)
            if has_alpha and alpha is not None:
                out = out.convert("RGBA")
                out.putalpha(alpha.resize(out.size, Image.Resampling.LANCZOS))
            return out

        try:
            async with _veiled("Traitement en cours…"):
                try:
                    result = await asyncio.to_thread(_do_run)
                except (OSError, RuntimeError) as gpu_ex:
                    # cuDNN cassé (WinError 127…) : on refait sur le CPU.
                    msg = str(gpu_ex).lower()
                    if ai_ops._cuda_ok is False or not (
                            "cuda" in msg or "dll" in msg):
                        raise
                    print(f"[DeJPG] GPU KO, CPU à la place : {gpu_ex}")
                    ai_ops._cuda_ok = False
                    _custom_model_cache.pop(model_name, None)
                    result = await asyncio.to_thread(_do_run)
            state["undo_img"]  = state["work_img"]
            state["work_img"]  = result
            state["modified"]  = True
            undo_btn.disabled   = False
            save_btn.disabled   = False
            enhance_status.value = f"[OK] {model_name} → {result.width}×{result.height} px"
        except Exception as ex:
            enhance_status.value = f"[ERREUR] {model_name} : {ex}"
        finally:
            state["working"]             = False
            enhance_progress_bar.visible = False
            run_model_btn.disabled       = not ESRGAN_AVAILABLE or not _list_pth_models()
            refresh_models_btn.disabled  = False
            has_sel    = state["selection"] is not None
            has_prompt = bool(prompt_field.value and prompt_field.value.strip())
            send_btn.disabled = not (has_sel and has_prompt)
            page.update()
            _render_preview()

    run_model_btn.on_click      = on_run_model
    refresh_models_btn.on_click = on_refresh_models

    # ── Topaz Wonder (API) ───────────────────────────────────────────────────
    # ponytail: un seul modèle Topaz pour l'instant (Wonder). Bloom et Face
    # Recovery pourront être ajoutés en dupliquant ce bouton avec un autre
    # nom de modèle une fois ce circuit validé à l'usage.

    def _topaz_api_key() -> str | None:
        return (credentials.get_secret("topaz")
                or credentials.get_credential("topaz", "api-key"))

    topaz_wonder_btn = ft.Button(
        "Wonder",
        icon=ft.Icons.AUTO_AWESOME,
        bgcolor=YELLOW,
        color=DARK,
        expand=2,
        tooltip="Topaz Wonder — upscale génératif via l'API Topaz Labs",
    )
    topaz_wonder_x2_btn = ft.Button(
        "x2", bgcolor=GREY, color=WHITE, expand=1,
        tooltip="Topaz Wonder — sortie à 2x la taille de l'image de travail",
    )
    topaz_wonder_x4_btn = ft.Button(
        "x4", bgcolor=GREY, color=WHITE, expand=1,
        tooltip="Topaz Wonder — sortie à 4x la taille de l'image de travail",
    )
    # Bloom volontairement absent : gourmand en crédits même en test
    # (retour user) — à ajouter plus tard si besoin ponctuel confirmé.
    topaz_face_recovery_btn = ft.Button(
        "Face Recovery", icon=ft.Icons.FACE_RETOUCHING_NATURAL,
        bgcolor=YELLOW, color=DARK, expand=True,
        tooltip="Topaz Face Recovery V3 — restauration/netteté des visages",
    )

    _topaz_buttons = [topaz_wonder_btn, topaz_wonder_x2_btn,
                      topaz_wonder_x4_btn, topaz_face_recovery_btn]

    def _set_topaz_buttons_disabled(disabled: bool) -> None:
        for btn in _topaz_buttons:
            btn.disabled = disabled

    async def _run_topaz(model: str, label: str, extra_data: dict,
                          endpoint: str = "enhance-gen") -> None:
        base = state["work_img"] or state["orig_img"]
        if base is None or state["working"]:
            return
        api_key = _topaz_api_key()
        if not api_key:
            enhance_status.value = ("[ERREUR] Clé Topaz manquante : "
                                     "Hub › Identifiants")
            page.update()
            return

        state["working"]             = True
        _set_topaz_buttons_disabled(True)
        run_model_btn.disabled       = True
        send_btn.disabled            = True
        enhance_progress_bar.value   = None
        enhance_progress_bar.visible = True
        enhance_status.value         = f"{label} — envoi de l'image…"
        page.update()

        def _do_run():
            buf = io.BytesIO()
            base.convert("RGB").save(buf, format="JPEG", quality=95)
            buf.seek(0)
            data = {"model": model, **extra_data}
            resp = requests.post(
                f"https://api.topazlabs.com/image/v1/{endpoint}/async",
                headers={"X-API-KEY": api_key},
                data=data,
                files={"image": ("image.jpg", buf, "image/jpeg")},
                timeout=60,
            )
            if not resp.ok:
                raise RuntimeError(
                    f"HTTP {resp.status_code} — {resp.text[:300]}")
            process_id = resp.json()["process_id"]

            status_url = f"https://api.topazlabs.com/image/v1/status/{process_id}"
            while True:
                time.sleep(2)
                st = requests.get(status_url, headers={"X-API-KEY": api_key},
                                   timeout=30).json()["status"]
                if st == "Completed":
                    break
                if st in ("Failed", "Cancelled"):
                    raise RuntimeError(f"Topaz a renvoyé le statut : {st}")

            dl = requests.get(
                f"https://api.topazlabs.com/image/v1/download/{process_id}",
                headers={"X-API-KEY": api_key}, timeout=30,
            )
            dl.raise_for_status()
            image_url = dl.json()["download_url"]
            img_resp = requests.get(image_url, timeout=60)
            img_resp.raise_for_status()
            return Image.open(io.BytesIO(img_resp.content)).convert("RGB")

        try:
            async with _veiled("Traitement en cours…"):
                result = await asyncio.to_thread(_do_run)
            state["undo_img"]  = state["work_img"]
            state["work_img"]  = result
            state["modified"]  = True
            undo_btn.disabled  = False
            save_btn.disabled  = False
            enhance_status.value = f"[OK] {label} → {result.width}×{result.height} px"
        except Exception as ex:
            enhance_status.value = f"[ERREUR] {label} : {ex}"
        finally:
            state["working"]             = False
            enhance_progress_bar.visible = False
            _set_topaz_buttons_disabled(False)
            run_model_btn.disabled       = not ESRGAN_AVAILABLE or not _list_pth_models()
            has_sel    = state["selection"] is not None
            has_prompt = bool(prompt_field.value and prompt_field.value.strip())
            send_btn.disabled = not (has_sel and has_prompt)
            page.update()
            _render_preview()

    def _wonder_data(scale: int | None) -> dict:
        base = state["work_img"] or state["orig_img"]
        if not scale or base is None:
            return {}
        return {"outputWidth": base.width * scale,
                "outputHeight": base.height * scale}

    async def on_run_topaz_wonder(e) -> None:
        await _run_topaz("Wonder 3.5", "Topaz Wonder", _wonder_data(None))

    async def on_run_topaz_wonder_x2(e) -> None:
        await _run_topaz("Wonder 3.5", "Topaz Wonder x2", _wonder_data(2))

    async def on_run_topaz_wonder_x4(e) -> None:
        await _run_topaz("Wonder 3.5", "Topaz Wonder x4", _wonder_data(4))

    async def on_run_topaz_face_recovery(e) -> None:
        await _run_topaz("Face Recovery V3", "Topaz Face Recovery", {},
                          endpoint="restore-gen")

    topaz_wonder_btn.on_click        = on_run_topaz_wonder
    topaz_wonder_x2_btn.on_click     = on_run_topaz_wonder_x2
    topaz_wonder_x4_btn.on_click     = on_run_topaz_wonder_x4
    topaz_face_recovery_btn.on_click = on_run_topaz_face_recovery

    # ── Extension IA — outpainting ───────────────────────────────────────────

    _PREV_SZ  = 280
    _BLUE_MAX = 150

    _ep: dict = {
        "bx": 0, "by": 0, "bw": _BLUE_MAX, "bh": _BLUE_MAX,
        "rx1": 0, "ry1": 0, "rx2": _BLUE_MAX, "ry2": _BLUE_MAX,
        "scale_x": 1.0, "scale_y": 1.0,
        "dragging": None, "drag_origin": None, "drag_r_origin": None,
    }

    ep_top_lbl    = ft.Text("Haut : 0 px",    size=11, color=LIGHT_GREY)
    ep_bot_lbl    = ft.Text("Bas : 0 px",     size=11, color=LIGHT_GREY)
    ep_left_lbl   = ft.Text("Gauche : 0 px",  size=11, color=LIGHT_GREY)
    ep_right_lbl  = ft.Text("Droite : 0 px",  size=11, color=LIGHT_GREY)
    ep_canvas     = cv.Canvas(width=_PREV_SZ, height=_PREV_SZ, shapes=[])
    ep_status_lbl = ft.Text("", size=11, color=LIGHT_GREY)
    expand_progress = ft.ProgressBar(color=BLUE, bgcolor=GREY, visible=False)

    # Qualité Gemini pour l'extension : la marge est de toute façon
    # sur-échantillonnée par le modèle d'upscale sélectionné ensuite —
    # 1K par défaut (le max coûte plus cher/lent pour un gain repris par
    # l'upscale local), à monter au cas par cas si besoin.
    expand_quality_dropdown = _seg(
        [(q, q) for q in ("1K", "2K", "4K")], "1K")

    # Consigne optionnelle envoyée à Gemini pour l'extension — vide =
    # consigne générique auto-générée par `ai_ops.run_outpaint` (continuer
    # le style/l'éclairage/les couleurs). Utile pour un fond à motif
    # structuré (ex. guirlande de ballons) où Gemini a besoin d'être guidé
    # explicitement pour ne pas décaler le motif (retour user : aucune
    # largeur de fondu ne rattrape un motif mal aligné, contrairement à un
    # simple écart de couleur).
    expand_prompt_field = ft.TextField(
        label="Consigne (optionnel)",
        hint_text="Ex. : continue exactement la guirlande de ballons, même taille et espacement",
        text_size=11, dense=True, color=WHITE, bgcolor=GREY,
        border=input_border(LIGHT_GREY),
        multiline=True, min_lines=2, max_lines=3,
    )

    # Slider de fondu du raccord extension/photo d'origine, visible
    # seulement après une extension — même principe que feather_slider
    # (retouche) : ajustable après coup, sans rappeler Gemini. Fraction de
    # la largeur RÉELLEMENT AJOUTÉE (cf. composite_outpaint), pas de la
    # bande de contexte envoyée à Gemini (bien plus large) : ancré sur le
    # vrai bord photo/marge, pas sur celle du contexte.
    expand_feather_slider = ft.Slider(
        min=0, max=1, divisions=40,
        value=CONSTANTS.AI_EXPAND_FEATHER_RATIO,
        label="{value}", active_color=BLUE,
    )
    expand_feather_row = ft.Column(
        [ft.Text("Fondu du raccord", size=11, color=LIGHT_GREY), expand_feather_slider],
        spacing=0, visible=False,
    )

    def _ep_margins() -> tuple[int, int, int, int]:
        e = _ep
        return (
            max(0, round((e["by"]                    - e["ry1"]) * e["scale_y"])),
            max(0, round((e["ry2"] - e["by"] - e["bh"]) * e["scale_y"])),
            max(0, round((e["bx"]                    - e["rx1"]) * e["scale_x"])),
            max(0, round((e["rx2"] - e["bx"] - e["bw"]) * e["scale_x"])),
        )

    def _ep_redraw() -> None:
        e = _ep
        shapes = ep_canvas.shapes
        shapes.clear()
        shapes.append(cv.Rect(
            x=0, y=0, width=_PREV_SZ, height=_PREV_SZ,
            paint=ft.Paint(color="#2a2a2a", style=ft.PaintingStyle.FILL),
        ))
        rw, rh = e["rx2"] - e["rx1"], e["ry2"] - e["ry1"]
        shapes.append(cv.Rect(
            x=e["rx1"], y=e["ry1"], width=rw, height=rh,
            paint=ft.Paint(
                color=ft.Colors.with_opacity(0.12, ft.Colors.RED_400),
                style=ft.PaintingStyle.FILL,
            ),
        ))
        shapes.append(cv.Rect(
            x=e["rx1"], y=e["ry1"], width=rw, height=rh,
            paint=ft.Paint(
                color=ft.Colors.RED_400,
                style=ft.PaintingStyle.STROKE,
                stroke_width=2.0,
            ),
        ))
        shapes.append(cv.Rect(
            x=e["bx"], y=e["by"], width=e["bw"], height=e["bh"],
            paint=ft.Paint(
                color=ft.Colors.with_opacity(0.25, ft.Colors.BLUE_400),
                style=ft.PaintingStyle.FILL,
            ),
        ))
        shapes.append(cv.Rect(
            x=e["bx"], y=e["by"], width=e["bw"], height=e["bh"],
            paint=ft.Paint(
                color=ft.Colors.BLUE_400,
                style=ft.PaintingStyle.STROKE,
                stroke_width=2.0,
            ),
        ))
        H = 8
        mid_rx = (e["rx1"] + e["rx2"]) / 2
        mid_ry = (e["ry1"] + e["ry2"]) / 2
        for hx, hy in [
            (mid_rx - H / 2, e["ry1"] - H / 2),
            (mid_rx - H / 2, e["ry2"] - H / 2),
            (e["rx1"] - H / 2, mid_ry - H / 2),
            (e["rx2"] - H / 2, mid_ry - H / 2),
        ]:
            shapes.append(cv.Rect(
                x=hx, y=hy, width=H, height=H,
                paint=ft.Paint(color=ft.Colors.RED_400, style=ft.PaintingStyle.FILL),
            ))
        ep_canvas.update()
        top, bot, left, right = _ep_margins()
        ep_top_lbl.value = f"Haut : {top} px"
        ep_top_lbl.update()
        ep_bot_lbl.value = f"Bas : {bot} px"
        ep_bot_lbl.update()
        ep_left_lbl.value = f"Gauche : {left} px"
        ep_left_lbl.update()
        ep_right_lbl.value = f"Droite : {right} px"
        ep_right_lbl.update()

    def _ep_reset() -> None:
        img = state["work_img"] or state["orig_img"]
        if img is None:
            return
        iw, ih = img.size
        if iw >= ih:
            bw, bh = _BLUE_MAX, max(1, round(_BLUE_MAX * ih / iw))
        else:
            bw, bh = max(1, round(_BLUE_MAX * iw / ih)), _BLUE_MAX
        bx, by = (_PREV_SZ - bw) // 2, (_PREV_SZ - bh) // 2
        _ep.update({
            "bx": bx, "by": by, "bw": bw, "bh": bh,
            "rx1": bx, "ry1": by, "rx2": bx + bw, "ry2": by + bh,
            "scale_x": iw / bw, "scale_y": ih / bh,
            "dragging": None, "drag_origin": None, "drag_r_origin": None,
        })

    _HIT_TOL = 10

    def _ep_hit_edge(cx: float, cy: float) -> str | None:
        e = _ep
        t = _HIT_TOL
        checks = [
            ("top",    abs(cy - e["ry1"]) < t and e["rx1"] - t < cx < e["rx2"] + t),
            ("bottom", abs(cy - e["ry2"]) < t and e["rx1"] - t < cx < e["rx2"] + t),
            ("left",   abs(cx - e["rx1"]) < t and e["ry1"] - t < cy < e["ry2"] + t),
            ("right",  abs(cx - e["rx2"]) < t and e["ry1"] - t < cy < e["ry2"] + t),
        ]
        for name, condition in checks:
            if condition:
                return name
        return None

    def _on_ep_pan_start(ev) -> None:
        cx, cy = float(ev.local_position.x), float(ev.local_position.y)
        _ep["dragging"]      = _ep_hit_edge(cx, cy)
        _ep["drag_origin"]   = (cx, cy)
        _ep["drag_r_origin"] = (_ep["rx1"], _ep["ry1"], _ep["rx2"], _ep["ry2"])

    def _on_ep_pan_update(ev) -> None:
        e = _ep
        if not e["dragging"]:
            return
        cx, cy = float(ev.local_position.x), float(ev.local_position.y)
        ox, oy = e["drag_origin"]
        orx1, ory1, orx2, ory2 = e["drag_r_origin"]
        dx, dy = cx - ox, cy - oy
        if e["dragging"] == "top":
            e["ry1"] = max(0, min(ory1 + dy, e["by"]))
        elif e["dragging"] == "bottom":
            e["ry2"] = min(_PREV_SZ, max(ory2 + dy, e["by"] + e["bh"]))
        elif e["dragging"] == "left":
            e["rx1"] = max(0, min(orx1 + dx, e["bx"]))
        elif e["dragging"] == "right":
            e["rx2"] = min(_PREV_SZ, max(orx2 + dx, e["bx"] + e["bw"]))
        _ep_redraw()

    def _on_ep_pan_end(_) -> None:
        _ep["dragging"] = None

    ep_gesture = ft.GestureDetector(
        content=ft.Container(width=_PREV_SZ, height=_PREV_SZ),
        on_pan_start=_on_ep_pan_start,
        on_pan_update=_on_ep_pan_update,
        on_pan_end=_on_ep_pan_end,
        mouse_cursor=ft.MouseCursor.PRECISE,
    )

    # Recollage réel (pleine résolution) du fondu extension/original —
    # aucun appel réseau, juste `ai_ops.composite_outpaint` (paste + flou).
    def _composite_expand(ratio: float) -> None:
        gemini_canvas = state.get("expand_gemini_canvas")
        orig_rgb       = state.get("expand_orig_rgb")
        margins        = state.get("expand_margins")
        if gemini_canvas is None or orig_rgb is None or margins is None:
            return
        state["work_img"] = ai_ops.composite_outpaint(
            gemini_canvas, orig_rgb, margins, feather_ratio=ratio)
        state["modified"] = True

    # Aperçu live du fondu sur une base réduite (cf. _composite_retouch_
    # preview) : les canevas d'extension sont souvent bien plus grands
    # qu'une sélection de retouche, un recollage plein format à chaque
    # tick du slider serait trop lent.
    _expand_prev = {"gemini": None, "gemini_small": None, "orig_small": None,
                    "margins_small": None}

    def _prepare_expand_preview() -> None:
        gemini_canvas = state.get("expand_gemini_canvas")
        orig_rgb       = state.get("expand_orig_rgb")
        margins        = state.get("expand_margins")
        if gemini_canvas is None or orig_rgb is None or margins is None:
            _expand_prev["gemini"] = None
            return
        gemini_small, scale = _flatten_reduced(gemini_canvas)
        orig_small = orig_rgb.resize(
            (max(1, round(orig_rgb.width * scale)),
             max(1, round(orig_rgb.height * scale))),
            Image.Resampling.BILINEAR)
        top, bot, left, right = margins
        margins_small = (round(top * scale), round(bot * scale),
                         round(left * scale), round(right * scale))
        _expand_prev.update(gemini=gemini_canvas, gemini_small=gemini_small,
                            orig_small=orig_small, margins_small=margins_small)

    def _composite_expand_preview(ratio: float) -> None:
        if _expand_prev["gemini"] is not state.get("expand_gemini_canvas"):
            _prepare_expand_preview()
        gemini_small = _expand_prev["gemini_small"]
        orig_small   = _expand_prev["orig_small"]
        if gemini_small is None or orig_small is None:
            return
        shown = ai_ops.composite_outpaint(
            gemini_small, orig_small, _expand_prev["margins_small"],
            feather_ratio=ratio)
        shown = image_ops.compensate_for_display(shown)
        preview_img.src = f"data:image/jpeg;base64,{image_to_b64(shown)}"
        preview_img.update()

    def on_expand_feather_change(e) -> None:
        _composite_expand_preview(expand_feather_slider.value)

    def on_expand_feather_change_end(e) -> None:
        _composite_expand(expand_feather_slider.value)
        _render_preview()

    expand_feather_slider.on_change     = on_expand_feather_change
    expand_feather_slider.on_change_end = on_expand_feather_change_end

    expand_btn = ft.Button(
        "Étendre l'image…",
        icon=ft.Icons.PHOTO_SIZE_SELECT_LARGE,
        bgcolor=BLUE,
        color=DARK,
        disabled=True,
        tooltip="Étendre le canevas via Gemini (outpainting)",
    )

    async def on_expand_gemini(_) -> None:
        top, bot, left, right = _ep_margins()
        if top + bot + left + right == 0:
            ep_status_lbl.value = "Glissez les bords rouges pour définir des marges."
            ep_status_lbl.update()
            return
        img = state["work_img"] or state["orig_img"]
        if img is None or state["working"]:
            return

        expand_dialog.open = False
        page.update()

        state["working"]        = True
        send_btn.disabled       = True
        expand_btn.disabled     = True
        expand_progress.value   = None
        expand_progress.visible = True
        iw, ih = img.size
        new_w, new_h = iw + left + right, ih + top + bot
        status_text.value = (
            f"Extension… {iw}×{ih} → {new_w}×{new_h} px  (↑{top} ↓{bot} ←{left} →{right})"
        )
        page.update()

        def _do_expand():
            try:
                result = ai_ops.run_outpaint(
                    img, (top, bot, left, right),
                    prompt=(expand_prompt_field.value.strip() or None),
                    upscale_model=(model_dropdown.value or None),
                    resolution=_seg_value(expand_quality_dropdown),
                )
                return (result, "")
            except RuntimeError as ex:
                return (None, str(ex))

        _elapsed = {"s": 0}

        async def _tick():
            while state["working"]:
                await asyncio.sleep(1)
                _elapsed["s"] += 1
                if state["working"]:
                    status_text.value = f"Extension… ({_elapsed['s']}s)"
                    page.update()

        _timer_task = asyncio.create_task(_tick())

        try:
            async with _veiled("Extension en cours…"):
                result, text_resp = await _gemini_wait(
                    asyncio.to_thread(_do_expand),
                    CONSTANTS.AI_GEMINI_EXPAND_TIMEOUT)
            if result is None:
                status_text.value = f"[Gemini] {text_resp or 'Aucune image reçue.'}"
                return

            gemini_canvas, orig_rgb = result
            state["undo_img"] = (state["work_img"] or state["orig_img"]).copy()
            state["expand_gemini_canvas"] = gemini_canvas
            state["expand_orig_rgb"]      = orig_rgb
            state["expand_margins"]       = (top, bot, left, right)
            expand_feather_slider.value = CONSTANTS.AI_EXPAND_FEATHER_RATIO
            expand_feather_row.visible  = True
            _composite_expand(CONSTANTS.AI_EXPAND_FEATHER_RATIO)
            undo_btn.disabled  = False
            save_btn.disabled  = False
            status_text.value  = f"[OK] {iw}×{ih} → {new_w}×{new_h} px"

        except asyncio.CancelledError:
            status_text.value = "Extension annulée"
        except asyncio.TimeoutError:
            status_text.value = "[ERREUR] Gemini n'a pas répondu en 5 minutes."
        except Exception as ex:
            status_text.value = f"[ERREUR] {ex}"
        finally:
            _timer_task.cancel()
            _gemini_wait_done()
            state["working"]        = False
            expand_progress.visible = False
            expand_btn.disabled     = state["orig_img"] is None
            has_sel    = state["selection"] is not None
            has_prompt = bool(prompt_field.value and prompt_field.value.strip())
            send_btn.disabled = not (has_sel and has_prompt)
            _render_preview()

    def _open_expand_dialog(_) -> None:
        _ep_reset()
        ep_status_lbl.value = ""
        expand_dialog.open  = True
        page.update()
        _ep_redraw()

    expand_btn.on_click = _open_expand_dialog

    expand_dialog = ft.AlertDialog(
        modal=True,
        title=ft.Text("Étendre l'image"),
        content=ft.Column(
            [
                ft.Text(
                    "Glissez les bords du rectangle rouge pour définir les marges d'extension.",
                    size=11, color=LIGHT_GREY,
                ),
                ft.Container(
                    content=ft.Stack([ep_canvas, ep_gesture]),
                    width=_PREV_SZ, height=_PREV_SZ,
                    border=ft.Border.all(1, GREY),
                    border_radius=6,
                    clip_behavior=ft.ClipBehavior.HARD_EDGE,
                ),
                ft.Row(
                    [
                        ft.Column([ep_top_lbl, ep_bot_lbl],    spacing=2),
                        ft.Column([ep_left_lbl, ep_right_lbl], spacing=2),
                    ],
                    spacing=24,
                ),
                expand_quality_dropdown,
                expand_prompt_field,
                ep_status_lbl,
            ],
            spacing=10,
            tight=True,
        ),
        actions=[
            _dlg_btn(
                "Annuler", "cancel",
                on_click=lambda e: (setattr(expand_dialog, "open", False), page.update()),
            ),
            _dlg_btn(
                "Valider",
                on_click=lambda e: page.run_task(on_expand_gemini, e),
            ),
        ],
        actions_alignment=ft.MainAxisAlignment.END,
    )
    page.overlay.append(expand_dialog)

    # ── Suppression de fond (rembg) ──────────────────────────────────────────

    rembg_dropdown = _seg(
        [(o, o) for o in ("Blanc", "Gris", "Flou", "Transparent")],
        "Blanc",
        on_change=lambda e: on_rembg_bg_change(e),
        disabled=not REMBG_AVAILABLE,
        tooltip="Type de fond après suppression" if REMBG_AVAILABLE else "pip install rembg onnxruntime",
    )
    rembg_apply_btn = ft.Button(
        "Supprimer le fond",
        icon=ft.Icons.AUTO_FIX_HIGH,
        bgcolor=GREY,
        color=WHITE,
        disabled=True,
        tooltip="Supprimer le fond via rembg" if REMBG_AVAILABLE else "pip install rembg onnxruntime",
    )
    rembg_progress = ft.ProgressBar(color=BLUE, bgcolor=GREY, visible=False)
    rembg_status   = ft.Text("", size=11, color=LIGHT_GREY)

    # Sélection de départ : 0 = rapide (u2net), 2 = instantané (pipette
    # flood fill, sans IA — cf. Recadrage manuel.pyw, logique partagée
    # via image_ops.FloodPipette). Le précis (birefnet) ne sert plus
    # qu'à la finition des traits.
    # ponytail: Instantané retiré (retour user) ; pipette inatteignable.
    _rembg_mode    = [0]
    _rembg_human   = [True]    # True = portrait/human_seg, False = general
    _rembg_sessions: dict = {}
    image_ops.preload_rembg(
        _rembg_sessions, "u2net_human_seg" if _rembg_human[0] else "u2net")
    _rembg_erosion_pct = [0.0]
    _rembg_feather_pct = [0.0]
    _pipette = image_ops.FloodPipette(CONSTANTS.RECADRAGE_FLOOD_TOLERANCE)
    _pipette_start: list = [None]   # (cx, cy) écran, capturé par _on_pan_down

    # Boutons glissants (retour user) ; valeurs = indices de _rembg_mode.
    rembg_precise_btn = _seg(
        [(2, "Instantané"), (0, "Rapide")], _rembg_mode[0], expand=True,
        on_change=lambda e: on_rembg_precise_toggle(e),
        tooltip="Sélection de départ")
    rembg_precise_btn.visible = False
    rembg_model_btn = _seg(
        [(True, "Humain"), (False, "Général"), ("gemini", "Gemini")],
        True if REMBG_AVAILABLE else "gemini",
        on_change=lambda e: on_rembg_model_toggle(e))

    _pipette_tolerance_label = ft.Text(
        f"Tol. {_pipette.tolerance}", size=11, color=LIGHT_GREY)
    pipette_sign_btn = ft.IconButton(
        icon=ft.Icons.ADD_CIRCLE_OUTLINE,
        icon_color=GREEN,
        tooltip="Pipette : ajoute à la sélection (cliquer pour passer en retrait)",
        visible=_rembg_mode[0] == 2,
        icon_size=18,
        style=ft.ButtonStyle(padding=ft.Padding.all(2)),
    )

    # Érosion -2..2 % (négatif = élargit le masque), comme Recadrage.
    rembg_erosion_slider = ft.Slider(
        value=0, min=-2, max=2, divisions=40, label="{value} %",
        active_color=ORANGE, expand=True,
    )
    rembg_feather_slider = ft.Slider(
        value=0, min=0, max=0.5, divisions=20, label="{value} %",
        active_color=BLUE, expand=True,
    )

    # ── Retouche du masque (pinceaux Ajouter/Soustraire, GrabCut) ──
    # Même moteur que Recadrage manuel (image_ops.MaskEditor) : l'aperçu
    # rejoue les retouches à taille réduite, la pleine résolution est
    # calculée en tâche de fond (cf. _LazyState, _bake_later).
    _MASK_PREVIEW_PX = 2000
    _MASK_LIVE_PX = 1000
    _mask: dict = {
        "editor":  None,   # image_ops.MaskEditor, créé au premier trait
        "base_of": None,   # rembg_rgba dont vient le masque de départ
        # 0 = déplacer, 1 = ajouter (étend le rouge, retire de l'image),
        # 2 = soustraire (efface le rouge, rend au sujet).
        "tool":    0,
        "overlay": False,  # vue de contrôle (fond teinté de rouge)
        "brush":   24,     # rayon du pinceau, pixels écran
        "sizes":   [24, 12],  # rayon retenu : pinceaux, Affiner
        "stroke":  None,   # [sujet, rayon image, [(x, y)…]]
        "busy":    False,  # trait en cours de raffinement
    }
    mask_tool_btn = ui_helpers.seg_grid(
        ["Déplacer", "Ajouter", "Soustraire", "Affiner"], 0,
        (BLUE, RED, GREEN, VIOLET), lambda i: on_mask_tool_change(i),
        dark=DARK, light=WHITE, order=(0, 3, 1, 2), border=LIGHT_GREY, tooltip="Pinceaux du masque")
    brush_size_slider = ft.Slider(
        value=_mask["brush"], min=4, max=120, divisions=29,
        label="{value}", active_color=RED, expand=True,
        on_change=lambda e: _brush_size(int(e.control.value)),
    )
    mask_overlay_btn = ft.IconButton(
        icon=ft.Icons.LAYERS_OUTLINED, icon_color=LIGHT_GREY,
        tooltip="Voir le masque", icon_size=20,
        on_click=lambda e: on_mask_overlay_toggle(e),
        style=ft.ButtonStyle(padding=ft.Padding.all(4)))
    mask_undo_btn = ft.IconButton(
        icon=ft.Icons.UNDO, icon_color=ORANGE,
        tooltip="Annuler la dernière retouche (Ctrl+Z)", icon_size=20,
        on_click=lambda e: on_mask_undo(e),
        style=ft.ButtonStyle(padding=ft.Padding.all(4)))
    mask_recalc_btn = ft.Button(
        "Recalculer", icon=ft.Icons.AUTO_FIX_NORMAL,
        bgcolor=VIOLET, color=DARK, expand=True,
        tooltip="Recalculer le détourage d'après les traits",
        on_click=lambda e: page.run_task(on_mask_recalc, e),
        style=ft.ButtonStyle(padding=ft.Padding.symmetric(horizontal=6)),
    )
    # Prend la place de la grille d'outils tant que des traits Affiner
    # attendent (sur la photo, il gênait — retour user).
    affine_ok_btn = ft.FilledButton(
        "OK", icon=ft.Icons.CHECK, bgcolor=VIOLET, color=DARK,
        icon_color=DARK, height=67, visible=False,  # hauteur de la grille
        style=ft.ButtonStyle(
            side=ft.BorderSide(1.5, WHITE),
            shape=ft.RoundedRectangleBorder(radius=9),
            text_style=ft.TextStyle(size=20, weight=ft.FontWeight.BOLD)),
        on_click=lambda e: page.run_task(_affine_ok))
    brush_ring = ft.Container(
        width=0, height=0, left=0, top=0, opacity=0,
        border=ft.Border.all(2, GREEN), border_radius=999,
    )  # masqué par l'opacité : le faire sortir de l'arbre décalerait
    # image_gesture dans la pile et couperait le glissé en cours.

    def _sync_pipette_sign_btn() -> None:
        if _pipette.sign == 1:
            pipette_sign_btn.icon = ft.Icons.ADD_CIRCLE_OUTLINE
            pipette_sign_btn.icon_color = GREEN
            pipette_sign_btn.tooltip = "Pipette : ajoute à la sélection (cliquer pour passer en retrait)"
        else:
            pipette_sign_btn.icon = ft.Icons.REMOVE_CIRCLE_OUTLINE
            pipette_sign_btn.icon_color = RED
            pipette_sign_btn.tooltip = "Pipette : retire de la sélection (cliquer pour repasser en ajout)"
        with contextlib.suppress(RuntimeError):  # retiré de la page
            pipette_sign_btn.update()

    def on_pipette_sign_toggle(e) -> None:
        _pipette.toggle_sign()
        _sync_pipette_sign_btn()

    def _on_gesture_secondary_tap(e) -> None:
        """Clic droit sur `image_gesture` : bascule ajoute/retire en mode
        pipette (Fond IA instantané), efface la sélection en mode
        retouche/SAM2 — les deux sessions ne rendent jamais `image_gesture`
        visible en même temps, donc pas de conflit possible entre les deux
        usages (retour user : pourquoi pas le clic droit ici aussi ?)."""
        if state["bg_pick_active"]:
            on_pipette_sign_toggle(e)
        else:
            on_clear_selection(e)

    def _bg_pick_cancel() -> None:
        """Désarme la pipette sans rien appliquer (image_gesture repasse
        en pan normal) — cf. `_pipette_cancel` de Recadrage manuel.pyw."""
        if state["bg_pick_active"]:
            state["bg_pick_active"]   = False
            image_gesture.visible      = False
            preview_viewer.pan_enabled = True
            image_gesture.update()
            preview_viewer.update()

    def on_rembg_precise_toggle(e) -> None:
        _bg_pick_cancel()
        _rembg_mode[0] = _seg_value(rembg_precise_btn)
        pipette_sign_btn.visible = _rembg_mode[0] == 2
        with contextlib.suppress(RuntimeError):  # retiré de la page
            pipette_sign_btn.update()
        rembg_apply_btn.disabled = not (REMBG_AVAILABLE or _rembg_mode[0] == 2)
        rembg_apply_btn.update()

    def on_rembg_model_toggle(e) -> None:
        value = _seg_value(rembg_model_btn)
        ia_mask_row.visible = value == "gemini"
        if ia_mask_row.visible:
            page.run_task(ia_mask_field.focus)
        else:  # Gemini : la finition des traits garde le dernier choix
            _rembg_human[0] = value
        ia_mask_row.update()

    pipette_sign_btn.on_click  = on_pipette_sign_toggle

    def on_rembg_erosion_change(e) -> None:
        _rembg_erosion_pct[0] = round(e.control.value, 1)

    def on_rembg_erosion_end(e) -> None:
        _rembg_erosion_pct[0] = round(e.control.value, 1)
        if state["rembg_active"]:
            _rembg_apply_composite()
            _render_preview()
            page.update()

    def on_rembg_feather_change(e) -> None:
        _rembg_feather_pct[0] = round(e.control.value, 2)

    def on_rembg_feather_end(e) -> None:
        _rembg_feather_pct[0] = round(e.control.value, 2)
        if state["rembg_active"]:
            _rembg_apply_composite()
            _render_preview()
            page.update()

    rembg_erosion_slider.on_change     = on_rembg_erosion_change
    rembg_erosion_slider.on_change_end = on_rembg_erosion_end
    rembg_erosion_track = ui_helpers.centered_slider(
        rembg_erosion_slider, ORANGE)
    rembg_feather_slider.on_change     = on_rembg_feather_change
    rembg_feather_slider.on_change_end = on_rembg_feather_end

    # Caches de rendu du détourage : `refs` garde les images sources
    # vivantes, les clés comparent par id() sans risque de réemploi.
    _rgba_small: dict = {"refs": None, "imgs": {}}
    _blur_small: dict = {"refs": None, "imgs": {}}
    _rembg_prev: dict = {"key": None, "refs": None, "img": None}

    def _cached_at(cache, src, size, make):
        if cache["refs"] is not src:
            cache.update(refs=src, imgs={})
        img = cache["imgs"].get(size)
        if img is None:
            if len(cache["imgs"]) > 2:
                cache["imgs"].clear()
            img = cache["imgs"][size] = make()
        return img

    def _rgba_at(rgba, size):
        """`rgba` réduit, couleurs et alpha séparément (un resize RGBA
        prémultiplie et noircit les pixels transparents, visibles dès
        qu'une érosion négative élargit le masque)."""
        if size == rgba.size:
            return rgba

        def make():
            small = rgba.convert("RGB").resize(
                size, Image.Resampling.BILINEAR)
            small.putalpha(rgba.getchannel("A").resize(
                size, Image.Resampling.BILINEAR))
            return small
        return _cached_at(_rgba_small, rgba, size, make)

    def _blur_at(before, size):
        def make():
            img = before.convert("RGB")
            if size != img.size:
                img = img.resize(size, Image.Resampling.BILINEAR)
            radius = max(1, round(64 * size[0] / before.width))
            return img.filter(ImageFilter.GaussianBlur(radius=radius))
        return _cached_at(_blur_small, before, size, make)

    def _rembg_snap(editor) -> dict:
        return {"rgba": state["rembg_rgba"],
                "before": state["rembg_before"], "editor": editor,
                "erosion": _rembg_erosion_pct[0],
                "feather": _rembg_feather_pct[0],
                "mode": _seg_value(rembg_dropdown)}

    def _rembg_render(snap, size=None, live=None, overlay=False):
        """Composite du détourage à `size` (défaut : pleine résolution) :
        masque (retouché si l'éditeur a des traits), érosion,
        adoucissement, puis fond choisi — ou vue de contrôle du masque.
        Pur : appelable depuis un thread."""
        rgba, editor = snap["rgba"], snap["editor"]
        size = tuple(size or rgba.size)
        if editor is not None:
            img = editor.compose(size, live)
        else:
            img = _rgba_at(rgba, size)
        img = image_ops.refine_alpha(img, snap["erosion"], snap["feather"])
        if overlay:
            return image_ops.mask_overlay(img)
        mode = snap["mode"]
        if mode == "Transparent":
            return img.copy()
        if mode == "Flou" and snap["before"] is not None:
            bg = _blur_at(snap["before"], size).copy()
        elif mode == "Gris":
            bg = Image.new("RGB", size,
                           tuple(CONSTANTS.RECADRAGE_REMBG_BG_GRAY[:3]))
        else:
            bg = Image.new("RGB", size, (255, 255, 255))
        bg.paste(img.convert("RGB"), mask=img.getchannel("A"))
        return bg

    def _checker(img):
        """Aperçu seulement : damier sous un rendu transparent, sinon la
        conversion RGB réaffichait la photo entière (retour user)."""
        if img.mode != "RGBA":
            return img
        w, h = img.size
        yy, xx = np.mgrid[0:h, 0:w]
        on = ((xx // 12 + yy // 12) % 2).astype(bool)
        bg = np.where(on[..., None], 200, 150).astype(np.uint8)
        bg = Image.fromarray(np.repeat(bg, 3, axis=2))
        bg.paste(img, mask=img.getchannel("A"))
        return bg

    def _rembg_preview(live=None) -> tuple[Image.Image, float]:
        """Aperçu réduit du détourage (RGB, échelle / pleine
        résolution), mis en cache hors trait en cours."""
        snap = _rembg_snap(_mask["editor"])
        full = snap["rgba"].size
        size = image_ops._fit_size(
            full, _MASK_LIVE_PX if live else _MASK_PREVIEW_PX)
        scale = size[0] / full[0]
        if live:
            return _checker(_rembg_render(
                snap, size, live, _mask["overlay"])), scale
        editor = snap["editor"]
        key = (id(snap["rgba"]), id(snap["before"]), id(editor),
               editor.version if editor is not None else -1,
               snap["erosion"], snap["feather"], snap["mode"],
               _mask["overlay"], size)
        if _rembg_prev["key"] != key:
            img = _checker(_rembg_render(snap, size, None,
                                         _mask["overlay"]))
            _rembg_prev.update(key=key, img=img,
                               refs=(snap["rgba"], snap["before"], editor))
        return _rembg_prev["img"], scale

    def _prewarm_preview() -> None:
        """Aperçu du détourage rendu et encodé d'avance (thread, sous le
        voile) : l'affichage qui suit ne fait que le reprendre."""
        base, _ = _rembg_preview()
        if _preview_b64_cache["src"] is not base:
            _preview_b64_cache.update(
                src=base,
                b64=image_to_b64(image_ops.compensate_for_display(base)))

    _bake_gen = [0]

    async def _bake_later(gen: int) -> None:
        """Pleine résolution en tâche de fond, après une pause dans les
        retouches ; ignorée si l'état a changé entre-temps."""
        await asyncio.sleep(0.8)
        while _mask["stroke"] is not None:
            await asyncio.sleep(0.3)
        if gen != _bake_gen[0]:
            return
        bake = state.bake
        if bake is None:
            return
        try:
            img = await asyncio.to_thread(bake)
        except Exception:
            return
        if state.bake is bake:
            state.flush(img)
            _stage()

    async def _bake_pending() -> None:
        """Termine hors du fil UI un calcul pleine résolution en
        attente (enregistrement)."""
        bake = state.bake
        if bake is None:
            return
        async with _veiled("Calcul du détourage…"):
            img = await asyncio.to_thread(bake)
        if state.bake is bake:
            state.flush(img)

    def _rembg_apply_composite() -> None:
        """Nouveau composite du détourage : l'aperçu le rend à taille
        réduite, l'image de travail pleine résolution est calculée en
        tâche de fond (ou à la première lecture, cf. _LazyState)."""
        rgba = state["rembg_rgba"]
        if rgba is None:
            return
        editor = _mask["editor"]
        if editor is not None and _mask["base_of"] is not rgba:
            # Le détourage a changé (pipette) : nouveau masque de
            # départ, les retouches déjà faites sont gardées.
            editor.rebase(np.asarray(rgba.getchannel("A")))
            _mask["base_of"] = rgba
        frozen = (editor.snapshot()
                  if editor is not None and editor.has_edits else None)
        snap = _rembg_snap(frozen)
        # Nouveau composite (fond, érosion, masque…) = retouche à
        # transmettre : sans ça, changer le fond APRÈS un premier envoi
        # (fin du calcul pleine résolution) laissait l'hôte sur l'ancien
        # composite — onglet Réglages et export restaient en Blanc.
        state["modified"] = True

        def bake():
            return _rembg_render(snap)
        state.bake = bake
        state.derived = True
        _bake_gen[0] += 1
        page.run_task(_bake_later, _bake_gen[0])

    def _mask_reset() -> None:
        """Oublie les retouches du masque (autre image, nouveau
        détourage, fond restauré)."""
        _mask.update(editor=None, base_of=None, stroke=None)
        _affine_ok_show()
        _rembg_prev["key"] = None

    def _mask_get_editor():
        """Éditeur du masque courant, créé à la première retouche. Sans
        détourage préalable, toute l'image est sujet : les traits
        Soustraire ou Recalculer font le détourage."""
        editor = _mask["editor"]
        if editor is not None:
            return editor
        if state.peek("work_img") is None or state["working"]:
            return None
        if not (state["rembg_active"] and state.derived
                and state["rembg_rgba"] is not None):
            before = state["work_img"]
            old = state["rembg_rgba"] if state["rembg_active"] else None
            rgba = before.convert("RGBA")
            if old is not None and old.size == rgba.size:
                rgba.putalpha(old.getchannel("A"))
            else:
                old = None
            state["rembg_before"] = before
            state["rembg_rgba"] = rgba
            state["rembg_active"] = True
            rembg_apply_btn.content = "Restaurer le fond"
            rembg_apply_btn.bgcolor = ORANGE
            save_btn.disabled = False
            base = None if old is None else np.asarray(old.getchannel("A"))
        else:
            base = np.asarray(state["rembg_rgba"].getchannel("A"))
        editor = image_ops.MaskEditor(state["rembg_before"], base)
        _mask.update(editor=editor, base_of=state["rembg_rgba"])
        _rembg_apply_composite()
        return editor

    def _brush_point(cx: float, cy: float) -> tuple[float, float]:
        """Point écran -> pixels pleine résolution, en flottants et sans
        borner : un trait peut commencer ou finir hors de l'image."""
        _, _, ox, oy, sx, sy = state["render_info"]
        return (cx - ox) / sx, (cy - oy) / sy

    def _ring_move(cx: float, cy: float) -> None:
        r = _mask["brush"]
        brush_ring.width = brush_ring.height = 2 * r
        brush_ring.left, brush_ring.top = cx - r, cy - r
        brush_ring.border = ft.Border.all(
            2, (RED, RED, GREEN, VIOLET)[_mask["tool"]])
        brush_ring.opacity = 1
        brush_ring.update()

    def _ring_hide() -> None:
        if brush_ring.opacity:
            brush_ring.opacity = 0
            brush_ring.update()

    _live = {"busy": False, "dirty": False}

    def _live_tick() -> None:
        """Rendu de l'aperçu hors du fil UI, le dernier état gagne."""
        _live["dirty"] = True
        if not _live["busy"]:
            _live["busy"] = True
            page.run_task(_live_loop)

    async def _live_loop() -> None:
        try:
            while _live["dirty"]:
                _live["dirty"] = False
                stroke = _mask["stroke"]
                live = ((stroke[0], stroke[1], list(stroke[2]))
                        if stroke else None)
                if live and _mask["tool"] == 3:
                    live += ((160, 90, 230),)  # voile Affiner

                def work():
                    base, _ = _rembg_preview(live)
                    if _preview_b64_cache["src"] is base:
                        return base, _preview_b64_cache["b64"]
                    return base, image_to_b64(
                        image_ops.compensate_for_display(base))
                base, b64 = await asyncio.to_thread(work)
                if live is None:
                    _preview_b64_cache.update(src=base, b64=b64)
                preview_img.src = f"data:image/jpeg;base64,{b64}"
                preview_img.update()
        except Exception as ex:
            rembg_status.value = f"[ERREUR] aperçu du masque : {ex}"
            rembg_status.update()
        finally:
            _live["busy"] = False

    def _stroke_begin(cx: float, cy: float) -> None:
        if _mask["busy"]:
            return  # trait précédent encore en calcul
        if state["render_info"] is None or _mask_get_editor() is None:
            return
        # Rayon fixé en pixels écran (vue non zoomée en mode pinceau).
        sx = state["render_info"][4]
        # Les pinceaux agissent sur le rouge (fond retiré) : Ajouter
        # l'étend, Soustraire le rend au sujet (keep).
        _mask["stroke"] = [_mask["tool"] == 2,
                           _mask["brush"] / max(1e-6, sx),
                           [_brush_point(cx, cy)]]
        _ring_move(cx, cy)
        _live_tick()

    def _stroke_move(cx: float, cy: float) -> None:
        stroke = _mask["stroke"]
        if stroke is None:
            return
        stroke[2].append(_brush_point(cx, cy))
        _ring_move(cx, cy)
        _live_tick()

    def _stroke_end() -> None:
        stroke, _mask["stroke"] = _mask["stroke"], None
        editor = _mask["editor"]
        if stroke is None or editor is None:
            return
        # Ajouter / Soustraire : GrabCut local, sans attente. Affiner :
        # modèle précis sur la seule zone peinte.
        engine = "cheveux" if _mask["tool"] == 3 else "instant"
        op = editor.add_stroke(stroke[0], stroke[1], stroke[2], engine)
        state["modified"] = True
        save_btn.disabled = False
        save_btn.update()
        _rembg_apply_composite()
        _live_tick()
        if op is not None and engine == "cheveux":
            _affine_ok_show()
        elif op is not None and engine != "brut":
            _mask["busy"] = True
            page.run_task(_stroke_refine, editor, op)

    def _affine_ok_show() -> None:
        editor = _mask["editor"]
        on = bool(editor is not None and editor.pending_affine())
        if affine_ok_btn.visible != on:
            affine_ok_btn.visible = on
            mask_tool_btn.visible = not on
            with contextlib.suppress(RuntimeError):  # retiré de la page
                affine_ok_btn.update()
                mask_tool_btn.update()

    async def _affine_ok() -> None:
        """Calcule tous les traits Affiner en attente, sous un voile."""
        editor = _mask["editor"]
        if editor is None or _mask["busy"]:
            return
        ops = editor.pending_affine()
        segment = (functools.partial(_stroke_segment, True)
                   if REMBG_AVAILABLE and image_ops.big_model_ok()
                   else None)
        _mask["busy"] = True
        try:
            async with _veiled("Affinage…", delay=0.4):
                for op in ops:
                    await asyncio.to_thread(editor.refine_stroke, op,
                                            segment)
        except Exception as ex:
            rembg_status.value = f"[ERREUR] affinage : {ex}"
        finally:
            _mask["busy"] = False
        _affine_ok_show()
        if editor is _mask["editor"]:
            _rembg_apply_composite()
            # Affinage confirmé : retour à Déplacer, vue normale.
            on_mask_tool_change(0)
            mask_tool_btn.update()
            _live_tick()

    def _stroke_segment(precise: bool, image):
        """Modèle rembg sur le recadrage d'un trait (thread)."""
        return image_ops.rembg_alpha(
            image, precise=precise, human=_rembg_human[0],
            session_cache=_rembg_sessions)

    async def _stroke_refine(editor, op) -> None:
        """Raffine le trait qui vient d'être posé (cf.
        MaskEditor.refine_stroke) : GrabCut local, ou modèle IA sur la
        seule zone du trait, sous le voile."""
        engine = op["engine"]
        try:
            if engine == "cheveux":
                segment = (functools.partial(_stroke_segment, True)
                           if REMBG_AVAILABLE and image_ops.big_model_ok()
                           else None)
                async with _veiled("Affinage…", delay=0.4):
                    await asyncio.to_thread(editor.refine_stroke, op,
                                            segment)
            elif engine == "instant":
                await asyncio.to_thread(editor.refine_stroke, op)
            elif not REMBG_AVAILABLE:
                rembg_status.value = ("[ERREUR] rembg non installé — "
                                      "trait appliqué brut")
            else:
                segment = functools.partial(_stroke_segment,
                                            engine == "precis")
                async with _veiled("Retouche du masque…", delay=0):
                    await asyncio.to_thread(editor.refine_stroke, op,
                                            segment)
                    if editor is _mask["editor"]:
                        await asyncio.to_thread(_prewarm_preview)
        except Exception as ex:
            rembg_status.value = f"[ERREUR] pinceau : {ex}"
        finally:
            _mask["busy"] = False
        if editor is _mask["editor"]:
            _rembg_apply_composite()
            _live_tick()
        rembg_status.update()

    def _brush_size(value: int) -> None:
        _mask["brush"] = value
        _mask["sizes"][_mask["tool"] == 3] = value

    def _mask_tool_set(tool: int) -> bool:
        """Outil du masque ; vue masque avec les pinceaux, vue normale
        avec Déplacer. True si la vue a changé (aperçu à refaire)."""
        _mask["tool"] = tool
        ui_helpers.seg_grid_set(mask_tool_btn, tool)
        brush_size_slider.active_color = (RED, RED, GREEN, VIOLET)[tool]
        _mask["brush"] = brush_size_slider.value = _mask["sizes"][tool == 3]
        if not tool:
            _ring_hide()
        if _mask["overlay"] == bool(tool):
            return False
        _set_mask_overlay(bool(tool))
        return True

    def _mask_view_refresh() -> None:
        """Aperçu du détourage refait hors du fil UI (vue changée)."""
        if state["rembg_active"] and state.derived:
            _live_tick()

    def _leave_sel_mode() -> None:
        if not state["sel_mode"]:
            return
        state["sel_mode"]     = False
        state["drag_start"]   = None
        state["drag_current"] = None
        inpaint_btn.content      = "Retouche IA"
        inpaint_btn.icon      = ft.Icons.AUTO_FIX_HIGH
        inpaint_btn.bgcolor   = VIOLET
        _update_sel_canvas()

    def on_mask_tool_change(tool: int) -> None:
        """Déplacer / Ajouter / Soustraire : en mode pinceau, le glissé
        peint au lieu de déplacer l'image."""
        view_changed = _mask_tool_set(tool)
        if tool:
            _bg_pick_cancel()
            _leave_sel_mode()
            image_gesture.visible = True
            image_gesture.mouse_cursor = ft.MouseCursor.PRECISE
            preview_viewer.pan_enabled = False
            page.run_task(preview_viewer.reset)
        elif not state["sel_mode"] and not state["bg_pick_active"]:
            image_gesture.visible = False
            preview_viewer.pan_enabled = True
        page.update()
        if view_changed:
            _mask_view_refresh()

    def _set_mask_overlay(on: bool) -> None:
        _mask["overlay"] = on
        mask_overlay_btn.icon = (ft.Icons.LAYERS if on
                                 else ft.Icons.LAYERS_OUTLINED)
        mask_overlay_btn.icon_color = RED if on else LIGHT_GREY
        mask_overlay_btn.tooltip = "Vue normale" if on else "Voir le masque"

    def on_mask_overlay_toggle(e) -> None:
        _set_mask_overlay(not _mask["overlay"])
        page.update()
        _mask_view_refresh()

    def _mask_can_undo() -> bool:
        editor = _mask["editor"]
        return (editor is not None and editor.has_edits and state.derived
                and _mask["stroke"] is None and not _mask["busy"])

    def on_mask_undo(e) -> None:
        if not _mask_can_undo():
            return
        _mask["editor"].undo()
        state["modified"] = True
        _affine_ok_show()
        _rembg_apply_composite()
        rembg_status.value = "Retouche du masque annulée"
        _render_preview()

    async def on_mask_recalc(e) -> None:
        """GrabCut guidé par les traits Ajouter/Soustraire (≈ 1 s)."""
        editor = _mask_get_editor()
        if editor is None or _mask["busy"]:
            return
        mask_recalc_btn.disabled = True
        page.update()
        try:
            async with _veiled("Recalcul du masque…"):
                done = await asyncio.to_thread(editor.grabcut)
                if done:
                    await asyncio.to_thread(_prewarm_preview)
            if done:
                state["modified"] = True
                _rembg_apply_composite()
                rembg_status.value = ("[OK] Masque recalculé — Ctrl+Z "
                                      "pour annuler")
            else:
                rembg_status.value = ("Rien à recalculer : aucun trait "
                                      "ne contredit le masque")
        except Exception as ex:
            rembg_status.value = f"[ERREUR] recalcul du masque : {ex}"
        finally:
            mask_recalc_btn.disabled = False
            _render_preview()
            page.update()

    def on_rembg_bg_change(e) -> None:
        if not state["rembg_active"]:
            return
        _rembg_apply_composite()
        _render_preview()

    async def _apply_pipette_pick(ix: int, iy: int, tolerance: int) -> None:
        """Version définitive du flood fill pipette (mode Instantané) :
        persiste le masque combiné et laisse la pipette armée pour
        enchaîner un autre clic-glissé (ajoute/retire, cf. pipette_sign_btn)."""
        source = state["rembg_before"] or state["work_img"] or state["orig_img"]
        rembg_status.value = "Détourage instantané…"
        page.update()
        try:
            new_mask = await asyncio.to_thread(
                image_ops.flood_background_mask, source, (ix, iy),
                tolerance=tolerance, max_px=1500)
            # L'aperçu reste affiché pendant le calcul ; s'il est encore
            # en vol, il ne doit plus repasser par-dessus le résultat.
            _pipette.live_gen += 1
            bg_mask = _pipette.commit(new_mask)
            state["rembg_before"] = source
            if bg_mask is not None:
                state["rembg_rgba"]   = image_ops.compose_bg_alpha(source, bg_mask)
                state["rembg_active"] = True
                _rembg_apply_composite()
                state["modified"]      = True
                undo_btn.disabled      = False
                save_btn.disabled      = False
                rembg_apply_btn.content    = "Restaurer le fond"
                rembg_apply_btn.bgcolor = ORANGE
                rembg_status.value = (
                    "[OK] Fond supprimé — glissez pour ajouter/retirer, recliquer pour restaurer")
            else:
                state["work_img"]     = source
                state["rembg_active"] = False
                rembg_apply_btn.content    = "Supprimer le fond"
                rembg_apply_btn.bgcolor = GREY
                rembg_status.value = "Rien à retirer — glissez d'abord pour ajouter une sélection"
            _pipette_tolerance_label.value = f"Tol. {tolerance}"
        except Exception as ex:
            rembg_status.value = f"[ERREUR] détourage : {ex}"
        finally:
            _render_preview()
            page.update()

    async def _pipette_live_preview(ix: int, iy: int, tolerance: int) -> None:
        """Aperçu en direct pendant le glissé — throttlé par le verrou
        `live_busy`, déjà posé par `_pipette.try_start_live()` (appelant,
        synchrone — cf. sa docstring : le poser ici serait trop tard,
        `page.run_task` ne démarre pas la coroutine immédiatement)."""
        my_gen = _pipette.live_gen = _pipette.live_gen + 1
        try:
            source = state["rembg_before"] or state["work_img"] or state["orig_img"]
            new_mask = await asyncio.to_thread(
                image_ops.flood_background_mask, source, (ix, iy),
                tolerance=tolerance, max_px=900)
            if my_gen != _pipette.live_gen:
                return
            combined = _pipette.combine(new_mask)
            if combined is not None:
                state["rembg_rgba"] = image_ops.compose_bg_alpha(source, combined)
                _rembg_apply_composite()
                _render_preview()
                page.update()
        except Exception:
            pass
        finally:
            _pipette.live_busy = False

    async def on_rembg_toggle(e) -> None:
        if state["work_img"] is None or state["working"]:
            return

        # Pipette armée mais aucun pick encore appliqué : rien à
        # restaurer, ce clic annule juste l'armement.
        if state["bg_pick_active"] and not state["rembg_active"]:
            _bg_pick_cancel()
            rembg_status.value = "Pipette désarmée"
            page.update()
            return

        # Restaurer TOUT le masque accumulé d'un coup (pas juste le
        # dernier pick ajouté/retiré).
        if state["rembg_active"]:
            _bg_pick_cancel()
            _mask_reset()
            state["work_img"]     = state["rembg_before"]
            state["rembg_rgba"]   = None
            state["rembg_before"] = None
            state["rembg_active"] = False
            _pipette.reset()
            _sync_pipette_sign_btn()
            rembg_apply_btn.content    = "Supprimer le fond"
            rembg_apply_btn.bgcolor = GREY
            rembg_status.value = "Fond restauré"
            _render_preview()
            page.update()
            return

        if _seg_value(rembg_model_btn) == "gemini":
            if (ia_mask_field.value or "").strip():
                await on_ia_mask(e)
            else:
                await ia_mask_field.focus()
            return

        if _rembg_mode[0] == 2:
            # Mode instantané : arme la pipette, le flood fill part du
            # prochain clic-glissé sur l'image (cf. _on_pan_down/_on_pan_end).
            # Fige la source AVANT le premier glissé : sans ça,
            # `_pipette_live_preview` retomberait sur `state["work_img"]`,
            # que `_rembg_apply_composite()` écrase à chaque aperçu avec
            # le fond déjà peint en blanc — le flood fill repartirait
            # alors d'une image de plus en plus blanchie, s'auto-alimentant
            # en boucle quelle que soit la direction du glissé (retour user).
            _pipette.arm()
            _mask_reset()
            _mask_tool_set(0)
            state["rembg_before"]     = state["work_img"]
            state["bg_pick_active"]   = True
            image_gesture.visible      = True
            await preview_viewer.reset()   # cf. on_inpaint_btn
            preview_viewer.pan_enabled = False
            image_gesture.update()
            preview_viewer.update()
            rembg_status.value = "Cliquez sur le fond et glissez pour ajuster la sensibilité…"
            page.update()
            return

        state["working"]         = True
        rembg_apply_btn.disabled = True
        rembg_progress.value     = None
        rembg_progress.visible   = True
        rembg_status.value       = "Suppression du fond…"
        page.update()

        base = state["work_img"].copy()

        def _do_rembg():
            try:  # DLL CUDA/cuDNN des paquets pip nvidia-* (sinon repli CPU)
                import contextlib, io, onnxruntime
                with contextlib.redirect_stdout(io.StringIO()):  # avertissement torch cu12/cu13 bénin
                    onnxruntime.preload_dlls()
            except Exception:
                pass
            import rembg as _rembg
            # Sélection rapide : u2net (birefnet ne sert qu'à la finition
            # des traits, cf. _stroke_segment).
            model = "u2net_human_seg" if _rembg_human[0] else "u2net"
            cut = _rembg.remove(
                base.convert("RGB"),
                session=image_ops.rembg_session(_rembg_sessions, model))
            # Pixels d'origine sous le masque (rembg noircit le fond) :
            # visibles quand une érosion négative élargit le sujet.
            rgba = base.convert("RGB")
            rgba.putalpha(image_ops.crisp_alpha(rgba, cut.getchannel("A")))
            return rgba

        try:
            async with _veiled("Détourage en cours…"):
                rgba = await asyncio.to_thread(_do_rembg)
                _mask_reset()
                state["rembg_before"] = base
                state["rembg_rgba"] = rgba
                state["rembg_active"] = True
                _rembg_apply_composite()
                # Aperçu préparé sous le voile : affiché dès qu'il se lève.
                await asyncio.to_thread(_prewarm_preview)
            state["modified"]       = True
            undo_btn.disabled       = False
            save_btn.disabled       = False
            rembg_apply_btn.content    = "Restaurer le fond"
            rembg_apply_btn.bgcolor = ORANGE
            rembg_status.value      = "[OK] Fond supprimé"
        except Exception as ex:
            rembg_status.value = f"[ERREUR] {ex}"
        finally:
            state["working"]         = False
            rembg_progress.visible   = False
            rembg_apply_btn.disabled = False
            page.update()
            if state["rembg_active"]:
                _render_preview()

    rembg_apply_btn.on_click = on_rembg_toggle

    async def on_ia_mask(e) -> None:
        """Détourage par description : même masque Gemini (et même
        cache) que l'onglet Masques, repris ensuite aux pinceaux."""
        what = (ia_mask_field.value or "").strip()
        # Détourage déjà en place : on repart de la photo d'avant.
        src = (state["rembg_before"] if state["rembg_active"]
               else state["work_img"])
        if not what or src is None or state["working"]:
            return
        state["working"] = True
        ia_mask_ok.disabled = rembg_apply_btn.disabled = True
        rembg_status.value = ""
        base = src.copy()

        def _do():
            rgb = base.convert("RGB")
            if image_ops.nb3_cached(rgb, what) is None:
                image_ops.nb3_compute(rgb, what)
            alpha = image_ops.mask_array(
                {**image_ops.new_mask("ia"), "prompt": what},
                rgb.width, rgb.height, None, rgb)
            if alpha.max() < 0.5:
                return None
            rgb.putalpha(Image.fromarray(
                (alpha * 255).round().astype("uint8")))
            return rgb

        try:
            async with _veiled("Masque en cours…"):
                rgba = await _gemini_wait(
                    asyncio.to_thread(_do), CONSTANTS.AI_GEMINI_IMAGE_TIMEOUT)
                if rgba is not None:
                    _bg_pick_cancel()
                    _mask_reset()
                    state["rembg_before"] = base
                    state["rembg_rgba"] = rgba
                    state["rembg_active"] = True
                    _rembg_apply_composite()
                    await asyncio.to_thread(_prewarm_preview)
            if rgba is None:
                rembg_status.value = f"Rien trouvé pour « {what} »"
            else:
                state["modified"] = True
                undo_btn.disabled = save_btn.disabled = False
                rembg_apply_btn.content = "Restaurer le fond"
                rembg_apply_btn.bgcolor = ORANGE
                rembg_status.value = "[OK] Masque appliqué"
        except asyncio.CancelledError:
            rembg_status.value = "Masque annulé"
        except asyncio.TimeoutError:
            rembg_status.value = "[ERREUR] Gemini n'a pas répondu."
        except Exception as ex:
            rembg_status.value = f"[ERREUR] {ex}"
        finally:
            _gemini_wait_done()
            state["working"] = False
            ia_mask_ok.disabled = rembg_apply_btn.disabled = False
            _render_preview()
            page.update()

    # Validation explicite : jamais d'appel payant à la perte du focus.
    ia_mask_field = ft.TextField(
        hint_text="la robe, le ciel, les cheveux…", dense=True, expand=True,
        on_submit=lambda e: page.run_task(on_ia_mask, e))
    ia_mask_ok = ft.Button(
        "Valider", icon=ft.Icons.AUTO_AWESOME, bgcolor=BLUE, color=DARK,
        on_click=lambda e: page.run_task(on_ia_mask, e))
    ia_mask_row = ft.Row([ia_mask_field, ia_mask_ok], spacing=6,
                         visible=not REMBG_AVAILABLE)

    # ── Câblage des événements ───────────────────────────────────────────────
    send_btn.on_click      = on_send_gemini
    undo_btn.on_click      = on_undo
    save_btn.on_click      = on_save
    open_btn.on_click      = on_open
    prompt_field.on_change = on_prompt_change
    prev_btn.on_click      = on_prev
    next_btn.on_click      = on_next

    # ── Bouton Retouche IA (remplace mode_btn) ───────────────────────────────
    inpaint_btn = ft.Button(
        "Retouche IA",
        icon=ft.Icons.AUTO_FIX_HIGH,
        bgcolor=VIOLET,
        color=DARK,
        disabled=True,
        tooltip="Activer la sélection — glisser pour définir la zone à retoucher",
    )

    # ── Bouton Ignorer / Suivant ─────────────────────────────────────────────
    ignore_btn = ft.Button(
        "Ignorer / Suivant",
        icon=ft.Icons.SKIP_NEXT,
        bgcolor=GREY,
        color=WHITE,
        tooltip="Ignorer cette image et passer à la suivante",
    )

    async def on_ignore(_) -> None:
        next_index = state["index"] + 1
        if next_index < len(all_images):
            await _load_image(next_index)
        else:
            await page.window.close()

    ignore_btn.on_click = on_ignore

    # ── Gesture detector (rubber band, à l'intérieur de l'InteractiveViewer) ──
    image_gesture = ft.GestureDetector()
    image_gesture.content               = ft.Container(expand=True)
    image_gesture.on_pan_down           = _on_pan_down     # pipette (mode Instantané) — position immédiate
    image_gesture.on_pan_start          = _on_pan_start
    image_gesture.on_pan_update         = _on_pan_update
    image_gesture.on_pan_end            = _on_pan_end
    image_gesture.on_pan_cancel         = _on_pan_cancel
    image_gesture.on_tap_up             = _on_tap_click
    image_gesture.on_secondary_tap_down = _on_gesture_secondary_tap
    image_gesture.mouse_cursor          = ft.MouseCursor.PRECISE
    image_gesture.visible               = False
    # Anneau du pinceau.
    image_gesture.on_hover = lambda e: (
        _ring_move(float(e.local_position.x), float(e.local_position.y))
        if _mask["tool"] else None)
    image_gesture.on_exit = lambda e: _ring_hide()
    image_gesture.hover_interval = 20

    _vw, _vh = state["view_size"]
    # Voile de chargement (> 300 ms) sur l'aperçu, cf. _load_image_path.
    load_veil = ui_helpers.busy_veil("Chargement de l'image…", BLUE)

    @contextlib.asynccontextmanager
    async def _veiled(message, delay=0.5):
        """Voile sur l'aperçu pendant un traitement long (IA, DeJPG,
        détourage), texte adapté puis remis à « Chargement »."""
        load_veil.content.controls[1].value = message
        try:
            async with ui_helpers.slow_veil(page, load_veil, delay=delay):
                yield
        finally:
            load_veil.content.controls[1].value = "Chargement de l'image…"

    inner_container = ft.Container(
        content=ft.Stack([preview_img, sel_canvas, brush_ring,
                          image_gesture, busy_ring_wrap]),
        width=_vw,
        height=_vh,
        bgcolor=DARK,  # même fond que les autres onglets (retour user)
    )

    preview_viewer = ft.InteractiveViewer(
        content=inner_container,
        pan_enabled=True,
        scale_enabled=True,
        min_scale=0.1,
        max_scale=10.0,
    )

    async def on_inpaint_btn(_) -> None:
        state["sel_mode"] = not state["sel_mode"]
        if state["sel_mode"]:
            if _mask_tool_set(0):
                _mask_view_refresh()
            mask_tool_btn.update()
            inpaint_btn.content           = "Annuler sélection"
            inpaint_btn.icon           = ft.Icons.CROP_FREE
            inpaint_btn.bgcolor        = BLUE
            image_gesture.visible      = True
            # Le pan reste verrouillé tant que dure la sélection (pour ne
            # pas confondre glisser-pour-zoomer et glisser-pour-sélec-
            # tionner) — sans ce reset, un zoom/déplacement laissé actif
            # rendait des zones de l'image (ex. un coin) inaccessibles
            # pendant tout le temps du verrouillage (retour user : bord
            # de l'image jamais atteignable pour sélectionner/supprimer
            # ce qui s'y trouvait).
            await preview_viewer.reset()
            preview_viewer.pan_enabled = False
        else:
            inpaint_btn.content           = "Retouche IA"
            inpaint_btn.icon           = ft.Icons.AUTO_FIX_HIGH
            inpaint_btn.bgcolor        = VIOLET
            image_gesture.visible      = False
            preview_viewer.pan_enabled = True
            state["drag_start"]        = None
            state["drag_current"]      = None
            _update_sel_canvas()
        inpaint_btn.update()
        image_gesture.update()
        preview_viewer.update()

    inpaint_btn.on_click = on_inpaint_btn

    # ── Dialog inpainting ────────────────────────────────────────────────────
    def _cancel_inpaint_dialog(e=None) -> None:
        """Ferme le dialogue sans redessiner ni envoyer — retour user :
        coincé sans savoir comment fermer/annuler pendant que le dialogue
        (modal) empêchait tout, y compris cliquer sur le bouton Fermer de
        la fenêtre."""
        inpaint_dialog.open        = False
        state["selection"]         = None
        state["selection_mask"]    = None
        state["sel_mode"]          = False
        image_gesture.visible      = False
        preview_viewer.pan_enabled = True
        sel_info.value = "Sélection annulée — clic pour un objet, glisser pour une zone"
        send_btn.disabled = True
        _render_preview()

    def _reopen_selection() -> None:
        inpaint_dialog.open        = False
        state["sel_mode"]          = True
        state["selection"]         = None
        state["selection_mask"]    = None
        state["drag_start"]        = None
        state["drag_current"]      = None
        inpaint_btn.content           = "Annuler sélection"
        inpaint_btn.icon           = ft.Icons.CROP_FREE
        inpaint_btn.bgcolor        = BLUE
        image_gesture.visible      = True
        page.run_task(preview_viewer.reset)   # cf. on_inpaint_btn
        preview_viewer.pan_enabled = False
        _render_preview()

    inpaint_dialog = ft.AlertDialog(
        modal=True,
        title=ft.Text("Retouche IA"),
        content=ft.Column(
            [sel_info, dilate_row, prompt_aids, prompt_field,
             ft.Row([retouch_model_dropdown, retouch_quality_dropdown],
                    spacing=8),
             progress_bar],
            tight=True,
            spacing=10,
            width=420,
        ),
        actions=[
            _dlg_btn(
                "Annuler", "cancel",
                on_click=_cancel_inpaint_dialog,
            ),
            _dlg_btn(
                "Redessiner", "cancel",
                on_click=lambda e: _reopen_selection(),
            ),
            send_btn,
        ],
        actions_alignment=ft.MainAxisAlignment.END,
    )
    page.overlay.append(inpaint_dialog)

    # ── Mise en page ─────────────────────────────────────────────────────────
    # Intégré : même colonne droite que les autres onglets de Retouche
    # photo (page.panel_w = largeur totale, padding compris).
    _PANEL_W = (page.panel_w - 2 * CONSTANTS.SPACE_MD if embedded
                else 316)
    def _zone(title, color, controls):
        # Zone à liseré coloré + titre, comme les sections de Retouche
        # photo ; boutons étirés sur toute la largeur.
        return ft.Container(
            content=ft.Column(
                [ft.Text(title.upper(), size=CONSTANTS.TEXT_SM - 2,
                         color=color, weight=ft.FontWeight.W_600)]
                + controls,
                spacing=8,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
            border=ft.Border(left=ft.BorderSide(3, color)),
            padding=ft.Padding(CONSTANTS.SPACE_SM, CONSTANTS.SPACE_XS,
                               0, CONSTANTS.SPACE_XS))

    for _row_btn in (topaz_wonder_btn, topaz_wonder_x2_btn,
                     topaz_wonder_x4_btn):
        _row_btn.expand = True
    topaz_wonder_btn.expand = 2

    left_panel = ft.Column(
        [
            _zone("Amélioration", YELLOW, [
                run_model_btn,
                ft.Divider(height=1, color=GREY),
                # Topaz masqué (demande user) : prompt global à la place.
                global_prompt_field,
                global_btn,
                enhance_progress_bar,
                enhance_status,
            ]),
            _zone("Retouche", VIOLET, [
                inpaint_btn,
                expand_btn,
                expand_progress,
                feather_row,
                expand_feather_row,
                undo_btn,
            ]),
            _zone("Suppression de fond", BLUE, [
                rembg_dropdown,
                rembg_apply_btn,
                rembg_model_btn,
                ia_mask_row,
                ft.Row([ft.Text("Ér.", size=11, color=LIGHT_GREY),
                        rembg_erosion_track], spacing=2,
                       vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Row([ft.Text("Ad.", size=11, color=LIGHT_GREY),
                        rembg_feather_slider], spacing=2,
                       vertical_alignment=ft.CrossAxisAlignment.CENTER),
                mask_tool_btn,
                affine_ok_btn,
                ft.Row([ft.Text("Taille", size=11, color=LIGHT_GREY),
                        brush_size_slider], spacing=2,
                       vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ft.Row([mask_overlay_btn, mask_undo_btn, mask_recalc_btn],
                       spacing=4,
                       vertical_alignment=ft.CrossAxisAlignment.CENTER),
                rembg_progress,
                rembg_status,
            ]),
            ft.Divider(height=1, color=GREY),
            save_btn,
            # Au-dessus du statut : c'est là que défile le compteur
            # « Envoi à Gemini… (12s) », donc là qu'on cherche la sortie.
            cancel_gemini_btn,
            status_text,
        ],
        width=_PANEL_W,
        spacing=CONSTANTS.SPACE_MD,
        scroll=ft.ScrollMode.AUTO,
        expand=embedded,  # défile au-dessus du « Valider » épinglé
        horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
    )

    # Avant / Après : maintenir pour voir l'original (comme dans
    # Retouche photo, retour user).
    _orig_b64 = {"src": None, "b64": None}

    def _show_original(show):
        def handler(e):
            if (state["orig_img"] is None
                    or state.peek("work_img") is None):
                return
            compare_icon.color = BLUE if show else WHITE
            if show:
                if _orig_b64["src"] is not state["orig_img"]:
                    flat, _ = _flatten_reduced(state["orig_img"])
                    _orig_b64.update(
                        src=state["orig_img"], b64=image_to_b64(
                            image_ops.compensate_for_display(flat)))
                preview_img.src = f"data:image/jpeg;base64,{_orig_b64['b64']}"
                page.update()
            else:
                _render_preview()
                page.update()
        return handler

    compare_icon = ft.Icon(ft.Icons.COMPARE, color=WHITE,
                           size=CONSTANTS.ICON_SM)
    compare_btn = ft.GestureDetector(
        content=ft.Container(
            compare_icon, padding=CONSTANTS.SPACE_SM, border_radius=8,
            bgcolor=ft.Colors.with_opacity(0.6, DARK),
            tooltip="Avant / Après"),
        mouse_cursor=ft.MouseCursor.CLICK,
        on_tap_down=_show_original(True), on_tap_up=_show_original(False),
        on_tap_cancel=_show_original(False),
        left=CONSTANTS.SPACE_SM, bottom=CONSTANTS.SPACE_SM)

    center_panel = ft.Column(
        [
            ft.Container(
                content=ft.Stack(
                    [preview_placeholder, preview_viewer, compare_btn,
                     load_veil],
                    expand=True,
                ),
                expand=True,
                border_radius=8,
                # Même fond que l'aperçu des Réglages : le bouton Avant /
                # Après y tombe dans le cadre foncé (retour user).
                bgcolor=DARK,
                clip_behavior=ft.ClipBehavior.HARD_EDGE,
            ),
        ],
        expand=True,
        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
        spacing=0,
    )

    # ── Dialog de confirmation de fermeture ──────────────────────────────────

    async def _force_close() -> None:
        page.window.visible = False
        page.update()
        try:
            await page.window.destroy()
        except RuntimeError:
            # ponytail: masquer la fenêtre ferme déjà la session Flet ;
            # destroy() arrive parfois après coup sur une session fermée.
            pass

    async def _dialog_save() -> None:
        close_dialog.open = False
        page.update()
        if await _save_current():
            await _force_close()

    close_dialog = ft.AlertDialog(
        modal=True,
        title=ft.Text("Modifications non enregistrées"),
        content=ft.Text(
            "L'image a été modifiée mais n'a pas été enregistrée.\n"
            "Que souhaitez-vous faire ?"
        ),
        actions=[
            _dlg_btn(
                "Enregistrer",
                on_click=lambda e: page.run_task(_dialog_save),
            ),
            _dlg_btn(
                "Quitter sans enregistrer", "danger",
                on_click=lambda e: page.run_task(_force_close),
            ),
        ],
        actions_alignment=ft.MainAxisAlignment.END,
    )
    page.overlay.append(close_dialog)

    async def on_close_btn(e) -> None:
        if state["modified"]:
            close_dialog.open = True
            page.update()
        else:
            await _force_close()

    title_bar = ft.WindowDragArea(
        ft.Row(
            [
                ft.Container(
                    ft.Text(
                        f"Retouche IA par sélection  v{CONSTANTS.APP_VERSION}",
                        size=13,
                        color=LIGHT_GREY,
                        expand=True,
                    ),
                    bgcolor=BG_UI,
                    padding=10,
                    expand=True,
                ),
                ft.IconButton(
                    icon=ft.Icons.CLOSE,
                    icon_color=LIGHT_GREY,
                    tooltip="Fermer",
                    on_click=on_close_btn,
                    style=ft.ButtonStyle(
                        overlay_color=ft.Colors.with_opacity(0.15, RED),
                    ),
                ),
            ],
        )
    )

    if embedded:
        page.side.content = ft.Column(
            [left_panel, page.footer], spacing=CONSTANTS.SPACE_MD,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
    page.add(
        ft.Column(
            [
                *([] if embedded else [title_bar]),
                ft.Row(
                    [
                        # Colonne d'outils à droite, comme les réglages
                        # de Retouche photo (retour user).
                        center_panel,
                        # Intégré : la colonne va dans page.side, pleine
                        # hauteur à côté des miniatures de l'hôte.
                        *([] if embedded else [
                            ft.Container(width=12),
                            ft.Container(content=left_panel,
                                         padding=CONSTANTS.SPACE_MD,
                                         bgcolor=DARK)]),
                    ],
                    expand=True,
                    vertical_alignment=ft.CrossAxisAlignment.STRETCH,
                ),
            ],
            expand=True,
            spacing=0,
        )
    )

    # ── Raccourcis clavier ───────────────────────────────────────────────────
    # Le docstring du module annonçait « Annulez (Ctrl+Z) » depuis le début
    # alors qu'aucun gestionnaire clavier n'existait. Cet outil tourne sur le
    # poste équipé d'un clavier (la borne tactile, elle, fait tourner
    # Recadrage manuel), donc les raccourcis y ont tout leur sens.
    def on_key(event: ft.KeyboardEvent) -> None:
        # meta = Cmd sur macOS, ctrl ailleurs : on accepte les deux plutôt
        # que de tester la plateforme, un Ctrl+Z sur Mac restant naturel
        # pour qui vient de Windows.
        mod = event.meta or event.ctrl
        if mod and event.key == "Z":
            if _mask_can_undo():
                on_mask_undo(None)
                page.update()
            elif not undo_btn.disabled:
                on_undo(None)
                page.update()
        elif mod and event.key == "S":
            if not save_btn.disabled and not embedded:
                page.run_task(on_save, None)
        elif event.key == "Escape":
            # Priorité à l'abandon d'un envoi en cours : c'est le geste le
            # plus urgent quand on attend Gemini depuis une minute.
            if state.get("gemini_task") is not None:
                on_cancel_gemini(None)
            elif state["selection"] is not None:
                on_clear_selection(None)
                page.update()

    page.on_keyboard_event = on_key

    # ── Resize ───────────────────────────────────────────────────────────────

    _TITLEBAR_H = 0 if embedded else 32
    # left_panel (width=290) + son padding gauche/droite (12+12) + le
    # séparateur ft.Container(width=12) entre les deux colonnes = 326, PAS
    # 340 comme avant. Cet écart de 14px faisait sous-dimensionner
    # `inner_container` par rapport à l'espace réellement disponible dans
    # `center_panel` -> InteractiveViewer recentrait le contenu dans un
    # viewport plus large que ce que cette fonction croyait, décalant la
    # sélection (rubber band) par rapport à l'image sous-jacente (retour
    # user). Si les largeurs de left_panel/padding/séparateur changent,
    # cette constante doit suivre.
    _LEFT_CHROME_W = _PANEL_W + 2 * CONSTANTS.SPACE_MD + 12

    def _on_page_resize(e=None) -> None:
        w = int(getattr(e, "width",  None) or page.width  or 1200)
        h = int(getattr(e, "height", None) or page.height or 800)
        vw = max(640, w - _LEFT_CHROME_W)
        vh = max(480, h - _TITLEBAR_H - 60)
        state["view_size"] = (vw, vh)
        inner_container.width  = vw
        inner_container.height = vh
        if state["orig_img"] is not None:
            _render_preview()
        else:
            inner_container.update()

    page.on_resized = _on_page_resize

    # ── Démarrage ────────────────────────────────────────────────────────────

    async def _startup() -> None:
        # Décodage de la première image lancé TOUT DE SUITE, en parallèle
        # de l'attente de maximisation (jusqu'à ~4,5 s) : la photo
        # s'affiche dès que la fenêtre est prête au lieu d'attendre la fin
        # de la boucle pour commencer à décoder (retour user).
        decode_task = None
        if all_images:
            decode_task = asyncio.create_task(
                asyncio.to_thread(_decode_image, all_images[_start]))
        if not embedded:
            pre_w = page.window.width or 0
            page.window.maximized = True
            page.update()
            for _ in range(40):
                await asyncio.sleep(0.1)
                if (page.window.width or 0) != pre_w:
                    break
            await asyncio.sleep(0.5)
        _on_page_resize()
        if all_images:
            pre_decoded = None
            try:
                pre_decoded = await decode_task
            except Exception:
                pass   # _load_image retentera le décodage et affichera l'erreur
            await _load_image(_start, pre_decoded=pre_decoded)
        else:
            status_text.value = f"Aucune image dans : {source_folder}"
            page.update()

    # Photo affichée dans l'onglet Réglages de Retouche photo : ouverte
    # au démarrage puis à chaque retour sur l'onglet IA.
    names = [os.path.basename(p) for p in all_images]
    start_name = getattr(page, "start_file", None)
    _start = names.index(start_name) if start_name in names else 0

    if embedded:
        def _show_file(name, force=False):
            if name in names and (force or names.index(name) != state["index"]):
                page.run_task(_load_image, names.index(name))
        page.show_file = _show_file

    page.run_task(_startup)
