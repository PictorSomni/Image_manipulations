# -*- coding: utf-8 -*-
"""
Recadrage manuel.pyw — Outil de recadrage photo interactif (Flet / PIL)
================================================================

Application de bureau multi-plateforme permettant de recadrer des photos
en lot selon des formats d'impression standards (tirages argentiques, photos
d'identité, etc.).

Fonctionnalités principales
----------------------------
* Recadrage interactif par glisser-déposer, zoom molette et pinch-to-zoom.
* Rotation fine (−15° … +15°) avec rendu aperçu en temps réel.
* Mode « Fit-in » : l'image entière tient dans le format (bords blancs).
* Noir & blanc, exposition, contraste, saturation, ombres, hautes lumières.
* Mise en page automatique : 2-en-1, ID ×2 / ×4, Polaroid, border 13x15,
  border 20x24, border 13x10.
* Formats multiples par image (plusieurs cadrages distincts sauvegardés
  en un seul clic via la liste « Formats multiples »).
* Mode batch interactif : toutes les images d'un dossier sont proposées
  l'une après l'autre ; l'opérateur valide ou ignore chaque photo.
* Export JPEG 300 dpi, espace colorimétrique sRGB avec profil ICC embarqué.

Dépendances
-----------
* flet    — interface graphique (widgets, événements, rendu)
* Pillow  — traitement d'image (recadrage, filtres, conversion couleur)
* numpy   — calculs LUT rapides (courbes ombres, hautes lumières, exposition)

Variables d'environnement reconnues
------------------------------------
FOLDER_PATH      : dossier source des images (défaut : répertoire courant)
SELECTED_FILES   : liste de noms de fichiers séparés par « | » à traiter
                   en priorité dans le dossier source

Raccourcis clavier
------------------
Entrée              : valider et passer à l'image suivante
Backspace / Suppr    : basculer l'orientation portrait / paysage
Espace              : ignorer l'image courante et passer à la suivante
Tab                 : basculer le mode de défilement de la souris entre zoom et rotation
+  /  =             : zoom avant
-                   : zoom arrière
0                   : réinitialiser le zoom à 1×
"""


# ==============================================================================
# TABLE DES MATIÈRES — Recadrage manuel.pyw
# ==============================================================================
# 1. IMPORTS & CONFIGURATION ...................................... ~L 70
# 2. COULEURS ..................................................... ~L 100
# 3. CONSTANTES DE LAYOUT ......................................... ~L 115
# 4. FONCTIONS UTILITAIRES (mm→px, sRGB, érosion alpha) ........... ~L 125
# 5. CLASSE VerticalSlider ......................................... ~L 235
# 6. CLASSE PhotoCropper ........................................... ~L 405
#    6.1  __init__  — Initialisation de l'état ..................... ~L 430
#    6.2  Statut inline ............................................ ~L 880
#    6.3  Canvas & transformations ................................. ~L 925
#    6.4  Chargement des images .................................... ~L 1090
#    6.5  Traitement par lot ....................................... ~L 1300
#    6.6  Calcul du recadrage ...................................... ~L 1390
#    6.7  Mode Fit-in .............................................. ~L 1670
#    6.8  Construction des planches (2-en-1, ID×4, Polaroid) ....... ~L 1730
#    6.9  Amélioration & ajustements (couleurs, N&B, rembg) ........ ~L 1870
#    6.10 Rendu (histogramme, aperçu) .............................. ~L 2080
#    6.11 Gestionnaires de gestes (scroll, zoom, rotation) ......... ~L 2275
#    6.12 Réinitialisations & sliders .............................. ~L 2400
#    6.13 Format & orientation ..................................... ~L 3190
#    6.14 Formats multiples & exemplaires .......................... ~L 3410
#    6.15 Actions : validation & export ............................ ~L 3560
#    6.16 Ignorer une image ........................................ ~L 3995
# 7. INTERFACE PRINCIPALE main() .................................. ~L 4080
# ==============================================================================

#############################################################
#                          IMPORTS                          #
#############################################################
import flet as ft
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import CONSTANTS
import ui_helpers
import image_ops
import shutil
import platform
import queue
import re
import threading
import time
import traceback
import types
import datetime
from PIL import Image, ImageOps, ImageFilter, ImageEnhance, ImageCms, ImageDraw
import asyncio
import contextlib
import functools
import math
import io
import base64
import numpy as np
import importlib.util
from concurrent.futures import ThreadPoolExecutor

os.environ.setdefault("ORT_LOGGING_LEVEL", "3")  # Supprimer les avertissements de performance d'onnxruntime
# Photo décodée pendant l'ouverture de la fenêtre : {chemin: Future}.
_first_load = {}
REMBG_AVAILABLE = importlib.util.find_spec("rembg") is not None

# ===================== Configuration ===================== #
MAX_CANVAS_SIZE = 1200  # Taille max du canvas
CONTROLS_WIDTH = 270    # Largeur de la colonne de contrôles
DPI = CONSTANTS.DPI  # Résolution d'export
# Plancher (px, côté le plus long) de la prévisualisation ; la taille
# effective est calculée par PhotoCropper._preview_max_px.
PREVIEW_MAX_PIXELS = CONSTANTS.PREVIEW_MAX_PIXELS
STATUS_INFO_SECONDS = 3   # Affichage d'un message de statut courant
STATUS_ERROR_SECONDS = 8  # …et d'une erreur, à lire sans se presser
# Même fichier que Hub.pyw:_terminal_log_path (trace unique et
# chronologique, que l'outil soit lancé depuis Hub ou seul) — les
# messages de statut affichés ici disparaissent après quelques
# secondes (STATUS_INFO_SECONDS/STATUS_ERROR_SECONDS), sans persister
# nulle part sinon (retour user : besoin de relire un diagnostic après
# coup, pas juste pendant qu'il clignote à l'écran).
_TERMINAL_LOG_PATH = CONSTANTS.state_file(".hub_terminal.log")
ID_X4_10x20_PHOTOS_BOTTOM = CONSTANTS.ID_X4_10x20_PHOTOS_BOTTOM  # True = photos moitié basse, False = photos moitié haute
_IS_MAC = platform.system() == "Darwin"   # Raccourcis clavier spécifiques macOS
CANVAS_CHROME_WIDTH = 160  # Sliders latéraux + espacements autour du canevas

# Formats d'impression (largeur_mm, hauteur_mm) - en portrait
FORMATS = CONSTANTS.FORMATS
_CUSTOM_KEY = "Personnalisé"
# Onglet de Retouche photo : recadrage libre aux dimensions d'origine
# (ratio de l'image, aucun rééchantillonnage) — retour user.
_REAL_KEY = "Taille réelle"
# Ratios cinéma (onglet de Retouche photo seulement), en portrait comme
# FORMATS ; le nom de fichier prend alors les pixels (pas de « : »).
CINE_FORMATS = {"16:9": (90, 160), "1,85:1": (100, 185),
                "2:1": (100, 200), "2,35:1": (100, 235),
                "2,39:1": (100, 239), "2,76:1": (100, 276)}

# ===================== COULEURS ===================== #
DARK         = CONSTANTS.COLOR_DARK
BG           = CONSTANTS.COLOR_BACKGROUND
GREY         = CONSTANTS.COLOR_GREY
LIGHT_GREY   = CONSTANTS.COLOR_LIGHT_GREY
BLUE         = CONSTANTS.COLOR_BLUE
BLUE_LIGHT   = CONSTANTS.COLOR_BLUE_LIGHT
BLUE_DARK    = CONSTANTS.COLOR_BLUE_DARK
VIOLET       = CONSTANTS.COLOR_VIOLET
PINK         = CONSTANTS.COLOR_PINK
GREEN        = CONSTANTS.COLOR_GREEN
YELLOW_GREEN = CONSTANTS.COLOR_YELLOW_GREEN
MINT         = CONSTANTS.COLOR_MINT
YELLOW       = CONSTANTS.COLOR_YELLOW
HOVER_YELLOW = CONSTANTS.COLOR_HOVER_YELLOW
ORANGE       = CONSTANTS.COLOR_ORANGE
RED          = CONSTANTS.COLOR_RED
WHITE        = CONSTANTS.COLOR_WHITE



# ===================== Layout ===================== #
LEFT_COL_WIDTH   = 258   # Largeur de la colonne de gauche (réglages sliders)
_vcenter = ft.CrossAxisAlignment.CENTER  # rangées du panneau FOND IA


def _framed(seg):
    """Bouton segmenté pleine largeur, encadré : un seul bloc à choix
    exclusif (retour user)."""
    seg.width = None
    seg.expand = True
    return ft.Container(ft.Row([seg]), padding=3, border_radius=10,
                        border=ft.Border.all(1, LIGHT_GREY))
RIGHT_COL_WIDTH  = 250   # Largeur de la colonne de droite (formats + histogramme + boutons)

# Hauteur des blocs incompressibles de la colonne droite, hors liste des
# formats : sélecteur Résolution/Ratio (~36), panneau Taille manuelle (~164),
# les 5 interrupteurs de mise en page (~208), les 3 boutons d'action
# (3 x FORMAT_BUTTON_HEIGHT = 144), séparateurs et espacements (~110). Sert à
# calculer la place qui reste pour la liste des formats (cf.
# _fit_right_column) — une estimation volontairement généreuse : mieux vaut
# une liste un peu courte qu'une colonne qui déborde.
RIGHT_COL_FIXED_HEIGHT = 664
HISTOGRAM_HEIGHT = 85    # Hauteur de l'histogramme en pixels


# Géométrie/couleur/sRGB/érosion alpha : logique partagée avec Hub.pyw,
# extraite dans image_ops.py pour ne plus être dupliquée entre les deux
# apps (voir docs/HUB_SPEC.md §14).
mm_to_pixels = image_ops.mm_to_pixels
convert_to_srgb = image_ops.convert_to_srgb
_SRGB_ICC = image_ops._SRGB_ICC



# ================================================================ #
#                     SLIDER VERTICAL CUSTOM                       #
# ================================================================ #

class _VertSliderEvent:
    """Événement simulé pour compatibilité avec les callbacks (e.control.value / label / update)."""
    def __init__(self, control):
        self.control = control


class VerticalSlider:
    """
    Slider vertical personnalisé basé sur GestureDetector.

    Expose la même interface que ft.Slider (value, label, max, update())
    utilisée par le code PhotoCropper, avec une détection de gestes
    verticale correcte sur toute la hauteur du contrôle.

    Le bas correspond au minimum et le haut au maximum.
    Double-tap → callback on_double_tap (ex : reset).
    """

    _TRACK_W = 4
    _THUMB_D = 30
    _COL_W   = 44
    _LBL_OFFSET = 10  # espace entre le bord droit du thumb et le label

    def __init__(self, *, min_val, max_val, initial_val,
                 on_change=None, on_change_end=None, on_double_tap=None,
                 active_color=ft.Colors.BLUE, track_height=500):
        self._min      = float(min_val)
        self._max      = float(max_val)
        self._value    = float(initial_val)
        self._on_change     = on_change
        self._on_change_end = on_change_end
        self._on_dbl_tap    = on_double_tap
        self._color    = active_color
        self._h        = track_height
        self.label     = ""

        cx = (self._COL_W - self._TRACK_W) // 2  # centre horizontal de la piste

        self._bg_track = ft.Container(
            width=self._TRACK_W, height=track_height,
            bgcolor=ft.Colors.with_opacity(0.30, active_color),
            border_radius=self._TRACK_W,
            left=cx, top=0,
        )
        self._fg_track = ft.Container(
            width=self._TRACK_W, height=0,
            bgcolor=active_color,
            border_radius=self._TRACK_W,
            left=cx, top=track_height,
        )
        self._thumb = ft.Container(
            width=self._THUMB_D, height=self._THUMB_D,
            border_radius=self._THUMB_D // 2,
            bgcolor=active_color,
            left=(self._COL_W - self._THUMB_D) // 2,
            top=0,
        )
        self._lbl = ft.Text(
            "", size=11, color=active_color,
            weight=ft.FontWeight.BOLD,
            left=self._COL_W + self._LBL_OFFSET, top=0,
        )

        self._gesture = ft.GestureDetector(
            content=ft.Container(
                width=self._COL_W, height=track_height,
                bgcolor=ft.Colors.TRANSPARENT,
            ),
            on_pan_start=self._pan_start,
            on_pan_update=self._pan_update,
            on_pan_end=self._pan_end,
            on_double_tap=self._dbl_tap,
        )

        self.control = ft.Stack(
            controls=[self._bg_track, self._fg_track, self._thumb, self._lbl, self._gesture],
            width=self._COL_W,  # label déborde via clip_behavior=NONE sans occuper d'espace layout
            height=track_height,
            clip_behavior=ft.ClipBehavior.NONE,
        )
        self._refresh()

    # ── Propriétés (interface ft.Slider) ────────────────────────────────

    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, v):
        self._value = float(v)
        self._refresh()

    @property
    def max(self):
        return self._max

    def update(self):
        """Synchronise le visuel avec l'état courant (appelé par les callbacks)."""
        self._refresh()
        self._thumb.update()
        self._fg_track.update()
        self._lbl.update()

    # ── Visuel ──────────────────────────────────────────────────────────

    def _val_to_top(self, v):
        """Convertit une valeur en position Y du centre du curseur (0=haut=max)."""
        ratio = (v - self._min) / (self._max - self._min)
        return int(self._h * (1.0 - ratio))

    def _top_to_val(self, top):
        ratio = 1.0 - top / self._h
        return max(self._min, min(self._max, self._min + ratio * (self._max - self._min)))

    def _refresh(self):
        center_y  = self._val_to_top(self._value)
        thumb_top = max(0, min(self._h - self._THUMB_D, center_y - self._THUMB_D // 2))
        self._thumb.top = thumb_top
        self._fg_track.top    = center_y
        self._fg_track.height = max(0, self._h - center_y)
        self._lbl.top   = max(0, thumb_top - 6)
        self._lbl.value = self.label

    def _update_thumb(self):
        """Mise à jour rapide pendant le glissement (sans update() du Stack)."""
        center_y  = self._val_to_top(self._value)
        thumb_top = max(0, min(self._h - self._THUMB_D, center_y - self._THUMB_D // 2))
        self._thumb.top = thumb_top
        self._fg_track.top    = center_y
        self._fg_track.height = max(0, self._h - center_y)
        self._thumb.update()
        self._fg_track.update()

    # ── Gestes ──────────────────────────────────────────────────────────
    # Flet 0.85 : DragUpdateEvent expose e.local_delta.y (pas e.local_y).
    # On accumule directement les deltas sur self._value.

    def _pan_start(self, e):
        pass  # rien à faire — on accumule les deltas dans _pan_update

    def _pan_update(self, e):
        dy = e.local_delta.y
        delta = -(dy / self._h) * (self._max - self._min)
        self._value = max(self._min, min(self._max, self._value + delta))
        self._update_thumb()
        if self._on_change:
            self._on_change(_VertSliderEvent(self))

    def _pan_end(self, e):
        if self._on_change_end:
            self._on_change_end(_VertSliderEvent(self))

    def _dbl_tap(self, e):
        if self._on_dbl_tap:
            self._on_dbl_tap(e)

    # ── Redimensionnement ────────────────────────────────────────────────

    def resize(self, new_height):
        """Met à jour la hauteur du slider (appelé lors du redimensionnement de la fenêtre)."""
        self._h = new_height
        self._bg_track.height          = new_height
        self._gesture.content.height   = new_height
        self.control.height            = new_height
        self._refresh()
        self.control.update()


#############################################################
#                         CONTENT                           #
#############################################################
class PhotoCropper:
    """
    Logique principale de l'application de recadrage photo.

    Cette classe centralise l'état de l'application, la construction des
    widgets Flet et toutes les méthodes de traitement d'image. Elle reçoit
    la `page` Flet fournie par le runtime et construit elle-même tous les
    contrôles (sliders, switches, boutons, canvas) qui sont ensuite montés
    dans la mise en page de la fonction `main`.

    Organisation interne
    --------------------
    État du batch
        image_paths, current_index, batch_mode, source_folder
    Configuration du canevas
        current_format, canvas_is_portrait, canvas_w, canvas_h
    Transformation interactive
        scale, offset_x, offset_y, base_scale, rotation
    Filtres actifs
        is_bw, is_sharpen, fit_in, contrast, saturation, exposure,
        shadows, highlights, enhance_toggle
    Mise en page / planches
        border_polaroid,
        border_id2, border_id4, copies_count, extra_formats
    Cache prévisualisation
        _preview_tmp_dir, _preview_counter, _prev_preview_path
    """

    def __init__(self, page: ft.Page):
        """
        Initialise l'application et construit tous les widgets Flet.

        La méthode réalise dans l'ordre :
          1. Création du répertoire de cache pour les prévisualisations
             temporaires (`.preview_cache`) et nettoyage des éventuels
             résidus d'une session précédente.
          2. Initialisation de toutes les variables d'état (voir attributs
             listés dans la docstring de la classe).
          3. Instanciation de chaque widget Flet (sliders, switches, boutons,
             GestureDetector, Stack, Container canvas).

          Les widgets ne sont PAS ajoutés à la page ici ; c'est la fonction
          `main` qui les monte dans la mise en page finale.

        Parameters
        ----------
        page : ft.Page
            La page Flet fournie par `ft.run(main)`.  Elle sert à :
            - déclencher les rafraîchissements visuels (page.update())
            - lire les dimensions courantes de la fenêtre
            - modifier le titre de la fenêtre
        """

        self.page = page

        # État du batch
        self.image_paths = []
        self.current_index = 0
        self.batch_mode = False
        self._preloaded = False
        self.source_folder = os.environ.get("FOLDER_PATH", os.getcwd())



        # Dossier de prévisualisation temporaire (au plus 1 fichier à la fois)
        self._preview_tmp_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".preview_cache")
        os.makedirs(self._preview_tmp_dir, exist_ok=True)



        # Vider les éventuels résidus d'une session précédente
        # (shutil.rmtree + makedirs est atomique et robuste même si le dossier
        #  est sur un volume USB avec des fichiers encore ouverts/verrouillés)
        try:
            shutil.rmtree(self._preview_tmp_dir, ignore_errors=True)
            os.makedirs(self._preview_tmp_dir, exist_ok=True)
        except OSError:
            pass
        self._preview_counter = 0
        self._prev_preview_path = None



        # Configuration du canvas (calculé dynamiquement)
        self.canvas_is_portrait = True
        self.current_format = FORMATS["ID"]
        self.current_format_label = "ID"
        self.custom_format = (100, 100)         # dimensions libres (Personnalisé)
        self.custom_fields_row = None            # initialisé dans main() avant usage
        self.custom_panel = None                 # container séparé, initialisé dans main()
        self.border_polaroid = CONSTANTS.RECADRAGE_BORDER_POLAROID
        self.border_id2 = CONSTANTS.RECADRAGE_BORDER_ID2
        self.border_id4 = CONSTANTS.RECADRAGE_BORDER_ID4
        self.id4_10x20 = CONSTANTS.RECADRAGE_ID4_10x20       # Planche ID X4 en format 10x20 (moitié haute blanche)
        self._id4_10x20_pending = None  # id_photo de la 1ère identité en attente de sa paire
        self._id4_10x20_seq = 0  # compteur séquentiel des feuillets 10x20 sauvegardés (ID_01, ID_02, ...)
        self.save_to_network = CONSTANTS.RECADRAGE_SAVE_TO_NETWORK  # Sauvegarder les ID X4 sur le réseau par défaut
        self.enhance_toggle = False  # Retro-compat snapshots anciens
        self.canvas_w = 800  # Valeur initiale, ajustée au chargement
        self.canvas_h = self.canvas_w * self.current_format[1] / self.current_format[0]
        self.display_w = int(self.canvas_w)   # initialisé avant tout chargement d'image
        self.display_h = int(self.canvas_h)   # pour éviter AttributeError dans _clamp_offsets



        # Gestion du zoom et transformation
        self.scale = 1.0          # Scale actuel
        self.offset_x = 0.0       # Offset X en pixels
        self.offset_y = 0.0       # Offset Y en pixels
        self.base_scale = 1.0
        self.pinch_start_scale = 1.0  # Scale au début du pinch
        self._last_pan_render = 0.0   # Throttle pan : horodatage du dernier update
        self._last_rotation_render = 0.0  # Throttle rotation
        self._last_zoom_render = 0.0      # Throttle zoom
        self._scroll_rotates = CONSTANTS.RECADRAGE_SCROLL_ROTATES       # Tab bascule défilement trackpad → rotation
        self._gesture_scale_start = 1.0    # Scale au début du geste (suivi pour le zoom)
        self._gesture_rotation_prev = 0.0  # Rotation cumulée depuis le début du geste (radians)



        # Option noir et blanc
        self.is_bw = CONSTANTS.RECADRAGE_IS_BW



        # Rotation. self.rotation = angle total appliqué au rendu/export
        # = rotation_coarse (pas de 90°, boutons dédiés) + la valeur du
        # slider (fine, −15°…+15°). Séparés pour que le slider reste
        # toujours dans sa plage propre et ne "saute" jamais à sa borne
        # au premier contact après un clic sur un bouton 90° (retour
        # user : sinon le slider, qui accumule des deltas depuis sa
        # valeur courante, se retrouvait à re-clamper depuis un
        # self.rotation hors de sa plage et retombait instantanément à
        # 15°).
        self.rotation = 0.0
        self.rotation_coarse = 0.0

        # Sliders verticaux personnalisés (GestureDetector — détection sur toute la hauteur)
        self.rotation_slider = VerticalSlider(
            min_val=-15.0, max_val=15.0, initial_val=0.0,
            on_change=self.on_rotation_update,
            on_change_end=self.on_rotation_end,
            on_double_tap=lambda e: self.reset_rotation(e),
            active_color=BLUE,
            track_height=int(self.canvas_h),
        )

        self.rotation_slider_col = ft.Column([
            ft.Text("ROTATION", size=10, weight=ft.FontWeight.BOLD, color=BLUE),
            self.rotation_slider.control,
        ], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=10, alignment=ft.MainAxisAlignment.CENTER)

        self.zoom_slider = VerticalSlider(
            min_val=1.0, max_val=4.0, initial_val=1.0,
            on_change=self.on_zoom_update,
            on_change_end=self.on_zoom_end,
            on_double_tap=lambda e: self.reset_zoom(e),
            active_color=BLUE,
            track_height=int(self.canvas_h),
        )

        self.zoom_slider_col = ft.Column([
            ft.Text("ZOOM", size=10, weight=ft.FontWeight.BOLD, color=BLUE),
            self.zoom_slider.control,
        ], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=10, alignment=ft.MainAxisAlignment.CENTER)



        # Ombres (Shadows — similaire à Camera Raw)
        self.shadows = float(CONSTANTS.RECADRAGE_DEFAULT_SHADOWS)
        self.shadows_slider = ft.Slider(
            value=self.shadows,
            min=-100,
            max=100,
            divisions=20,
            label=str(CONSTANTS.RECADRAGE_DEFAULT_SHADOWS),
            active_color=WHITE,
            on_change=self.on_shadows_label,
            on_change_end=self.on_shadows_end,
        )



        # Hautes lumières (Highlights — similaire à Camera Raw)
        self.highlights = float(CONSTANTS.RECADRAGE_DEFAULT_HIGHLIGHTS)
        self.highlights_slider = ft.Slider(
            value=self.highlights,
            min=-100,
            max=100,
            divisions=20,
            label=str(CONSTANTS.RECADRAGE_DEFAULT_HIGHLIGHTS),
            active_color=WHITE,
            on_change=self.on_highlights_label,
            on_change_end=self.on_highlights_end,
        )

        # Blancs / Noirs (points blanc et noir — similaire à Lightroom).
        # Contrairement à Hautes lumières/Ombres (courbes nulles aux
        # extrémités : le blanc pur et le noir pur ne bougent jamais),
        # ces curseurs déplacent les points EXTRÊMES — indispensable pour
        # recaler un scan trop clair dont le blanc doit redescendre
        # (retour user).
        self.whites = 0.0
        self.whites_slider = ft.Slider(
            value=self.whites,
            min=-100,
            max=100,
            divisions=20,
            label="0",
            active_color=WHITE,
            on_change=self.on_whites_label,
            on_change_end=self.on_whites_end,
        )
        self.blacks = 0.0
        self.blacks_slider = ft.Slider(
            value=self.blacks,
            min=-100,
            max=100,
            divisions=20,
            label="0",
            active_color=WHITE,
            on_change=self.on_blacks_label,
            on_change_end=self.on_blacks_end,
        )



        # Tarif utilisé pour commande.txt (STUDIOS = prix fixe, PRINTS =
        # tranches dégressives + frais d'amorce) — mêmes tarifs que
        # kiosk_flet.pyw (CONSTANTS.STUDIOS / CONSTANTS.PRINTS).
        self.tariff_mode = os.environ.get("TARIFF_TYPE", "PRINTS")
        if self.tariff_mode not in ("STUDIOS", "PRINTS"):
            self.tariff_mode = "STUDIOS"

        # Nombre d'exemplaires
        self.copies_count = 1
        self.copies_text = ft.Text(
            "1",
            size=22,
            weight=ft.FontWeight.BOLD,
            text_align=ft.TextAlign.CENTER,
            width=36,
            color=WHITE,
        )
        self.copies_minus_btn = ft.IconButton(
            icon=ft.Icons.REMOVE,
            icon_color=WHITE,
            icon_size=20,
            on_click=self.decrement_copies,
            tooltip="Moins",
        )
        self.copies_plus_btn = ft.IconButton(
            icon=ft.Icons.ADD,
            icon_color=BLUE,
            icon_size=20,
            on_click=self.increment_copies,
            tooltip="Plus",
        )



        # Formats multiples
        self.extra_formats = []  # list of snapshot dicts with full view state
        self.extra_formats_display = ft.Text("—", size=11, color=LIGHT_GREY, max_lines=1, text_align=ft.TextAlign.LEFT, no_wrap=True)



        # Image principale
        self.image_display = ft.Image(
            src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGBgAAAABQABpfZFQAAAAABJRU5ErkJggg==", #1x1 pixel transparent GIF, plus léger que les placeholders de PIL
            fit=ft.BoxFit.COVER,
            gapless_playback=True,
        )
        
        # Container de l'image — positionné dans le Stack, transformé via LayoutControl
        self.image_container = ft.Container(
            content=self.image_display,
            left=(self.canvas_w - self.display_w) / 2,
            top=(self.canvas_h - self.display_h) / 2,
        )



        # Lignes de grille des tiers (fixées au canevas, pas à l'image)
        grid_line_color = ft.Colors.with_opacity(0.5, "#707070")
        self._grid_lines = [
            ft.Container(bgcolor=grid_line_color, left=self.canvas_w / 3,     top=0,                    width=1,             height=self.canvas_h, visible=True),
            ft.Container(bgcolor=grid_line_color, left=2 * self.canvas_w / 3, top=0,                    width=1,             height=self.canvas_h, visible=True),
            ft.Container(bgcolor=grid_line_color, left=0,                     top=self.canvas_h / 3,    width=self.canvas_w, height=1,             visible=True),
            ft.Container(bgcolor=grid_line_color, left=0,                     top=2 * self.canvas_h / 3,width=self.canvas_w, height=1,             visible=True),
        ]



        # Zone tête du format USA (repris du gabarit ID_USA.psd : carré
        # 385/600 centré, haut à 44/600) — cheveux en haut, menton en bas.
        self._usa_guide = ft.Container(
            border=ft.Border.all(2, ft.Colors.with_opacity(0.8, RED)),
            visible=False)
        # Axes du milieu en rouge, avec la grille, pour centrer un sujet.
        axis_color = ft.Colors.with_opacity(0.8, RED)
        self._grid_lines += [
            ft.Container(bgcolor=axis_color, left=self.canvas_w / 2, top=0,
                         width=1, height=self.canvas_h),
            ft.Container(bgcolor=axis_color, left=0, top=self.canvas_h / 2,
                         width=self.canvas_w, height=1),
        ]

        # Stack : image + grille en overlay fixe
        # Anneau du pinceau Ajouter/Soustraire, suit la souris au survol.
        self._brush_ring = ft.Container(
            width=0, height=0, left=0, top=0, visible=False,
            border=ft.Border.all(2, GREEN), border_radius=999,
        )
        # OK des traits Affiner : calcul groupé quand on confirme. Prend
        # la place de la grille d'outils (gênait sur la photo).
        self.affine_ok_btn = ft.FilledButton(
            "OK", icon=ft.Icons.CHECK, bgcolor=VIOLET, color=DARK,
            icon_color=DARK, height=67, visible=False,
            style=ft.ButtonStyle(
                side=ft.BorderSide(1.5, WHITE),
                shape=ft.RoundedRectangleBorder(radius=9),
                text_style=ft.TextStyle(
                    size=20, weight=ft.FontWeight.BOLD)),
            on_click=lambda e: self.page.run_task(self._affine_ok))
        self.image_stack = ft.Stack(
            controls=[self.image_container, *self._grid_lines,
                      self._usa_guide, self._brush_ring],
            width=self.canvas_w,
            height=self.canvas_h,
        )



        # GestureDetector couvrant tout le canevas pour le pan, zoom, rotation
        self.gesture_detector = ft.GestureDetector(
            content=self.image_stack,
            mouse_cursor=ft.MouseCursor.MOVE,
            # on_scale_start=self.on_gesture_start,   # trackpad désactivé (génère des saccades)
            # on_scale_update=self.on_gesture_update,  # trackpad désactivé
            # on_scale_end=self.on_gesture_end,        # trackpad désactivé
            on_pan_down=self.on_pan_down,                # clic pipette (mode Instantané) — position immédiate
            on_pan_update=self.on_pan_update,           # déplacement souris / glissé pipette
            on_pan_end=self.on_pan_end,                 # relâchement pipette
            on_pan_cancel=self.on_pan_cancel,           # clic sans glissé
            on_secondary_tap=self.on_canvas_secondary_tap,  # clic droit (simple clic, pas glissé) : bascule ajoute/retire
            on_scroll=self.on_gesture_scroll,           # molette souris conservée
            on_hover=self.on_canvas_hover,              # anneau du pinceau
            on_exit=self.on_canvas_exit,
            hover_interval=20,
        )



        # Boutons d'action (créés ici pour que le main puisse les référencer).
        # Les trois ont la même hauteur : ce sont les gestes de la séance,
        # tapés au doigt sur la borne. « Ignorer » n'est pas un geste rare à
        # décourager — les clients sélectionnent régulièrement des images par
        # mégarde (retour user), c'est donc une opération courante, et
        # « Précédent » sert de filet en supprimant les fichiers exportés.
        # CONSTANTS.FORMAT_BUTTON_HEIGHT existait déjà mais n'était utilisé
        # que par kiosk_flet.pyw : la hauteur par défaut d'un ft.Button
        # (~40 px) passe sous le plancher tactile de 44.
        self.validate_button = ft.Button(
            "Valider & Suivant",
            icon=ft.Icons.CHECK,
            bgcolor=GREEN,
            color=DARK,
            height=CONSTANTS.FORMAT_BUTTON_HEIGHT,
            on_click=self.validate_and_next,
        )



        # Bouton pour ignorer l'image courante
        self.ignore_button = ft.Button(
            "Ignorer Image",
            icon=ft.Icons.BLOCK,
            bgcolor=RED,
            color=DARK,
            height=CONSTANTS.FORMAT_BUTTON_HEIGHT,
            on_click=self.ignore_image,
        )

        # Bouton pour revenir à l'image précédente
        self.previous_button = ft.Button(
            "Précédent",
            icon=ft.Icons.ARROW_BACK,
            height=CONSTANTS.FORMAT_BUTTON_HEIGHT,
            bgcolor=ORANGE,
            color=DARK,
            on_click=self.go_previous,
            disabled=True,
        )

        # ── Export en arrière-plan (validate_and_next) ────────────────
        # File FIFO + thread unique : l'UI passe à l'image suivante
        # immédiatement, le calcul/enregistrement pleine résolution se
        # fait derrière (retour user : latence à chaque Entrée avec un
        # client en attente). _export_jobs garde l'historique pour
        # go_previous (suppression des fichiers du dernier export).
        self._export_thread = None
        self._export_queue = None
        self._export_jobs = []
        # Parité d'appairage ID X4 10x20 côté UI (miroir synchrone de
        # _id4_10x20_pending, qui vit désormais dans le worker).
        self._id4_pair_waiting = False

        # ── Préchargement de l'image suivante ─────────────────────────
        # path -> {"img", "icc", "exif"} décodés en avance par un thread
        # pendant que l'opérateur recadre l'image courante.
        self._preload_cache = {}

        # ── Aperçu live pendant le drag des sliders ───────────────────
        self._live_req = 0
        self._render_seq = 0         # cf. _refine_preview
        self._quick_preview = False
        self._live_running = False
        self._live_lock = threading.Lock()



        self.border_switch_polaroid = ft.Switch(label="Polaroid", active_color=PINK, value=CONSTANTS.RECADRAGE_BORDER_POLAROID, visible="10x10" in self.current_format_label, on_change=self.on_border_toggle_polaroid)
        self.border_switch_ID2 = ft.Switch(label="ID X2", active_color=BLUE_LIGHT, value=CONSTANTS.RECADRAGE_BORDER_ID2, visible="ID" in self.current_format_label, on_change=self.on_border_toggle_id2)
        self.border_switch_ID4 = ft.Switch(label="ID X4", active_color=BLUE_DARK, value=CONSTANTS.RECADRAGE_BORDER_ID4, visible="ID" in self.current_format_label, on_change=self.on_border_toggle_id4)
        self.id4_10x20_switch = ft.Switch(label="10x20", active_color=MINT, value=CONSTANTS.RECADRAGE_ID4_10x20, visible="ID" in self.current_format_label and self.border_id4, on_change=self.on_id4_10x20_toggle)
        self.network_switch = ft.Switch(label="Sauver sur réseau", active_color=GREEN, value=CONSTANTS.RECADRAGE_SAVE_TO_NETWORK, visible="ID" in self.current_format_label, on_change=self.on_network_toggle)
        self.sharpen_switch = ft.Switch(label="Netteté", active_color=BLUE, value=CONSTANTS.RECADRAGE_IS_SHARPEN, visible=True, on_change=self.on_sharpen_toggle)
        self.is_sharpen = CONSTANTS.RECADRAGE_IS_SHARPEN
        self.bw_switch = ft.Switch(label="Noir et blanc", active_color=YELLOW, value=CONSTANTS.RECADRAGE_IS_BW, on_change=self.on_bw_toggle)
        self.is_fit_in = CONSTANTS.RECADRAGE_FIT_IN
        self.fit_in_switch = ft.Switch(label="Fit-in", active_color=VIOLET, value=CONSTANTS.RECADRAGE_FIT_IN, on_change=self.on_fit_in_toggle)
        self.white_border = CONSTANTS.RECADRAGE_WHITE_BORDER
        self.white_border_switch = ft.Switch(label="Bord blanc 5mm", active_color=WHITE, value=CONSTANTS.RECADRAGE_WHITE_BORDER, on_change=self.on_white_border_toggle)
        self.show_grid = CONSTANTS.RECADRAGE_SHOW_GRID
        self.grid_switch = ft.Switch(label="Grille", active_color=RED, value=CONSTANTS.RECADRAGE_SHOW_GRID, on_change=self.on_grid_toggle)
        # "resolution" = recadrage mm×DPI (défaut), "ratio" = crop natif, "none" = retouche seule
        self.crop_mode = "resolution"



        # Suppression fond IA
        self._rembg_session = [None]        # birefnet-portrait / birefnet-general
        self._rembg_session_u2net = [None]  # u2net_human_seg / u2net
        self._rembg_original = None   # sauvegarde avant suppression du fond
        self._rembg_composite_cache = None  # (cache_key, PIL.Image RGB) — composite bg+mask à taille affichage
        # 0 = fond blanc, 1 = fond gris clair, 2 = fond flou
        self.rembg_bg_mode = 0 if CONSTANTS.RECADRAGE_REMBG_BG_WHITE else 2
        self.rembg_human_seg = CONSTANTS.RECADRAGE_REMBG_HUMAN_SEG
        self._rembg_u2net_cache: dict = {}
        self._rembg_preloaded = False
        # Sélection de départ : 0 = rapide (u2net), 2 = instantané (flood,
        # sans IA). Le précis (birefnet) ne sert plus qu'à la finition.
        # ponytail: Instantané retiré (retour user : Rapide suffit) ; le
        # code pipette reste mais n'est plus atteignable.
        self.rembg_mode = 0
        def _seg(labels, index, on_change, width, tooltip=None, visible=True):
            # Même style que Retouche photo (onglet IA) : curseur bleu sur
            # fond sombre, libellé sélectionné en sombre.
            texts = [ft.Text(t, size=12) for t in labels]

            def _restyle():
                for i, t in enumerate(texts):
                    t.color = DARK if i == seg.selected_index else WHITE

            def _changed(e):
                _restyle()
                seg.update()
                on_change(e)

            seg = ft.CupertinoSlidingSegmentedButton(
                selected_index=index, controls=texts, on_change=_changed,
                thumb_color=BLUE, bgcolor=DARK,
                padding=ft.Padding.symmetric(horizontal=2, vertical=2),
                width=width, tooltip=tooltip, visible=visible,
            )
            _restyle()
            return seg
        self.rembg_bg_btn = _seg(["Blanc", "Gris", "Flou"], self.rembg_bg_mode,
                                 self.on_rembg_bg_change, None, "Fond de remplacement")
        self.rembg_model_btn = _seg(["Humain", "Général"],
                                    0 if self.rembg_human_seg else 1,
                                    self.on_rembg_model_change, 130,
                                    "Modèle IA" if REMBG_AVAILABLE else "")
        # Sélection : Instantané (index 0) | Rapide (index 1).
        self.rembg_precise_btn = _seg(
            ["Instantané", "Rapide"], 0 if self.rembg_mode == 2 else 1,
            self.on_rembg_precise_change, None, "Sélection de départ",
            visible=False)
        self.rembg_precise_btn.expand = True



        # Érosion du masque — slider -2..2 % par tranche de 0,1 %
        # (0 = désactivé, négatif = élargit le sujet).
        self.rembg_erosion_pct = 0.0
        self.rembg_erosion_slider = ft.Slider(
            value=0,
            min=-2,
            max=2,
            divisions=40,
            label="{value} %",
            active_color=ORANGE,
            on_change=self.on_rembg_erosion_change,
            on_change_end=self.on_rembg_erosion_end,
            expand=True,
        )
        # Rail rempli depuis 0 (milieu) : négatif à gauche, positif à
        # droite.
        self.rembg_erosion_track = ui_helpers.centered_slider(
            self.rembg_erosion_slider, ORANGE)

        # Adoucissement (flou) du bord du masque — lisse un contour en
        # escalier (ex. flood fill à résolution réduite) sans rétrécir la
        # zone détourée, contrairement à l'érosion ci-dessus.
        self.rembg_feather_pct = 0.0
        self.rembg_feather_slider = ft.Slider(
            value=0,
            min=0,
            max=0.5,  # plage réduite (retour user : 0-2 % était trop sensible pour un flou)
            divisions=20,
            label="{value} %",
            active_color=BLUE,
            on_change=self.on_rembg_feather_change,
            on_change_end=self.on_rembg_feather_end,
            expand=True,
        )

        # Mode Instantané (pipette) : clic-glissé sur le fond dans le
        # canevas — le point de clic sert de graine au flood fill, la
        # distance du glissé ajuste la tolérance (sensibilité aux
        # variations de couleur) en direct, pas de slider dédié.
        # Ajoute ou retire de la sélection selon `pipette_sign_btn` (pas
        # le bouton de la souris — le clic droit ne se déclenche pas du
        # tout ici, cf. `on_pan_down`).
        # État interactif (partagé avec retouche_ia.py, cf. image_ops.FloodPipette)
        self._pipette = image_ops.FloodPipette(CONSTANTS.RECADRAGE_FLOOD_TOLERANCE)
        self._pipette_start = None   # coordonnées écran (repère gesture_detector), propres à cette app
        self._rembg_tolerance_label = ft.Text(
            f"Tol. {self._pipette.tolerance}", size=11, color=LIGHT_GREY, visible=False)  # pipette retirée
        self.pipette_sign_btn = ft.IconButton(
            icon=ft.Icons.ADD_CIRCLE_OUTLINE, icon_color=GREEN,
            tooltip="Pipette : ajoute à la sélection (cliquer pour passer en retrait)",
            on_click=self.on_pipette_sign_toggle,
            visible=self.rembg_mode == 2, icon_size=18,
            style=ft.ButtonStyle(padding=ft.Padding.all(2)))
        self.rembg_btn = _ToggleButton(
            "Supprimer le fond",
            icon=ft.Icons.AUTO_FIX_HIGH,
            data=False, bgcolor=GREY, color=WHITE,
            tooltip="Supprimer le fond par IA (rembg)" if REMBG_AVAILABLE else "pip install rembg onnxruntime",
            on_click=self.on_rembg,
            height=CONSTANTS.TOUCH_TARGET,
        )

        # Retouche du masque : pinceaux Ajouter / Soustraire, recalcul
        # GrabCut, vue de contrôle (cf. image_ops.MaskEditor). L'éditeur
        # naît à la première retouche et meurt avec le détourage.
        self._mask_editor = None
        self._mask_baked = None      # (éditeur, version, RGBA pleine rés.)
        # 0 = déplacer, 1 = ajouter (étend le rouge, retire de l'image),
        # 2 = soustraire (efface le rouge, rend au sujet).
        self._mask_tool = 0
        self._mask_overlay = False
        self._brush_px = 24          # rayon du pinceau, pixels écran
        self._brush_sizes = [24, 12]  # rayon retenu : pinceaux, Affiner
        self._stroke = None          # [sujet, rayon image, [(x, y)…]]
        self._stroke_busy = False    # trait en cours de raffinement
        self._stroke_sessions = {}   # sessions rembg du pinceau
        self._blur_bg_cache = None   # (clé, fond flou à taille d'aperçu)
        self.mask_tool_btn = ui_helpers.seg_grid(
            ["Déplacer", "Ajouter", "Soustraire", "Affiner"], 0,
            (BLUE, RED, GREEN, VIOLET), self.on_mask_tool_change,
            dark=DARK, light=WHITE, order=(0, 3, 1, 2), border=LIGHT_GREY,
            tooltip="Pinceaux du masque")
        self.brush_size_slider = ft.Slider(
            value=self._brush_px, min=4, max=120, divisions=29,
            label="{value}", active_color=RED,
            on_change=self.on_brush_size_change, expand=True,
        )
        self.mask_overlay_btn = ft.IconButton(
            icon=ft.Icons.LAYERS_OUTLINED, icon_color=LIGHT_GREY,
            tooltip="Voir le masque", on_click=self.on_mask_overlay_toggle,
            icon_size=20, style=ft.ButtonStyle(padding=ft.Padding.all(4)))
        self.mask_undo_btn = ft.IconButton(
            icon=ft.Icons.UNDO, icon_color=ORANGE,
            tooltip="Annuler la dernière retouche (Ctrl+Z)",
            on_click=self.on_mask_undo, icon_size=20,
            style=ft.ButtonStyle(padding=ft.Padding.all(4)))
        self.mask_recalc_btn = ft.Button(
            "Recalculer", icon=ft.Icons.AUTO_FIX_NORMAL,
            bgcolor=VIOLET, color=DARK,
            tooltip="Recalculer le détourage d'après les traits",
            on_click=self.on_mask_recalc, expand=True,
            style=ft.ButtonStyle(
                padding=ft.Padding.symmetric(horizontal=6)),
        )



        # Barre de statut inline (remplace les toasters/snackbars).
        # Le gris clair en italique 12 px se lisait mal sur le fond sombre
        # de la barre : corps courant (TEXT_SM) et blanc franc, l'italique
        # en moins — la couleur reste porteuse de sens ([OK] vert, [ERREUR]
        # rouge, cf. _set_status), elle n'a pas à servir aussi à atténuer.
        self._status_text = ft.Text(
            "", size=CONSTANTS.TEXT_SM, color=WHITE, expand=True,
            text_align=ft.TextAlign.CENTER)
        self._status_ring = ft.ProgressRing(width=14, height=14, stroke_width=2,
                                            color=BLUE, visible=False)
        self._status_row = ft.Row(
            [self._status_ring, self._status_text],
            spacing=6,
            alignment=ft.MainAxisAlignment.CENTER,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        self._status_clear_task = None



        # Sliders de réglages (panneau gauche)
        # Contraste
        self.contrast = float(CONSTANTS.RECADRAGE_DEFAULT_CONTRAST)
        self.contrast_slider = ft.Slider(
            value=CONSTANTS.RECADRAGE_DEFAULT_CONTRAST, min=-20, max=20, divisions=40, label=str(CONSTANTS.RECADRAGE_DEFAULT_CONTRAST),
            active_color=(ORANGE if CONSTANTS.RECADRAGE_DEFAULT_CONTRAST else WHITE),
            on_change=self.on_contrast_label,
            on_change_end=self.on_contrast_end,
        )

        # Saturation
        self.saturation = float(CONSTANTS.RECADRAGE_DEFAULT_SATURATION)
        self.saturation_slider = ft.Slider(
            value=CONSTANTS.RECADRAGE_DEFAULT_SATURATION, min=-100, max=100, divisions=20, label=str(CONSTANTS.RECADRAGE_DEFAULT_SATURATION),
            active_color=(GREEN if CONSTANTS.RECADRAGE_DEFAULT_SATURATION else WHITE),
            on_change=self.on_saturation_label,
            on_change_end=self.on_saturation_end,
        )

        # Vibrance : saturation pondérée, épargne les couleurs déjà vives
        self.vibrance = float(CONSTANTS.RECADRAGE_DEFAULT_VIBRANCE)
        self.vibrance_slider = ft.Slider(
            value=self.vibrance, min=-100, max=100, divisions=20, label=str(CONSTANTS.RECADRAGE_DEFAULT_VIBRANCE),
            active_color=(GREEN if self.vibrance else WHITE),
            on_change=self.on_vibrance_label,
            on_change_end=self.on_vibrance_end,
        )

        # Exposition (Exposure — similaire à Camera Raw, +20 = doublement de la luminosité)
        self.exposure = float(CONSTANTS.RECADRAGE_DEFAULT_EXPOSURE)
        self.exposure_slider = ft.Slider(
            value=CONSTANTS.RECADRAGE_DEFAULT_EXPOSURE, min=-100, max=100, divisions=20, label=str(CONSTANTS.RECADRAGE_DEFAULT_EXPOSURE),
            active_color=(ORANGE if CONSTANTS.RECADRAGE_DEFAULT_EXPOSURE else WHITE),
            on_change=self.on_exposure_label,
            on_change_end=self.on_exposure_end,
        )

        # Teinte (Hue)
        self.hue = float(CONSTANTS.RECADRAGE_DEFAULT_HUE)
        self.hue_slider = ft.Slider(
            value=CONSTANTS.RECADRAGE_DEFAULT_HUE, min=-180, max=180, divisions=36, label=str(CONSTANTS.RECADRAGE_DEFAULT_HUE),
            active_color=(GREEN if CONSTANTS.RECADRAGE_DEFAULT_HUE else WHITE),
            on_change=self.on_hue_label,
            on_change_end=self.on_hue_end,
        )

        # Balance des blancs (temperature : - = froid/bleu, + = chaud/jaune)
        self.white_balance = float(CONSTANTS.RECADRAGE_DEFAULT_WHITE_BALANCE)
        self.white_balance_slider = ft.Slider(
            value=CONSTANTS.RECADRAGE_DEFAULT_WHITE_BALANCE, min=-100, max=100, divisions=20, label=str(CONSTANTS.RECADRAGE_DEFAULT_WHITE_BALANCE),
            active_color=(GREEN if CONSTANTS.RECADRAGE_DEFAULT_WHITE_BALANCE else WHITE),
            on_change=self.on_wb_label,
            on_change_end=self.on_wb_end,
        )



        # Histogramme miniature
        self.show_histogram = CONSTANTS.RECADRAGE_SHOW_HISTOGRAM
        self.histogram_image = ft.Image(
            src="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGBgAAAABQABpfZFQAAAAABJRU5ErkJggg==",
            width=RIGHT_COL_WIDTH,
            height=HISTOGRAM_HEIGHT,
            fit=ft.BoxFit.FILL,
            gapless_playback=True,
            visible=self.show_histogram,
        )



        # Container principal du canevas de recadrage (Stack + GestureDetector)
        self.canvas_container = ft.Container(
            content=self.gesture_detector,
            clip_behavior=ft.ClipBehavior.HARD_EDGE,
            width=self.canvas_w,
            height=self.canvas_h,
            bgcolor=WHITE,
            border=ft.Border.all(1, WHITE),
        )

        # Bords à étirer (mode Ratio + Personnalisé uniquement) : glisser
        # un bord du canevas ajuste Largeur/Hauteur (%) en direct, sans
        # passer par les champs texte (retour user). 4 bords indépendants
        # (pas juste droit/bas) — glisser un bord ne bouge QUE ce bord,
        # le bord opposé restant ancré (cf. _on_resize_edge), pour couper
        # précisément un côté (ex. bord de scanner visible sur un seul
        # côté) sans que le cadrage ne s'élargisse en se recentrant sur
        # la photo (retour user). Barres larges + contour marqué (cf.
        # update_canvas_size) pour rester visibles sur fond clair (retour
        # user : peu visibles à l'essai).
        self._EDGE_THICK = 16
        self._EDGE_LEN = 70

        def _make_edge_handle(side, horizontal_bar):
            bar_w, bar_h = ((self._EDGE_LEN, self._EDGE_THICK) if horizontal_bar
                           else (self._EDGE_THICK, self._EDGE_LEN))
            cursor = (ft.MouseCursor.RESIZE_UP_DOWN if horizontal_bar
                     else ft.MouseCursor.RESIZE_LEFT_RIGHT)
            return ft.Container(
                content=ft.GestureDetector(
                    content=ft.Container(
                        width=bar_w, height=bar_h,
                        bgcolor=BLUE, border=ft.Border.all(2, WHITE),
                        border_radius=6,
                    ),
                    mouse_cursor=cursor,
                    on_pan_update=lambda e, s=side: self._edge_drag(e, s),
                    on_pan_end=lambda e, s=side: self._edge_drag(None, s),
                ),
                width=bar_w, height=bar_h, left=0, top=0, visible=False,
            )

        self._edge_handle_r = _make_edge_handle('right', horizontal_bar=False)
        self._edge_handle_l = _make_edge_handle('left', horizontal_bar=False)
        self._edge_handle_b = _make_edge_handle('bottom', horizontal_bar=True)
        self._edge_handle_t = _make_edge_handle('top', horizontal_bar=True)
        # Contour dessiné EN DEHORS du canevas (pas dessus) : un contour
        # superposé mangerait les derniers pixels de l'image, gênant la
        # précision près des bords (retour user : ex. retirer un bord noir
        # de capture d'écran, où le pixel exact compte).
        self._OUTLINE_GAP = 4
        self._crop_outline = ft.Container(
            border=ft.Border.all(3, BLUE), border_radius=2, visible=False,
        )
        # Voile de chargement d'image (> 300 ms), cf. load_image.
        self.load_veil = ui_helpers.busy_veil("Chargement de l'image…", BLUE)
        self.canvas_stack = ft.Stack(
            controls=[self._crop_outline, self.canvas_container,
                     self._edge_handle_r, self._edge_handle_l,
                     self._edge_handle_b, self._edge_handle_t,
                     self.load_veil],
            width=self.canvas_w, height=self.canvas_h,
            clip_behavior=ft.ClipBehavior.NONE,
        )



# ===================== Statut inline ===================== #
    def _set_status(self, message, processing=False):
        """Affiche un message dans la barre de statut inline (remplace les toasters).

        - processing=True  : spinner visible + message persistent jusqu'à nouvel appel.
        - processing=False : message seul, effacé après quelques secondes —
          plus longtemps pour une erreur, qu'on ne regarde pas forcément à
          la seconde où elle s'affiche (cf. STATUS_ERROR_SECONDS).
        """
        if "[ERREUR]" in message or "[ERROR]" in message:
            color = RED
        elif "[OK]" in message:
            color = GREEN
        else:
            color = WHITE

        self._status_text.value = message
        self._status_text.color = color
        self._status_ring.visible = processing
        # Jeton d'annulation : sans lui, le minuteur d'un message effaçait
        # le message SUIVANT à l'échéance du premier — deux actions
        # rapprochées et le second retour disparaissait presque aussitôt.
        self._status_token = getattr(self, '_status_token', 0) + 1
        try:
            self._status_text.update()
            self._status_ring.update()
        except Exception:
            pass
        # Pas de minuteur pendant la fermeture : tué en plein sommeil, il
        # laissait une erreur asyncio dans Hub (« Task … pending »).
        if not processing and not getattr(self, '_closing', False):
            delay = (STATUS_ERROR_SECONDS if color == RED
                     else STATUS_INFO_SECONDS)
            self._status_timers = [
                t for t in getattr(self, '_status_timers', [])
                if not t.done()]
            self._status_timers.append(self.page.run_task(
                self._auto_clear_status, self._status_token, delay))

    async def _auto_clear_status(self, token, delay):
        """Efface la barre de statut après `delay` secondes, sauf si un
        message plus récent est arrivé entre-temps."""
        await asyncio.sleep(delay)
        if getattr(self, '_status_token', 0) != token:
            return
        self._status_text.value = ""
        self._status_ring.visible = False
        try:
            self._status_text.update()
            self._status_ring.update()
        except Exception:
            pass



    # ================================================================ #
    #                    CANVAS & TRANSFORMATIONS                      #
    # ================================================================ #
    def update_canvas_size(self):
        """
        Recalcule et applique les dimensions optimales du canevas.

        Le canevas doit à la fois :
          - S'inscrire dans l'espace disponible (fenêtre − panneaux latéraux).
          - Respecter le ratio du format d'impression sélectionné et
            l'orientation courante (portrait / paysage).
          - Ne pas dépasser MAX_CANVAS_SIZE dans l'une ou l'autre dimension.

        Après le calcul, les attributs `canvas_w`, `canvas_h` sont mis à
        jour ainsi que les propriétés `width` / `height` des widgets
        `canvas_container` et `image_stack`.
        """

        # Onglet de Retouche photo : page.width/height du proxy déduisent
        # déjà le rail de l'hôte.
        embedded = getattr(self.page, "embedded", False)
        win_w = self.page.width if embedded else self.page.window.width
        win_h = self.page.height if embedded else self.page.window.height
        if win_w:
            # Intégré : + marges/espacements de l'onglet hôte (retour user :
            # slider de zoom coupé à droite).
            right_panel_width = (getattr(self.page, "panel_w", 0) + 100
                                 if embedded else RIGHT_COL_WIDTH + 24)  # colonne droite + séparateur/marges
            left_w = 0 if embedded else LEFT_COL_WIDTH
            usable_width = win_w - right_panel_width - CANVAS_CHROME_WIDTH - left_w - 40
            available_width = max(usable_width, 320)
        else:
            available_width = 800
        # 230 : barre d'outils fine au-dessus du canevas (l'ancien bloc
        # Opérations de ~200px est passé dans la colonne gauche).
        # Intégré : ni colonne gauche ni boutons, l'aperçu prend la place.
        max_canvas = 2400 if embedded else MAX_CANVAS_SIZE
        available_width = min(available_width, max_canvas)
        available_height = (min(win_h - (90 if embedded else 230),
                                max_canvas) if win_h else 600)



        # Calculer le ratio cible
        if (
            getattr(self, 'crop_mode', 'resolution') == 'none'
            and getattr(self, 'original_width', 0) > 0
            and getattr(self, 'original_height', 0) > 0
        ):
            target_aspect_ratio = self.original_width / self.original_height
        else:
            format_width, format_height = self.current_format
            if self.canvas_is_portrait:
                target_aspect_ratio = format_width / format_height
            else:
                target_aspect_ratio = format_height / format_width
            # Mode Ratio + Personnalisé : les champs Largeur/Hauteur sont
            # des % des dimensions ORIGINALES de la photo (cf. export dans
            # _export_job_run), pas un ratio abstrait. Le canevas doit donc
            # refléter (largeur_photo * %L) / (hauteur_photo * %H), sinon
            # l'aperçu ne correspond pas à l'export -> image enregistrée
            # étirée (retour user).
            if (
                getattr(self, 'crop_mode', 'resolution') == 'ratio'
                and self.current_format_label == _CUSTOM_KEY
                and getattr(self, 'original_width', 0) > 0
                and getattr(self, 'original_height', 0) > 0
            ):
                target_aspect_ratio *= self.original_width / self.original_height

        self.canvas_w = available_width
        self.canvas_h = self.canvas_w / target_aspect_ratio
        if self.canvas_h > available_height:
            self.canvas_h = available_height
            self.canvas_w = self.canvas_h * target_aspect_ratio

        self.canvas_container.width = self.canvas_w
        self.canvas_container.height = self.canvas_h
        self.image_stack.width = self.canvas_w
        self.image_stack.height = self.canvas_h

        # Bords à étirer : uniquement visibles en mode Ratio + Personnalisé.
        # Le contour et les barres sont dessinés hors du canevas (pas de
        # pixel d'image caché) MAIS restent dans les limites déclarées de
        # `canvas_stack` (marge réservée), sinon le débordement n'est pas
        # toujours cliquable selon la mise en page (retour user : plus
        # aucune interaction possible avec les barres décalées).
        if hasattr(self, '_edge_handle_r'):
            show_handles = (
                getattr(self, 'crop_mode', 'resolution') == 'ratio'
                and self.current_format_label == _CUSTOM_KEY
            )
            gap = self._OUTLINE_GAP
            margin = (gap + self._EDGE_THICK) if show_handles else 0
            self.canvas_stack.width  = self.canvas_w + 2 * margin
            self.canvas_stack.height = self.canvas_h + 2 * margin
            self.canvas_container.left = margin
            self.canvas_container.top  = margin

            self._crop_outline.visible = show_handles
            self._crop_outline.left   = margin - gap
            self._crop_outline.top    = margin - gap
            self._crop_outline.width  = self.canvas_w + 2 * gap
            self._crop_outline.height = self.canvas_h + 2 * gap

            half_len = self._EDGE_LEN / 2
            for handle in (self._edge_handle_r, self._edge_handle_l,
                          self._edge_handle_b, self._edge_handle_t):
                handle.visible = show_handles
            self._edge_handle_r.left = margin + self.canvas_w + gap
            self._edge_handle_r.top  = margin + self.canvas_h / 2 - half_len
            self._edge_handle_l.left = margin - gap - self._EDGE_THICK
            self._edge_handle_l.top  = margin + self.canvas_h / 2 - half_len
            self._edge_handle_b.left = margin + self.canvas_w / 2 - half_len
            self._edge_handle_b.top  = margin + self.canvas_h + gap
            self._edge_handle_t.left = margin + self.canvas_w / 2 - half_len
            self._edge_handle_t.top  = margin - gap - self._EDGE_THICK

        # Redimensionner les sliders verticaux
        # Hauteur fixe = zone disponible, quel que soit le format (retour
        # user : canevas plat → sliders minuscules).
        self.rotation_slider.resize(int(available_height * 0.8))
        self.zoom_slider.resize(int(available_height * 0.8))



        # Repositionner les lignes de grille
        if hasattr(self, '_grid_lines'):
            self._grid_lines[0].left   = self.canvas_w / 3
            self._grid_lines[1].left   = 2 * self.canvas_w / 3
            self._grid_lines[0].height = self.canvas_h
            self._grid_lines[1].height = self.canvas_h
            self._grid_lines[2].top    = self.canvas_h / 3
            self._grid_lines[2].width  = self.canvas_w
            self._grid_lines[3].top    = 2 * self.canvas_h / 3
            self._grid_lines[3].width  = self.canvas_w
            self._grid_lines[4].left   = self.canvas_w / 2
            self._grid_lines[4].height = self.canvas_h
            self._grid_lines[5].top    = self.canvas_h / 2
            self._grid_lines[5].width  = self.canvas_w
        if hasattr(self, '_usa_guide'):
            g = self._usa_guide
            g.visible = self.current_format_label == "USA"
            g.left = self.canvas_w * 103 / 600
            g.top = self.canvas_h * 44 / 600
            g.width = g.height = self.canvas_w * 385 / 600
        self.page.update()



    def _update_transform(self):
        """
        Applique pan, zoom et rotation via les propriétés LayoutControl.

        - `image_display.width/height` : zoom (redimensionnement layout, pas de re-rendu PIL).
        - `image_container.left/top`   : pan (décalage du coin sup. gauche dans le Stack).
        - `image_container.rotate`     : rotation autour du centre du container.
        """
        scaled_w = self.display_w * self.scale
        scaled_h = self.display_h * self.scale
        # Évite un relayout Flutter coûteux si le scale n'a pas changé (pan pur)
        if self.image_display.width != scaled_w or self.image_display.height != scaled_h:
            self.image_display.width  = scaled_w
            self.image_display.height = scaled_h
        self.image_container.left  = (self.canvas_w - scaled_w) / 2 + self.offset_x
        self.image_container.top   = (self.canvas_h - scaled_h) / 2 + self.offset_y
        self.image_container.rotate = math.radians(self.rotation)
        self.image_container.update()



    def _crop_view(self):
        """Construit un `image_ops.CropView` depuis l'état courant."""
        return image_ops.CropView(
            canvas_w=self.canvas_w, canvas_h=self.canvas_h,
            base_scale=self.base_scale, offset_x=self.offset_x,
            offset_y=self.offset_y, scale=self.scale, rotation=self.rotation,
            original_width=self.original_width,
            original_height=self.original_height,
            display_w=self.display_w, display_h=self.display_h,
        )



    def _get_transformed_bounds(self):
        """Boîte englobante de l'image après scale + rotation courante.
        Délègue à `image_ops.get_transformed_bounds`."""

        return image_ops.get_transformed_bounds(self._crop_view())



    def _clamp_offsets(self):
        """
        Contraint scale/offset_x/offset_y pour qu'aucune bordure de l'image
        n'apparaisse à l'intérieur du canevas. Délègue à
        `image_ops.clamp_offsets`, qui retourne une nouvelle vue géométrique
        appliquée ici sur `self`.
        """

        clamped = image_ops.clamp_offsets(
            self._crop_view(), is_fit_in=getattr(self, "is_fit_in", False))
        self.scale = clamped.scale
        self.offset_x = clamped.offset_x
        self.offset_y = clamped.offset_y



    # ================================================================ #
    #                     CHARGEMENT DES IMAGES                        #
    # ================================================================ #
    def _decode_for_load(self, path):
        """Décodage complet d'une image pour l'édition : profil ICC, EXIF
        (orientation appliquée, tag retiré), conversion RGBA. Pur calcul
        PIL — appelable depuis le thread de préchargement comme depuis
        load_image. Lève en cas de fichier illisible."""
        source_image = Image.open(path)
        icc_profile = source_image.info.get('icc_profile', None)
        # Appliquer la rotation EXIF AVANT toute manipulation de l'objet
        # EXIF (getexif() retourne un objet mis en cache : pop(274) avant
        # exif_transpose supprimerait le tag Orientation avant que
        # exif_transpose puisse le lire)
        source_image = ImageOps.exif_transpose(source_image)
        try:
            raw_exif = source_image.getexif()
            # Tag Orientation (274) retiré : l'image est déjà corrigée.
            # XResolution/YResolution/ResolutionUnit (282/283/296) forcés à
            # DPI plutôt que retirés : sans ça, la résolution d'origine du
            # fichier source (souvent 72dpi) restait recopiée telle quelle
            # dans l'export, et Photoshop/Affinity s'y fient en priorité
            # sur le "dpi" JFIF pour la taille physique affichée — d'où
            # une image "beaucoup trop grande" à l'ouverture malgré des
            # pixels déjà bons pour du 300dpi (retour user).
            raw_exif.pop(274, None)
            raw_exif[282] = float(DPI)
            raw_exif[283] = float(DPI)
            raw_exif[296] = 2  # 2 = pouces (cohérent avec DPI)
            exif_bytes = raw_exif.tobytes()
        except Exception:
            exif_bytes = None
        return {"img": source_image.convert("RGBA"),
                "icc": icc_profile, "exif": exif_bytes}

    def _preload_next_async(self):
        """Décode image_paths[current_index + 1] dans un thread pendant
        que l'opérateur travaille sur l'image courante : le passage à la
        photo suivante (Entrée/Espace) devient quasi instantané (retour
        user : enchaînement des photos avec un client en attente)."""
        next_index = self.current_index + 1
        if next_index >= len(self.image_paths):
            return
        path = self.image_paths[next_index]
        if path in self._preload_cache:
            return

        def _work():
            try:
                data = self._decode_for_load(path)
            except Exception:
                return   # load_image affichera l'erreur réelle le moment venu
            self._preload_cache[path] = data
            # Au plus 2 entrées (l'actuelle en cours de consommation + la
            # suivante) — jamais tout le dossier en mémoire.
            for stale_key in list(self._preload_cache)[:-2]:
                self._preload_cache.pop(stale_key, None)

        threading.Thread(target=_work, daemon=True).start()

    def _refit_canvas(self):
        """Recale la géométrie (canvas, base_scale, dimensions affichées)
        après un changement de taille de fenêtre — sans redécoder ni
        re-rendre l'image (cf. delayed_start : l'ancien recalage passait
        par un load_image complet, double chargement à chaque démarrage).
        """
        if getattr(self, 'current_pil_image', None) is None:
            return
        self.update_canvas_size()
        scale_factor_width = self.canvas_w / self.original_width
        scale_factor_height = self.canvas_h / self.original_height
        if self.is_fit_in:
            self.base_scale = min(scale_factor_width, scale_factor_height)
        else:
            self.base_scale = max(scale_factor_width, scale_factor_height)
        self.display_w = int(round(self.original_width * self.base_scale))
        self.display_h = int(round(self.original_height * self.base_scale))
        if not self.is_fit_in:
            self.display_w = max(self.display_w, math.ceil(self.canvas_w) + 4)
            self.display_h = max(self.display_h, math.ceil(self.canvas_h) + 4)
        self.image_display.width = self.display_w
        self.image_display.height = self.display_h
        self._clamp_offsets()
        self._update_transform()
        self.page.update()

    def load_image(self, preserve_orientation=True):
        """Voile si le chargement dépasse 300 ms ; cf. _load_image."""
        veil = getattr(self, "load_veil", None)
        if veil is None:
            return self._load_image(preserve_orientation)
        with ui_helpers.slow_veil(self.page, veil):
            return self._load_image(preserve_orientation)

    def _load_image(self, preserve_orientation=True):
        """
        Charge l'image courante (image_paths[current_index]) et prépare
        l'affichage.

        Étapes réalisées
        ------------------
        1. Réinitialisation des transformations (scale, offset).
        2. Vérification de l'accessibilité du fichier (existence + droits).
        3. Ouverture PIL : extraction du profil ICC, correction de
           l'orientation EXIF (`ImageOps.exif_transpose`), conversion RGBA.
        4. Détection automatique de l'orientation portrait / paysage
           (sauf si `preserve_orientation=True`).
        5. Calcul du `base_scale` pour que l'image « couvre » le canevas
           (mode crop) ou « tienne » dedans (mode fit-in).
        6. Génération de la prévisualisation via `_render_preview`.
        7. Mise à jour de la visibilité des switches (border, ID, etc.)
           selon le format actif.
        8. Mise à jour du titre de la fenêtre.

        En cas d'erreur (fichier invalide, exception PIL), le message est
        affiché dans un snackbar et l'application passe automatiquement
        à l'image suivante.

        Parameters
        ----------
        preserve_orientation : bool, optional
            Si True, l'orientation portrait/paysage du canevas n'est pas
            recalculée depuis les dimensions de l'image (utile lors d'un
            changement de format ou d'une bascule manuelle). Défaut : False.
        """

        if not self.image_paths:
            return
        if self.current_index >= len(self.image_paths):
            return
        


        # Réinitialiser les valeurs de transformation (zoom + rotation + offsets)
        self.scale = 1.0
        self.rotation = 0.0
        self.rotation_coarse = 0.0
        self.offset_x = 0.0
        self.offset_y = 0.0
        if hasattr(self, 'zoom_slider'):
            self.zoom_slider.value = 1.0
            self.zoom_slider.label = "1.00×"
            self.zoom_slider.update()
        if hasattr(self, 'rotation_slider'):
            self.rotation_slider.value = 0.0
            self.rotation_slider.label = "0.00°"
            self.rotation_slider.update()

        path = self.image_paths[self.current_index]



        # Pré-remplir copies_count et format depuis le préfixe NX_{format}_ du nom de fichier
        filename_prefix_match = re.match(r'^(\d+)X_([^_]+)_', os.path.basename(path))
        copies_only_match     = re.match(r'^(\d+)X_', os.path.basename(path))
        if filename_prefix_match:
            self.copies_count = int(filename_prefix_match.group(1))
            format_from_filename = filename_prefix_match.group(2)
            if not preserve_orientation and format_from_filename in FORMATS:
                self.current_format       = FORMATS[format_from_filename]
                self.current_format_label = format_from_filename
                if hasattr(self, 'format_radio_group'):
                    self.format_radio_group.value = format_from_filename
                    getattr(self, "sync_format_visibility", lambda: None)()
        elif copies_only_match:
            self.copies_count = int(copies_only_match.group(1))
        else:
            self.copies_count = 1
        if hasattr(self, 'copies_text'):
            self.copies_text.value = str(self.copies_count)



        # Vérifier que le fichier existe et est accessible
        if not os.path.isfile(path) or not os.access(path, os.R_OK):
            self._set_status(f"Fichier inaccessible: {os.path.basename(path)}")
            self.page.update()

            # Passer à l'image suivante automatiquement
            self.current_index += 1
            if self.current_index < len(self.image_paths):
                self.load_image(preserve_orientation)
            return
        
        try:
            # Décodage : consomme le préchargement si disponible (préparé
            # par _preload_next_async pendant l'image précédente), sinon
            # décode inline comme avant.
            decoded = self._preload_cache.pop(path, None)
            if path in _first_load:
                decoded = _first_load.pop(path).result()
            if decoded is None:
                decoded = self._decode_for_load(path)
            self.icc_profile = decoded["icc"]
            self.source_exif = decoded["exif"]
            source_image = decoded["img"]
            # Même image rechargée (changement/ajout de format, orientation)
            # : garder le détourage déjà calculé, il peut être long à
            # refaire (retour user).
            keep_cutout = (path == getattr(self, "_loaded_path", None)
                           and self.rembg_btn.selected
                           and self._rembg_original is not None)
            self._loaded_path = path
            if keep_cutout:
                self._pipette_cancel()
            else:
                self.current_pil_image = source_image
                self._rembg_original = None
                self._mask_reset()
                self.rembg_btn.selected = False
                self._pipette_cancel()
                self._pipette.reset()
                self._sync_pipette_sign_btn()
            self.original_width, self.original_height = source_image.size
        except Exception as e:
            self._set_status(f"Erreur lors du chargement: {os.path.basename(path)} - {str(e)}")
            self.page.update()

            # Passer à l'image suivante automatiquement
            self.current_index += 1
            if self.current_index < len(self.image_paths):
                self.load_image(preserve_orientation)
            return

        if not preserve_orientation:
            self.canvas_is_portrait = True if self.original_height >= self.original_width else False

        self.update_canvas_size()



        # Calculer la taille de base : COVER en mode normal, CONTAIN en mode Fit-in
        scale_factor_width = self.canvas_w / self.original_width
        scale_factor_height = self.canvas_h / self.original_height
        if self.is_fit_in:
            self.base_scale = min(scale_factor_width, scale_factor_height)
        else:
            self.base_scale = max(scale_factor_width, scale_factor_height)
        
        self.display_w = int(round(self.original_width * self.base_scale))
        self.display_h = int(round(self.original_height * self.base_scale))
        if not self.is_fit_in:
            # +4 px garantit un débordement minimum même quand le ratio de l'image
            # correspond exactement à celui du format d'impression (ex. photo 2:3 en 10×15).
            # Sans ce surplus, overflow = 0 → _clamp_offsets bloque le pan à scale = 1.0.
            self.display_w = max(self.display_w, math.ceil(self.canvas_w) + 4)
            self.display_h = max(self.display_h, math.ceil(self.canvas_h) + 4)

        self.image_display.width = self.display_w
        self.image_display.height = self.display_h
        self._quick_preview = True   # affiné par _refine_preview
        try:
            self._render_preview()
        finally:
            self._quick_preview = False

        # Appliquer la rotation et réinitialiser le transform
        self._clamp_offsets()
        self._update_transform()

        if "10x10" in self.current_format_label:
            self.border_switch_polaroid.visible = True
            self.border_switch_polaroid.value = self.border_polaroid
        else:
            self.border_switch_polaroid.visible = False

        if "ID" in self.current_format_label:
            self.border_switch_ID2.visible = True
            self.border_switch_ID2.value = self.border_id2
            self.border_switch_ID4.visible = True
            self.border_switch_ID4.value = self.border_id4
            self.id4_10x20_switch.visible = self.border_id4
            self.network_switch.visible = True
            self.network_switch.value = self.save_to_network
            self.sharpen_switch.value = True
        else:
            self.border_switch_ID2.visible = self.current_format_label == "USA"
            self.border_switch_ID4.visible = False
            self.id4_10x20_switch.visible = False
            self.network_switch.visible = self.current_format_label == "USA"
            self.sharpen_switch.value = self.sharpen_switch.value

        self.page.title = f"Crop: {os.path.basename(path)} ({self.current_index + 1}/{len(self.image_paths)})"
        if hasattr(self, 'previous_button'):
            self.previous_button.disabled = self.current_index <= 0
        self.page.update()

        # Warmup GPU : micro-décalage 100 ms après le chargement pour forcer la
        # rasterisation de la texture Flutter avant le premier geste utilisateur.
        async def _warmup_transform():
            await asyncio.sleep(0.1)
            self.offset_x = 0.5
            self._update_transform()
            await asyncio.sleep(0.05)
            self.offset_x = 0.0
            self._update_transform()
        self.page.run_task(_warmup_transform)

        # L'image suivante se décode en arrière-plan pendant le recadrage
        # de celle-ci (cf. _preload_next_async).
        self._preload_next_async()
        self.page.run_task(self._refine_preview)

    async def _refine_preview(self):
        """Photo affichée d'abord en aperçu léger, puis en pleine finesse
        hors du fil UI (retour user : client qui attend). Abandonné si un
        réglage ou une autre photo a relancé un rendu entre-temps."""
        def state():
            return self._render_seq, self._live_req
        seen = state()
        await asyncio.sleep(0.3)
        if state() == seen:
            payload = await asyncio.to_thread(self._compute_preview_payload)
            if payload is not None and state() == seen:
                self.image_display.src = payload[0]
                self.image_display.update()
        # Détourage préchargé APRÈS la première photo : lancé avant, il
        # se disputait le processeur avec elle.
        if not self._rembg_preloaded:
            self._rembg_preloaded = True
            image_ops.preload_rembg(
                self._rembg_u2net_cache,
                "u2net_human_seg" if self.rembg_human_seg else "u2net")

    # ================================================================ #
    #                    TRAITEMENT PAR LOT                           #
    # ================================================================ #
    def batch_process_interactive(self, e):
        """
        Initialise le batch interactif en listant les images du dossier source.

        Vérifications successives
        --------------------------
        1. Attente de 0,3 s pour s'assurer que les fichiers sont bien écrits
           sur le disque avant d'être lus.
        2. Lecture de FOLDER_PATH (dossier source) et optionnellement de
           SELECTED_FILES (liste de fichiers à prioriser).
        3. Filtrage des fichiers par extension image valide ; exclusion de
           `watermark.png`.
        4. Vérification d'intégrité de chaque image via `Image.verify()`.
        5. Si des images valides sont trouvées, `image_paths` et
           `current_index` sont initialisés et la première image est
           chargée.

        Ce flux est déclenché automatiquement 0,3 s après l'ouverture de
        la fenêtre (via `delayed_start` dans `main`) et peut aussi être
        appelé manuellement depuis un bouton.

        Parameters
        ----------
        e : ft.ControlEvent or None
            Événement Flet (non utilisé directement). Peut être None lors
            de l'appel programmatique depuis `delayed_start`.
        """

        # Pas de time.sleep ici : l'attente de stabilisation des fichiers
        # est déjà couverte par le délai de delayed_start, et un sleep
        # synchrone bloquait la boucle d'événements Flet au démarrage.
        source_folder_path = self.source_folder

        selected_files_env_value = os.environ.get("SELECTED_FILES", "")
        selected_files_filter = set(selected_files_env_value.split("|")) if selected_files_env_value else None

        try:
            all_folder_files = os.listdir(source_folder_path)
        except Exception as e:
            self._set_status(f"Erreur lors de la lecture du dossier: {e}")
            return

        image_filenames = [f for f in all_folder_files if f.lower().endswith(('.png', '.jpg', '.jpeg', '.jpe', '.tif', '.tiff', '.bmp', '.dib', '.gif', '.webp', '.ico', '.pcx', '.tga', '.ppm', '.pgm', '.pbm', '.pnm')) and not f == "watermark.png"]
        total_image_count = len(image_filenames)

        if selected_files_filter:
            image_filenames = [f for f in image_filenames if f in selected_files_filter]
            if not image_filenames and total_image_count > 0:
                self._set_status(f"{total_image_count} image(s) trouvée(s) mais aucune ne correspond aux fichiers sélectionnés")
                self.page.update()
                return

        if not image_filenames:
            if len(all_folder_files) == 0:
                self._set_status("Le dossier est vide")
            else:
                self._set_status(f"Aucun fichier image valide trouvé dans le dossier (total : {len(all_folder_files)})")
            self.page.update()
            return

        valid_image_paths = [
            os.path.join(source_folder_path, f)
            for f in image_filenames
            if os.path.isfile(os.path.join(source_folder_path, f))
            and os.access(os.path.join(source_folder_path, f), os.R_OK)
        ]

        if not valid_image_paths:
            self._set_status(f"{len(image_filenames)} image(s) trouvée(s) mais aucune n'est accessible ou valide")
            self.page.update()
            return

        self.image_paths = valid_image_paths
        self.current_index = 0
        self.batch_mode = True
        self._id4_10x20_pending = None
        self._id4_pair_waiting = False
        self._id4_10x20_seq = 0

        # Dossier de commande nommé exactement d'après un format (ex.
        # "13x18", cf. Hub.pyw:_create_order_folder) : préselectionner ce
        # format évite de devoir le changer à la main pour chaque dossier
        # d'une commande à plusieurs tailles (retour user).
        folder_format = os.path.basename(os.path.normpath(source_folder_path))
        if folder_format in FORMATS:
            self.current_format = FORMATS[folder_format]
            self.current_format_label = folder_format
            if hasattr(self, 'format_radio_group'):
                self.format_radio_group.value = folder_format
                getattr(self, "sync_format_visibility", lambda: None)()

        self.load_image(preserve_orientation=False)



    # ================================================================ #
    #                      CALCUL DU RECADRAGE                         #
    # ================================================================ #
    def _compute_crop(self, target_w_px, target_h_px):
        """
        Calcule le recadrage de l'image courante pour le canevas principal.

        Raccourci vers `_compute_crop_with_canvas` en utilisant les
        paramètres du canevas principal (canvas_w, canvas_h, base_scale,
        offset_x, offset_y, scale).

        Parameters
        ----------
        target_w_px : int
            Largeur de l'image de sortie en pixels (résolution DPI).
        target_h_px : int
            Hauteur de l'image de sortie en pixels (résolution DPI).

        Returns
        -------
        PIL.Image.Image
            Image recadrée en mode RGB aux dimensions demandées.
        """

        return self._compute_crop_with_canvas(
            target_w_px, target_h_px,
            self.canvas_w, self.canvas_h,
            self.base_scale, self.offset_x, self.offset_y,
        )



    def _compute_crop_for_format(self, fmt_w_mm, fmt_h_mm, is_portrait):
        """
        Calcule le recadrage pour un format donné avec son propre ratio.

        Construit un canevas **virtuel** qui respecte le ratio du format
        cible tout en étant centré sur le même point de l'image que le
        canevas principal. Les offsets sont recalculés proportionnellement.

        Utilisé par la fonctionnalité « Formats multiples » pour exporter
        simultanément plusieurs formats différents depuis un seul point de
        vue « métier » (le centre de l'image vu à l'écran).

        Parameters
        ----------
        fmt_w_mm : float
            Largeur du format cible en mm.
        fmt_h_mm : float
            Hauteur du format cible en mm.
        is_portrait : bool
            True si l'export doit être en orientation portrait.

        Returns
        -------
        PIL.Image.Image
            Image recadrée en mode RGB aux dimensions du format cible (DPI).
        """

        if is_portrait:
            target_w_px = mm_to_pixels(fmt_w_mm)
            target_h_px = mm_to_pixels(fmt_h_mm)
        else:
            target_w_px = mm_to_pixels(fmt_h_mm)
            target_h_px = mm_to_pixels(fmt_w_mm)

        target_aspect_ratio = target_w_px / target_h_px
        available_width  = self.canvas_w
        available_height = self.canvas_h
        if available_width / available_height > target_aspect_ratio:
            virtual_canvas_height = available_height
            virtual_canvas_width  = available_height * target_aspect_ratio
        else:
            virtual_canvas_width  = available_width
            virtual_canvas_height = available_width / target_aspect_ratio

        virtual_base_scale = max(virtual_canvas_width / self.original_width, virtual_canvas_height / self.original_height)

        if self.base_scale > 0:
            image_space_offset_x = self.offset_x / (self.base_scale * self.scale)
            image_space_offset_y = self.offset_y / (self.base_scale * self.scale)
        else:
            image_space_offset_x = image_space_offset_y = 0.0
        virtual_offset_x = image_space_offset_x * virtual_base_scale * self.scale
        virtual_offset_y = image_space_offset_y * virtual_base_scale * self.scale

        return self._compute_crop_with_canvas(
            target_w_px, target_h_px,
            virtual_canvas_width, virtual_canvas_height,
            virtual_base_scale, virtual_offset_x, virtual_offset_y,
        )



    def _compute_crop_from_snapshot(self, snapshot):
        """
        Calcule le recadrage à partir d'un snapshot complet de l'état de la vue.

        Un snapshot est un dictionnaire sauvegardé par `add_extra_format`.
        Il contient toutes les informations nécessaires pour reproduire le
        cadrage exact tel qu'il était au moment de l'ajout :
        dimensions du canevas virtuel, base_scale, scale, offsets, rotation,
        format (dims), orientation, réglages actifs (is_bw, shadows, etc.).

        La méthode écrase temporairement `self.rotation` et `self.is_bw`
        avec les valeurs du snapshot puis les restaure après le calcul.

        Parameters
        ----------
        snapshot : dict
            Dictionnaire produit par `add_extra_format`. Clés utilisées :
            ``dims``, ``is_portrait``, ``rotation``, ``is_bw``,
            ``canvas_w``, ``canvas_h``, ``base_scale``, ``scale``,
            ``offset_x``, ``offset_y``.

        Returns
        -------
        PIL.Image.Image
            Image recadrée en mode RGB aux dimensions du format du snapshot.
        """

        format_dimensions = snapshot["dims"]
        is_portrait = snapshot["is_portrait"]
        fmt_w_mm, fmt_h_mm = format_dimensions
        if (snapshot.get("crop_mode", "resolution") == "ratio"
                or snapshot.get("label") == _REAL_KEY):
            _fw = fmt_w_mm if is_portrait else fmt_h_mm
            _fh = fmt_h_mm if is_portrait else fmt_w_mm
            if snapshot.get("label") == _CUSTOM_KEY:
                # Taille manuelle en % : pourcentages réels des dimensions
                # d'origine (100% = pleine largeur/hauteur), pas un ratio.
                # Pixels source réellement visibles dans le cadre : les
                # % ET le zoom compensatoire des bords étirés réduisaient
                # deux fois la taille (export illisible, retour user).
                _eff = snapshot["base_scale"] * max(snapshot["scale"], 1.0)
                target_w_px = max(1, round(snapshot["canvas_w"] / _eff
                                           * max(snapshot["scale"], 1.0)))
                target_h_px = max(1, round(snapshot["canvas_h"] / _eff
                                           * max(snapshot["scale"], 1.0)))
            else:
                _k = min(self.original_width / _fw, self.original_height / _fh)
                target_w_px = max(1, math.floor(_fw * _k))
                target_h_px = max(1, math.floor(_fh * _k))
            _zoom = max(snapshot["scale"], 1.0)  # zoom -> moins de pixels source visibles
            target_w_px = max(1, round(target_w_px / _zoom))
            target_h_px = max(1, round(target_h_px / _zoom))
        elif is_portrait:
            target_w_px = mm_to_pixels(fmt_w_mm)
            target_h_px = mm_to_pixels(fmt_h_mm)
        else:
            target_w_px = mm_to_pixels(fmt_h_mm)
            target_h_px = mm_to_pixels(fmt_w_mm)

        saved_rotation_angle = self.rotation
        saved_black_and_white = self.is_bw
        self.rotation = snapshot["rotation"]
        self.is_bw = snapshot.get("is_bw", False)



        # Si rembg n'était pas actif lors du snapshot mais l'est maintenant,
        # utiliser l'image originale (avant suppression du fond) pour ce format.
        saved_image_before_snapshot = None
        if not snapshot.get("rembg_active", False) and self.current_pil_image.mode == "RGBA" and self._rembg_original is not None:
            saved_image_before_snapshot = self.current_pil_image
            self.current_pil_image = self._rembg_original

        cropped_image = self._compute_crop_with_canvas(
            target_w_px, target_h_px,
            snapshot["canvas_w"], snapshot["canvas_h"],
            snapshot["base_scale"], snapshot["offset_x"], snapshot["offset_y"],
            scale_override=snapshot["scale"],
        )

        if saved_image_before_snapshot is not None:
            self.current_pil_image = saved_image_before_snapshot

        self.rotation = saved_rotation_angle
        self.is_bw = saved_black_and_white
        return cropped_image



    def _compute_crop_with_canvas(self, target_w_px, target_h_px,
                                   canvas_w, canvas_h, base_scale, offset_x, offset_y,
                                   scale_override=None):
        """
        Noyau du recadrage : calcule la transformation affine et l'applique.

        Algorithme
        ----------
        1. Calcule la transformation affine inverse (canvas → image source)
           en tenant compte du scale total, de la rotation et des offsets.
           La matrice affine 2×3 (à 6 paramètres) est passée directement à
           `Image.transform(..., Image.Transform.AFFINE, ...)` avec
           rééchantillonnage BICUBIC.
        2. Sur le résultat, applique la conversion N&B (`is_bw`).
        3. Aplatit le canal alpha sur fond blanc et retourne une image RGB.

        Note : les zones en dehors de l'image source apparaissent en blanc
        (fillcolor=(255,255,255,0) puis alpha composite à blanc).

        Parameters
        ----------
        target_w_px, target_h_px : int
            Dimensions de l'image de sortie en pixels.
        canvas_w, canvas_h : float
            Dimensions du canevas de référence en pixels écran.
        base_scale : float
            Scale de base calculé au chargement pour couvrir ce canevas.
        offset_x, offset_y : float
            Décalage de pan utilisateur en pixels écran.
        scale_override : float or None, optional
            Si fourni, écrase `self.scale` (utile pour les snapshots).

        Returns
        -------
        PIL.Image.Image
            Image recadrée en mode RGB.
        """

        active_zoom_scale = scale_override if scale_override is not None else self.scale
        view = image_ops.CropView(
            canvas_w=canvas_w, canvas_h=canvas_h, base_scale=base_scale,
            offset_x=offset_x, offset_y=offset_y, scale=active_zoom_scale,
            rotation=self.rotation, original_width=self.original_width,
            original_height=self.original_height,
            display_w=self.display_w, display_h=self.display_h,
        )
        return image_ops.compute_crop_with_canvas(
            self._mask_source(), target_w_px, target_h_px, view,
            is_bw=self.is_bw,
            rembg_erosion_pct=getattr(self, 'rembg_erosion_pct', 0.0),
            rembg_feather_pct=getattr(self, 'rembg_feather_pct', 0.0),
            rembg_bg_mode=getattr(self, 'rembg_bg_mode', 0),
            rembg_original=self._rembg_original,
        )

    # ================================================================ #
    #                       MODE FIT-IN                               #
    # ================================================================ #
    def _compute_fit_in(self, target_w_px, target_h_px):
        """
        Calcule l'image entière redimensionnée pour tenir dans le format
        cible, avec des bords blancs sur les 2 côtés les plus courts.

        Contrairement à `_compute_crop` (mode crop / remplissage), cette
        méthode utilise un scale ``min`` pour que l'image entière soit
        visible. La rotation est toujours 0 (ignorée). Délègue à
        `image_ops.compute_fit_in`.
        """

        return image_ops.compute_fit_in(
            self._mask_source(), target_w_px, target_h_px,
            self.original_width, self.original_height, is_bw=self.is_bw,
            rembg_erosion_pct=getattr(self, 'rembg_erosion_pct', 0.0),
            rembg_feather_pct=getattr(self, 'rembg_feather_pct', 0.0),
            rembg_bg_mode=getattr(self, 'rembg_bg_mode', 0),
            rembg_original=self._rembg_original,
        )



    # ================================================================ #
    #              AMÉLIORATION & AJUSTEMENTS                         #
    # ================================================================ #
    def _adaptive_enhance(self, input_image):
        """
        Améliore automatiquement les images sous-exposées ou ternes.

        Stratégie
        ---------
        1. Conversion en YCbCr pour travailler uniquement sur la luminance Y.
        2. Calcul de la luminance moyenne (`mean_y`).
        3. **Si l'image est déjà bien exposée** (mean_y ≥ 148) : seule la
           saturation est boostée de +32 % (ImageEnhance.Color × 1.32).
        4. **Sinon** :
           a. Correction gamma : exposant calculé pour ramener mean_y vers
              148 sans jamais dépasser +42 niveaux (limité à 0.60–0.95).
           b. Léger étirement des contrastes (percentiles 0.5 % / 99.5 %).
           c. Saturation boostée de +42 % (ImageEnhance.Color × 1.42).

        Note : cette méthode n'est plus exposée directement dans l'UI mais
        reste accessible pour compatibilité avec d'anciens snapshots.

        Parameters
        ----------
        input_image : PIL.Image.Image
            Image RGB à améliorer.

        Returns
        -------
        PIL.Image.Image
            Image RGB améliorée.
        """

        ycbcr_image = input_image.convert("YCbCr")
        y, cb, cr = ycbcr_image.split()
        luminance_array = np.array(y, dtype=np.float32)
        mean_luminance = luminance_array.mean()



        # Saturation toujours boostée, correction luminosité uniquement si image sombre
        if mean_luminance >= 148:
            return ImageEnhance.Color(input_image).enhance(1.32)



        # Correction gamma : ramène la moyenne vers 148 sans dépasser +42 unités
        target_luminance = min(148.0, mean_luminance + 42.0)
        gamma = math.log(target_luminance / 255.0) / math.log(max(mean_luminance, 1.0) / 255.0)
        gamma = max(0.60, min(0.95, gamma))  # Bornes de sécurité

        adjusted_luminance = np.power(luminance_array / 255.0, gamma) * 255.0



        # Léger étirement des contrastes (coupe 0.5 % à chaque extrémité)
        low_percentile  = np.percentile(adjusted_luminance, 0.5)
        high_percentile = np.percentile(adjusted_luminance, 99.5)
        if high_percentile > low_percentile:
            adjusted_luminance = (adjusted_luminance - low_percentile) * 255.0 / (high_percentile - low_percentile)
        adjusted_luminance = np.clip(adjusted_luminance, 0, 255).astype(np.uint8)

        adjusted_y_channel = Image.fromarray(adjusted_luminance, "L")
        enhanced_image = Image.merge("YCbCr", (adjusted_y_channel, cb, cr)).convert("RGB")
        return ImageEnhance.Color(enhanced_image).enhance(1.42)



    def _apply_adjustments(self, input_image):
        """
        Applique les réglages d'exposition, contraste et saturation.

        Les trois curseurs sont appliqués successivement dans l'ordre
        exposition → contraste → saturation.

        Exposition
            Implémentée via une LUT gamma-like (table de correspondance 256
            valeurs) : factor = 2^(exposure/100). +100 ≙ ×2 lumière,
            -100 ≙ ÷2 lumière. Application via numpy pour la performance.
        Contraste
            `ImageEnhance.Contrast(img).enhance(1.0 + contrast/100)` :
            0 = neutre, +20 = 1.2×, -20 = 0.8×.
        Saturation
            `ImageEnhance.Color(img).enhance(max(0, 1.0 + saturation/100))` :
            0 = image désaturée (gris), 100 = saturation doublée.

        Parameters
        ----------
        img : PIL.Image.Image
            Image en mode RGB ou convertible en RGB.

        Returns
        -------
        PIL.Image.Image
            Image RGB ajustée.
        """

        return image_ops.apply_adjustments(
            input_image, exposure=self.exposure, contrast=self.contrast,
            saturation=self.saturation, hue=self.hue,
            white_balance=self.white_balance, vibrance=self.vibrance,
        )



    def _apply_shadows(self, input_image, value):
        """Ombres : délègue à `image_ops.apply_shadows`."""

        return image_ops.apply_shadows(input_image, value)



    def _apply_highlights(self, input_image, value):
        """Hautes lumières : délègue à `image_ops.apply_highlights`."""

        return image_ops.apply_highlights(input_image, value)



    def _apply_hue(self, input_image, value):
        """Teinte : délègue à `image_ops.apply_hue`."""

        return image_ops.apply_hue(input_image, value)



    def _apply_white_balance(self, input_image, value):
        """Balance des blancs : délègue à `image_ops.apply_white_balance`."""

        return image_ops.apply_white_balance(input_image, value)

    # ================================================================ #
    #              RENDU (HISTOGRAMME & APERÇU)                       #
    # ================================================================ #
    def _render_histogram(self, preview_img):
        """Génère un histogramme de luminance (N&B) lisible pour l'exposition."""

        if not self.show_histogram:
            return

        histogram_width, histogram_height = RIGHT_COL_WIDTH, HISTOGRAM_HEIGHT
        luminance_array = np.asarray(preview_img.convert("L"), dtype=np.uint8)

        # Histogramme réel 256 bins (0..255) sur l'image affichée.
        counts_256 = np.bincount(luminance_array.ravel(), minlength=256)[:256].astype(np.float32)

        # Remap 256 bins -> largeur du widget sans interpolation continue,
        # pour ne pas inventer de valeurs dans des zones vides.
        if histogram_width < 256:
            counts = np.zeros(histogram_width, dtype=np.float32)
            mapped_x = (np.arange(256, dtype=np.int32) * histogram_width) // 256
            mapped_x = np.clip(mapped_x, 0, histogram_width - 1)
            np.add.at(counts, mapped_x, counts_256)
        elif histogram_width > 256:
            mapped_x = np.round(np.linspace(0, 255, histogram_width)).astype(np.int32)
            counts = counts_256[mapped_x]
        else:
            counts = counts_256.copy()

        # Échelle robuste : limite l'impact d'un pic extrême pour mieux lire
        # les valeurs intermédiaires, tout en gardant un histogramme intuitif.
        peak_reference = max(float(np.percentile(counts, 99.9)), 1.0)
        heights = np.clip((counts / peak_reference) * (histogram_height - 1), 0, histogram_height - 1)

        histogram_image = Image.new("RGBA", (histogram_width, histogram_height), (20, 20, 26, 255))
        draw = ImageDraw.Draw(histogram_image, "RGBA")
        baseline_y = histogram_height - 1
        # Tronque le bruit visuel de fond: les barres trop faibles sont ignorées.
        min_visible_height_px = 2.0
        for x in range(histogram_width):
            if counts[x] <= 0:
                continue
            if float(heights[x]) < min_visible_height_px:
                continue
            top_y = baseline_y - int(round(float(heights[x])))
            top_y = max(0, min(baseline_y, top_y))
            draw.line([(x, baseline_y), (x, top_y)], fill=(235, 235, 235, 220), width=1)
            draw.point((x, top_y), fill=(248, 248, 248, 245))

        histogram_pil_image = histogram_image.convert("RGB")
        png_buffer = io.BytesIO()
        histogram_pil_image.save(png_buffer, format="PNG")
        self.histogram_image.src = "data:image/png;base64," + base64.b64encode(png_buffer.getvalue()).decode()
        try:
            self.histogram_image.update()
        except Exception:
            pass



    def _render_preview(self, *, update_histogram: bool = True):
        """
        Génère et affiche la prévisualisation dans le canvas Flet.

        Pipeline de rendu
        -----------------
        1. Copie et aplatissement de l'alpha de `current_pil_image`.
        2. Redimensionnement rapide (BILINEAR) à `display_w` × `display_h`
           pour limiter la charge CPU lors des interactions.
        3. Conversion N&B si `is_bw` est actif.
        4. Application de `_apply_adjustments` (expo, contraste, saturation).
        5. Application des courbes ombres et hautes lumières si non nulles.
        6. Netteté via deux passes d'UnsharpMask si `is_sharpen` est actif.
        7. Conversion sRGB via `convert_to_srgb` (alignement colorimétrique
           avec l'export final).
        8. Sauvegarde JPEG qualité 88 dans un fichier temporaire nommé
           `_rc_<compteur>.jpg` dans `_preview_tmp_dir`.
           Un nom unique est nécessaire pour invalider le cache image de
           Flutter/Flet (le chemin doit changer à chaque mise à jour).
        9. Suppression du fichier précédent pour ne garder qu'un seul
           fichier sur disque à tout instant.

        Cette méthode est appelée à chaque modification d'un filtre ou
        lors du chargement d'une nouvelle image. Elle NE rafraîchit PAS
        `self.page` ; l'appelant le fait si nécessaire.
        """

        self._render_seq += 1
        payload = self._compute_preview_payload()
        if payload is None:
            return
        preview_src, preview_image = payload
        self.image_display.src = preview_src
        self.image_display.update()
        if update_histogram and self.show_histogram:
            self._render_histogram(preview_image)

    async def _render_preview_async(self) -> None:
        """`_render_preview` calculé hors du fil UI (après un traitement
        long, sous le voile) : l'interface ne gèle pas pendant le rendu."""
        shown = getattr(self, "_loaded_path", None)
        self._render_seq += 1
        payload = await asyncio.to_thread(self._compute_preview_payload)
        # Un aperçu fini après le passage à la photo suivante réaffichait
        # l'ancienne (retour user : photo 2 vue deux fois).
        if payload is None or shown != getattr(self, "_loaded_path", None):
            return
        self.image_display.src = payload[0]
        self.image_display.update()
        if self.show_histogram:
            self._render_histogram(payload[1])

    def _preview_max_px(self):
        """Résolution cible de l'aperçu, en px (côté le plus long).

        Calée sur la taille d'affichage réelle de l'image plutôt que sur la
        constante PREVIEW_MAX_PIXELS seule (cf. image_ops.preview_max_px,
        partagée avec Retouche photo.pyw).

        ponytail: le zoom (self.scale) n'entre pas dans le calcul — à 4×, on
        regarde toujours un aperçu rendu pour le 1×. Le prendre en compte
        obligerait à re-rendre l'original à chaque cran de molette ; à
        ajouter seulement si le cadrage fin au zoom fort le réclame.
        """
        if self._quick_preview:
            return PREVIEW_MAX_PIXELS
        return image_ops.preview_max_px(
            max(getattr(self, 'display_w', 0) or 0,
                getattr(self, 'display_h', 0) or 0),
            PREVIEW_MAX_PIXELS, CONSTANTS.PREVIEW_MAX_PIXELS_CEILING)

    def _compute_preview_payload(self):
        """Pipeline de rendu de l'aperçu -> (data URI JPEG, image sRGB
        pour l'histogramme), ou None si rien à rendre. Pur calcul PIL,
        aucun contrôle Flet touché : appelable depuis le thread d'aperçu
        live (_live_preview_loop) comme depuis le thread UI
        (_render_preview)."""
        if getattr(self, 'current_pil_image', None) is None:
            return None
        if not hasattr(self, 'display_w'):
            return None

        # Cacher l'image de base réduite pour la preview afin d'éviter de redimensionner
        # une image géante (plusieurs mégapixels) à chaque petit mouvement de curseur.
        # Comparaison par identité (is) et non par id() : un id est
        # réutilisable après garbage collection (préchargement d'images).
        base_cache = getattr(self, '_preview_base_cache', None)
        # La résolution cible entre dans la clé de cache : sans elle, un
        # redimensionnement de fenêtre garderait l'ancienne base réduite.
        max_px = self._preview_max_px()
        editor = getattr(self, '_mask_editor', None)
        stroke = getattr(self, '_stroke', None)
        if editor is not None:
            # Retouche du masque en cours : l'éditeur rejoue ses
            # opérations directement à la taille d'aperçu (rendu mis en
            # cache), plus le trait en cours de tracé.
            live = None
            if stroke is not None and stroke[2]:
                live = (stroke[0], stroke[1], list(stroke[2]))
                if self._mask_tool == 3:
                    live += ((160, 90, 230),)
            ratio = min(max_px / self.original_width,
                        max_px / self.original_height, 1.0)
            if live:
                # Pendant le tracé, demi-résolution (≈ 4× plus rapide) :
                # l'aperçu suit le pinceau, le rendu net revient au
                # relâchement.
                ratio *= 0.5
            preview_width = max(1, int(self.original_width * ratio))
            preview_height = max(1, int(self.original_height * ratio))
            preview_image = editor.compose((preview_width, preview_height),
                                           live)
            editor_key = (id(editor), editor.version,
                          len(live[2]) if live else 0)
        elif (isinstance(base_cache, dict)
                and base_cache.get("src") is self.current_pil_image
                and base_cache.get("max_px") == max_px):
            preview_image = base_cache["base"].copy()
            preview_width, preview_height = preview_image.size
        else:
            ratio = min(max_px / self.original_width,
                        max_px / self.original_height, 1.0)
            preview_width  = max(1, int(self.original_width  * ratio))
            preview_height = max(1, int(self.original_height * ratio))
            if self.current_pil_image.mode == "RGBA":
                # Couleurs et alpha réduits séparément : le resize RGBA de
                # PIL prémultiplie et noircit le fond retiré, que la vue
                # du masque doit montrer.
                preview_image = self.current_pil_image.convert(
                    "RGB").resize((preview_width, preview_height),
                                  Image.Resampling.BILINEAR)
                preview_image.putalpha(
                    self.current_pil_image.getchannel("A").resize(
                        (preview_width, preview_height),
                        Image.Resampling.BILINEAR))
            else:
                preview_image = self.current_pil_image.resize(
                    (preview_width, preview_height),
                    Image.Resampling.BILINEAR)
            self._preview_base_cache = {"src": self.current_pil_image,
                                        "max_px": max_px,
                                        "base": preview_image.copy()}
        if editor is None:
            editor_key = None
        
        if preview_image.mode == "RGBA":
            # Clé de cache : image source + taille d'affichage + format + paramètres de composition
            composite_cache_key = (
                id(self.current_pil_image), preview_width, preview_height,
                round(self.canvas_w), self.canvas_is_portrait,
                getattr(self, 'rembg_erosion_pct', 0.0),
                getattr(self, 'rembg_feather_pct', 0.0),
                getattr(self, 'rembg_bg_mode', 0),
                editor_key, getattr(self, '_mask_overlay', False),
            )
            if self._rembg_composite_cache is not None and self._rembg_composite_cache[0] == composite_cache_key:
                # Cache valide : réutiliser le composite sans recalculer
                preview_image = self._rembg_composite_cache[1].copy()
            else:
                # Érosion/adoucissement au format réduit — beaucoup plus rapide qu'à
                # pleine résolution. Le rayon est mis à l'échelle pour que la preview
                # corresponde au résultat final. L'échelle correcte est
                # canvas_w / target_w_px (affichage → export), et non
                # display_w / orig_w (qui sous-estime fortement pour les petits formats).
                preview_image = image_ops.refine_alpha(
                    preview_image, getattr(self, 'rembg_erosion_pct', 0.0),
                    getattr(self, 'rembg_feather_pct', 0.0))
                _bg_mode = getattr(self, 'rembg_bg_mode', 0)
                _blur_key = (id(self._rembg_original), preview_width,
                             preview_height)
                if getattr(self, '_mask_overlay', False):
                    background_layer = None
                elif _bg_mode == 0:
                    background_layer = Image.new("RGBA", preview_image.size, (255, 255, 255, 255))
                elif _bg_mode == 1:
                    background_layer = Image.new(
                        "RGBA", preview_image.size,
                        CONSTANTS.RECADRAGE_REMBG_BG_GRAY)
                else:
                    # Utiliser l'image originale (opaque) comme source du flou pour éviter
                    # les débordements noirs des pixels transparents (alpha=0 → noir en RGBA→RGB)
                    blur_source_image = self._rembg_original if self._rembg_original is not None else None
                    _blur_hit = getattr(self, '_blur_bg_cache', None)
                    if (blur_source_image is not None and _blur_hit
                            and _blur_hit[0] == _blur_key):
                        # Fond flou mis en cache : pendant un trait de
                        # pinceau, seul le masque change.
                        blurred_background = _blur_hit[1]
                    elif blur_source_image is not None:
                        blurred_background = blur_source_image.convert("RGB").resize((preview_width, preview_height), Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(radius=30))
                        self._blur_bg_cache = (_blur_key, blurred_background)
                    else:
                        white_background = Image.new("RGBA", preview_image.size, (255, 255, 255, 255))
                        blurred_background = Image.alpha_composite(white_background, preview_image).convert("RGB").filter(ImageFilter.GaussianBlur(radius=30))
                    background_layer = blurred_background.convert("RGBA")
                subject_mask = preview_image.getchannel("A")
                if background_layer is None:
                    preview_image = image_ops.mask_overlay(preview_image)
                else:
                    preview_image = Image.alpha_composite(
                        background_layer, preview_image).convert("RGB")
                preview_image.info["rembg_alpha"] = subject_mask
                self._rembg_composite_cache = (composite_cache_key, preview_image.copy())
        else:
            preview_image = preview_image.convert("RGB")

        if (getattr(self, '_mask_overlay', False)
                and "rembg_alpha" in preview_image.info):
            # Vue masque : contrôle du détourage, pas de l'image. Ni
            # réglages, ni netteté, ni conversions ICC (≈ 2 s sur un Pi,
            # à chaque trait) : le masque suit le pinceau sans attendre.
            jpeg_buffer = io.BytesIO()
            preview_image.save(jpeg_buffer, format="JPEG", quality=70)
            preview_src = ("data:image/jpeg;base64,"
                           + base64.b64encode(jpeg_buffer.getvalue()).decode())
            return preview_src, preview_image

        # Noir et blanc
        if self.is_bw:
            preview_image = ImageOps.grayscale(preview_image).convert("RGB")

        # Contraste, saturation, exposition
        unadjusted_image = preview_image
        preview_image = self._apply_adjustments(preview_image)

        # Ombres
        if self.shadows != 0:
            preview_image = self._apply_shadows(preview_image, self.shadows)

        # Hautes lumières
        if self.highlights != 0:
            preview_image = self._apply_highlights(preview_image, self.highlights)

        # Blancs / Noirs (points extrêmes)
        if getattr(self, 'whites', 0) != 0:
            preview_image = image_ops.apply_whites(preview_image, self.whites)
        if getattr(self, 'blacks', 0) != 0:
            preview_image = image_ops.apply_blacks(preview_image, self.blacks)
        # Le fond de remplacement d'un détourage n'est pas retouché
        preview_image = image_ops.keep_background(preview_image,
                                                  unadjusted_image)

        # Netteté
        if self.is_sharpen:
            preview_image = preview_image.filter(ImageFilter.UnsharpMask(radius=4, percent=13, threshold=0))
            preview_image = preview_image.filter(ImageFilter.UnsharpMask(radius=2, percent=21, threshold=0))
        
        # Conversion sRGB : aligner le preview sur l'image enregistrée
        preview_image = convert_to_srgb(preview_image, getattr(self, 'icc_profile', None))

        # Compensation écran (sRGB -> profil du moniteur) : APPLIQUÉE À
        # L'AFFICHAGE SEULEMENT — l'histogramme reçoit l'image sRGB non
        # compensée, et l'export n'est jamais touché. Sur un écran large
        # gamut (EIZO, dalles P3), Flutter affiche les pixels bruts : sans
        # cette étape, l'aperçu était nettement plus saturé qu'Aperçu/
        # Photos (retour user).
        display_image = image_ops.compensate_for_display(preview_image)

        # Encoder en mémoire — élimine l'I/O disque, invalide le cache Flutter via données uniques
        jpeg_buffer = io.BytesIO()
        display_image.save(jpeg_buffer, format="JPEG", quality=70)
        preview_src = ("data:image/jpeg;base64,"
                       + base64.b64encode(jpeg_buffer.getvalue()).decode())
        return preview_src, preview_image

    # ================================================================ #
    #        APERÇU LIVE PENDANT LE DRAG DES SLIDERS                   #
    # ================================================================ #
    def _live_preview_tick(self):
        """À appeler depuis les handlers on_change des sliders : rend
        l'aperçu en continu pendant le glissement, sur un thread dédié.
        « La dernière valeur gagne » : si les ticks arrivent plus vite que
        les rendus, les valeurs intermédiaires sont simplement sautées —
        jamais de file d'attente qui traîne derrière le curseur. Le rendu
        complet (avec histogramme) reste fait au relâchement par les
        handlers on_change_end existants."""
        with self._live_lock:
            self._live_req += 1
            if self._live_running:
                return
            self._live_running = True
        threading.Thread(target=self._live_preview_loop, daemon=True).start()

    def _live_preview_loop(self):
        while True:
            request_seen = self._live_req
            shown = getattr(self, "_loaded_path", None)
            try:
                payload = self._compute_preview_payload()
            except Exception:
                payload = None
            if payload is not None:
                preview_src = payload[0]

                async def _apply(src=preview_src, shown=shown):
                    if shown != getattr(self, "_loaded_path", None):
                        return
                    self.image_display.src = src
                    try:
                        self.image_display.update()
                    except Exception:
                        pass

                try:
                    self.page.run_task(_apply)
                except Exception:
                    pass
            with self._live_lock:
                if self._live_req == request_seen:
                    self._live_running = False
                    return
            time.sleep(0.03)   # ~30 fps max, laisse respirer le thread UI



    # ================================================================ #
    #                  NAVIGATION (PAN, ZOOM, ROTATION)                #
    # ================================================================ #


    # ================================================================ #
    #              GESTIONNAIRES DE GESTES                            #
    # ================================================================ #
    def on_pan_down(self, e):
        """Contact initial du clic — n'agit que si la pipette (mode
        Instantané) attend un clic, sinon laisse `on_pan_update` gérer le
        pan normal. Utilise `on_pan_down` (déclenché instantanément) et
        non `on_pan_start` : ce dernier n'est reconnu par Flutter qu'après
        un léger mouvement, donc sa position n'est déjà plus le point
        cliqué (retour user : la sélection tombait sur le sujet au lieu
        du fond cliqué).

        Ajoute ou retire de la sélection selon `self._pipette.sign`,
        piloté par le bouton bascule `pipette_sign_btn` (cf.
        `on_pipette_sign_toggle`) — PAS par le bouton de la souris : les
        événements clic droit (`on_secondary_tap_down`/`on_right_pan_*`)
        ne se déclenchent pas du tout dans cette version de Flet/Flutter
        combinés aux gestionnaires de pan existants (retour user, testé)."""

        if self._mask_tool:
            self._stroke_begin(e.local_position.x, e.local_position.y)
            return
        if not self._pipette.armed:
            return
        self._pipette_start = (e.local_position.x, e.local_position.y)
        self._pipette.start_drag()
        # Aperçu dès l'appui, à la tolérance courante : sans ça, rien ne
        # s'affichait avant le premier mouvement (retour user).
        self._pipette_drag_tick(self._pipette.live_tolerance())

    def _pipette_drag_tick(self, tol: int) -> None:
        """Commun aux glissés gauche/droit : affiche la tolérance live et
        déclenche un aperçu throttlé (cf. `_pipette_live_preview`)."""

        self._rembg_tolerance_label.value = f"Tol. {tol}"
        with contextlib.suppress(RuntimeError):  # retiré de la page
            self._rembg_tolerance_label.update()
        if self._pipette.try_start_live():
            px, py = self._pipette_start
            ix, iy = self._canvas_point_to_image(px, py)
            self.page.run_task(self._pipette_live_preview, ix, iy, tol)

    def on_pan_update(self, e):
        """Déplace l'image par glisser-déposer à la souris — ou, pipette
        armée, accumule la distance du glissé (= sensibilité du flood
        fill) et relance un aperçu en direct (throttlé : un seul recalcul
        à la fois, cf. `_pipette_live_preview`)."""
        if not self.image_paths or not hasattr(self, 'original_width'):
            return
        if self._mask_tool:
            self._stroke_move(e.local_position.x, e.local_position.y)
            return
        if self._pipette.armed:
            if self._pipette_start is not None:
                self._pipette_drag_tick(self._pipette.drag(e.local_delta.x))
            return
        self.offset_x += e.local_delta.x
        self.offset_y += e.local_delta.y
        self._clamp_offsets()
        self._update_transform()

    def on_pan_end(self, e=None):
        """Relâchement du clic-glissé pipette : fixe la graine (point de
        clic) et la tolérance (distance du glissé, +/- 50 % par 100 px),
        applique le résultat définitivement (ajoute ou retire selon
        `self._pipette.sign`) — la pipette reste armée pour enchaîner un
        nouveau clic-glissé (utile si le fond n'est pas d'un seul tenant,
        ex. de part et d'autre d'un bras)."""

        if self._mask_tool:
            self._stroke_end()
            return
        if not self._pipette.armed or self._pipette_start is None:
            return
        px, py = self._pipette_start
        ix, iy = self._canvas_point_to_image(px, py)
        self._pipette_start = None
        tol = self._pipette.end_drag()
        self.page.run_task(self._apply_pipette_pick, ix, iy, tol)

    def on_pan_cancel(self, e):
        """Clic sans mouvement : Flutter envoie pan_down puis
        pan_cancel (pas pan_end) — un simple clic au pinceau est un
        trait d'un point, et un simple clic pipette un pick à la
        tolérance courante : tous deux à valider comme un relâchement.
        La pipette ignorait ce cas : un clic seul n'appliquait rien, il
        fallait bouger un peu la souris (retour user)."""
        self.on_pan_end(e)

    def on_gesture_scroll(self, e):
        """
        Défilement molette / trackpad deux doigts :
          - mode normal (badge absent) → scroll vertical → zoom.
          - mode Tab    (badge visible) → scroll vertical → rotation.
        """

        if not self.image_paths or not hasattr(self, 'original_width'):
            return
        dy = e.scroll_delta.y
        if self._scroll_rotates:
            # Mode Tab : molette → rotation fine (±15° autour de
            # rotation_coarse, même logique que le slider).
            rotation_delta = dy * 0.005
            fine = max(-15.0, min(
                15.0, self.rotation_slider.value + rotation_delta))
            self.rotation_slider.value = fine
            self.rotation = self.rotation_coarse + fine
            self.rotation_slider.label = f"{self.rotation:.2f}°"
            self.rotation_slider.update()
        else:
            # Mode normal : molette → zoom
            if dy != 0:
                zoom_delta = -dy * 0.0002
                self.scale = max(1.0, min(10.0, self.scale * (1.0 + zoom_delta)))
                zoom_slider_val = min(self.scale, self.zoom_slider.max)
                self.zoom_slider.value = zoom_slider_val
                self.zoom_slider.label = f"{self.scale:.2f}×"
                self.zoom_slider.update()
        self._clamp_offsets()
        self.zoom_slider.value = min(self.scale, self.zoom_slider.max)
        self.zoom_slider.label = f"{self.scale:.2f}×"
        self.zoom_slider.update()
        self._update_transform()



    def _update_shift_badge(self):
        """Affiche un SnackBar indiquant le mode de défilement actif."""

        if self._scroll_rotates:
            msg = "Molette → Rotation activée"
        else:
            msg = "Molette → Zoom activé"
        self._set_status(msg)
        self.page.update()



    def on_rotation_update(self, e):
        """
        Gestionnaire du slider de rotation (pendant le glissement).

        Met à jour `self.rotation` et le label du slider immédiatement
        (opération légère, synchrone). Le rendu affine (`_clamp_offsets`
        + `_update_transform`) est limité à 60 fps via `_last_rotation_render`
        pour éviter de saturer la file de messages Flet sur les machines
        lentes. La prévisualisation PIL n'est pas re-générée ici.

        Parameters
        ----------
        e : ft.ControlEvent
            Événement Flet du slider ; `e.control.value` contient la
            valeur numérique courante en degrés (composante fine,
            −15°…+15°, indépendante de `rotation_coarse`).
        """

        if not self.image_paths or not hasattr(self, 'original_width'):
            return
        self.rotation = self.rotation_coarse + e.control.value
        e.control.label = f"{self.rotation:.2f}°"
        e.control.update()
        now = time.monotonic()
        if now - self._last_rotation_render < 1 / 30:
            return
        self._last_rotation_render = now
        self._clamp_offsets()
        self.zoom_slider.value = min(self.scale, self.zoom_slider.max)
        self.zoom_slider.label = f"{self.scale:.2f}×"
        self.zoom_slider.update()
        self._update_transform()



    def on_rotation_end(self, e):
        """Rafraîchit la prévisualisation et l'histogramme après la fin de la rotation."""

        if not self.image_paths or not hasattr(self, 'original_width'):
            return
        # Rotation = transform géométrique uniquement : ne pas relancer le rendu PIL.
        self._clamp_offsets()
        self._update_transform()



    def on_zoom_update(self, e):
        """
        Gestionnaire du slider de zoom (pendant le glissement).

        Met à jour `self.scale`, corrige les offsets proportionnellement
        et applique la transformation via les propriétés LayoutControl.
        """

        if not self.image_paths or not hasattr(self, 'original_width'):
            return
        target_scale = e.control.value
        previous_scale = self.scale
        self.scale = target_scale
        ratio = self.scale / previous_scale if previous_scale > 0 else 1.0
        if previous_scale != self.scale and abs(ratio - 1.0) > 1e-6:
            self.offset_x *= ratio
            self.offset_y *= ratio
        e.control.label = f"{self.scale:.2f}×"
        e.control.update()
        now = time.monotonic()
        if now - self._last_zoom_render < 1 / 30:
            return
        self._last_zoom_render = now
        self._clamp_offsets()
        e.control.value = min(self.scale, e.control.max)
        e.control.label = f"{self.scale:.2f}×"
        e.control.update()
        self._update_transform()



    def on_zoom_end(self, e):
        """Rafraîchit la prévisualisation et l'histogramme après la fin du zoom."""

        if not self.image_paths or not hasattr(self, 'original_width'):
            return
        # Zoom = transform géométrique uniquement : ne pas relancer le rendu PIL.
        self._clamp_offsets()
        self._update_transform()

    # ================================================================ #
    #              RÉINITIALISATIONS & SLIDERS                        #
    # ================================================================ #
    def _recompute_cover_for_coarse(self):
        """Recalcule base_scale / display_w / display_h pour que l'image
        couvre le canevas à zoom 1.00× EN TENANT COMPTE d'un quart de
        tour (rotation_coarse ±90°) : dans son repère natif, l'image
        "voit" alors un canevas dont largeur et hauteur sont permutées.

        Sans ça, après un bouton 90° + changement d'orientation, la
        géométrie restait calée sur les dimensions non tournées et
        l'image restait baladable à 1.00× (retour user). load_image
        remet toujours rotation_coarse à 0 : appelée seulement par les
        boutons 90° et reset_rotation.
        """
        if not getattr(self, "original_width", None):
            return
        quarter = round(self.rotation_coarse / 90.0) % 2 == 1
        seen_w = self.canvas_h if quarter else self.canvas_w
        seen_h = self.canvas_w if quarter else self.canvas_h
        sfw = seen_w / self.original_width
        sfh = seen_h / self.original_height
        self.base_scale = (min(sfw, sfh) if self.is_fit_in
                           else max(sfw, sfh))
        self.display_w = int(round(self.original_width * self.base_scale))
        self.display_h = int(round(self.original_height * self.base_scale))
        if not self.is_fit_in:
            self.display_w = max(self.display_w, math.ceil(seen_w) + 4)
            self.display_h = max(self.display_h, math.ceil(seen_h) + 4)
        self.image_display.width = self.display_w
        self.image_display.height = self.display_h

    def rotate_90(self, e, delta):
        """
        Tourne l'image de 90° dans un sens ou l'autre (boutons rapides
        au-dessus du bouton « Orientation »), en plus de la rotation
        fine du slider (−15° … +15°).

        N'agit que sur `rotation_coarse` : le slider (et sa valeur
        interne bornée à ±15°) n'est jamais touché ici, pour qu'un
        geste sur le slider juste après reste un ajustement fin normal
        au lieu de re-clamper depuis un total hors de sa plage (retour
        user : le slider "sautait" à 15° au premier contact).

        Parameters
        ----------
        e : ft.ControlEvent
            Événement du bouton (non utilisé directement).
        delta : float
            Angle ajouté à la rotation courante, en degrés (+90 ou
            -90 selon le bouton).
        """

        self.rotation_coarse = (
            (self.rotation_coarse + delta + 180.0) % 360.0 - 180.0)
        self.rotation = self.rotation_coarse + self.rotation_slider.value
        self.rotation_slider.label = f"{self.rotation:.2f}°"
        self.rotation_slider.update()
        if not self.image_paths or not hasattr(self, 'original_width'):
            return
        self._recompute_cover_for_coarse()
        self._clamp_offsets()
        self._update_transform()
        self._set_status(f"Rotation : {self.rotation:.0f}°")



    def reset_rotation(self, e):
        """
        Remet la rotation à zéro (0°).

        Remet à jour le slider, l'état interne, la transformation affine
        et rafraîchit la page.

        Parameters
        ----------
        e : ft.ControlEvent
            Événement Flet du bouton « 0° » (non utilisé directement).
        """

        self.rotation_coarse = 0.0
        self.rotation = 0.0
        self.rotation_slider.value = self.rotation
        self.rotation_slider.label = f"{self.rotation:.2f}°"
        self.rotation_slider.update()
        if not self.image_paths or not hasattr(self, 'original_width'):
            return
        self._recompute_cover_for_coarse()   # revient à la géométrie non tournée
        self._clamp_offsets()
        self._update_transform()
        self._set_status("Rotation réinitialisée à 0°")



    def reset_zoom(self, e):
        """Remet le zoom à 1× et réinitialise le pan (double-clic sur le slider)."""

        self.scale = 1.0
        self.offset_x = 0.0
        self.offset_y = 0.0
        self.zoom_slider.value = 1.0
        self.zoom_slider.label = "1.00×"
        self.zoom_slider.update()
        if not self.image_paths or not hasattr(self, 'original_width'):
            return
        self._update_transform()
        self._set_status("Zoom réinitialisé à 1× et pan réinitialisé")



    def _sync_slider_rows(self):
        """Resynchronise valeur affichée et couleur de piste des curseurs
        du panneau gauche après une remise à zéro."""
        for sync in getattr(self, "_slider_rows", []):
            sync()

    def _reset_slider(self, slider, attr, default_val, label_str):
        """Remet un slider de réglage à sa valeur par défaut et redéclenche le rendu."""

        setattr(self, attr, default_val)
        slider.value = default_val
        slider.label = label_str
        slider.active_color = WHITE
        slider.update()
        self._sync_slider_rows()
        self._render_preview()
        self.page.update()
        self._set_status("Slider réinitialisé")


    # ================================================================ #
    #                        TOGGLES & SWITCHES                        #
    # ================================================================ #
    def on_grid_toggle(self, e):
        """Active ou désactive la grille des tiers fixée au canevas."""

        self.show_grid = bool(e.control.value)
        for line in self._grid_lines:
            line.visible = self.show_grid
        self.page.update()



    def on_bw_toggle(self, e):
        """
        Active ou désactive le mode noir et blanc.

        Met à jour `is_bw` puis regénère la prévisualisation.

        Parameters
        ----------
        e : ft.ControlEvent
            Événement du Switch « Noir et blanc » ; `e.control.value` = bool.
        """

        self.is_bw = e.control.value
        self._render_preview()
        self.page.update()



    def on_fit_in_toggle(self, e):
        """
        Active ou désactive le mode Fit-in.

        En mode Fit-in, l'image entière tient dans le format choisi avec
        des bords blancs sur 2 côtés. La rotation est forcée à 0.
        Le pan et le zoom sont désactivés (l'image est trop petite pour
        déborder du canevas).

        Parameters
        ----------
        e : ft.ControlEvent
            Événement du Switch « Fit-in » ; `e.control.value` = bool.
        """

        self.is_fit_in = bool(e.control.value)
        if self.is_fit_in:
            self.rotation_coarse = 0.0
            self.rotation = 0.0
            self.rotation_slider.value = 0.0
            self.rotation_slider.label = "0.00°"
            self.rotation_slider.update()
        if self.image_paths:
            self.load_image(preserve_orientation=True)
        self.page.update()



    def on_white_border_toggle(self, e):
        self.white_border = bool(e.control.value)
        self.page.update()



    def on_crop_mode_change(self, e):
        """Bascule entre Résolution / Ratio.

        "Aucun" (pas de recadrage) a existé ici mais a été retiré : ce
        besoin est désormais couvert par Retouche photo.pyw. `crop_mode`
        garde néanmoins la valeur "none" en interne (cf. `load_image`,
        `export`) pour rester compatible avec d'anciens réglages
        sauvegardés qui l'utilisaient encore.

        En passant en mode Ratio, remet à zéro tous les réglages de
        retouche (contraste, saturation, ombres, etc. — ils n'ont pas
        le même sens qu'en recadrage libre) et, si le format actif est
        un format ID, décoche ID X4 10x20, ID X4 et la sauvegarde
        réseau (retour user : ces options n'ont plus lieu d'être une
        fois sorti du recadrage mm×DPI qui les pilote)."""
        idx = int(e.control.selected_index)
        self.crop_mode = ("resolution", "ratio")[max(0, min(1, idx))]
        if self.crop_mode == "ratio":
            self.reset_adjustments(None)
            if "ID" in self.current_format_label:
                self.border_id4 = False
                self.border_switch_ID4.value = False
                self.id4_10x20 = False
                self.id4_10x20_switch.value = False
                self.id4_10x20_switch.visible = False
                self.save_to_network = False
                self.network_switch.value = False
        if self.image_paths:
            self.load_image(preserve_orientation=True)
        else:
            self.page.update()



    def on_sharpen_toggle(self, e):
        """
        Active ou désactive le filtre de netteté (UnsharpMask).

        Le filtre est appliqué en deux passes (radius 4 puis radius 2) à
        la fois sur la prévisualisation et lors de l'export final.

        Parameters
        ----------
        e : ft.ControlEvent
            Événement du Switch « Netteté ».
        """

        self.is_sharpen = bool(e.control.value)
        self._render_preview()
        self.page.update()



    def on_rembg_model_change(self, e):
        """Portrait / général (index 0 = portrait)."""

        self.rembg_human_seg = int(e.control.selected_index) == 0
        self._rembg_session[0] = None
        self._rembg_session_u2net[0] = None



    def on_rembg_precise_change(self, e):
        """Sélection de départ : instantané (flood) / rapide (u2net)."""

        self._pipette_cancel()
        self.rembg_mode = 2 if int(e.control.selected_index) == 0 else 0
        self.pipette_sign_btn.visible = self.rembg_mode == 2
        with contextlib.suppress(RuntimeError):
            self.pipette_sign_btn.update()

    def on_canvas_secondary_tap(self, e):
        """Clic droit (simple clic, sans glisser) sur le canevas — bascule
        ajoute/retire. Le clic droit GLISSÉ (`on_right_pan_*`) ne se
        déclenchait pas du tout combiné aux gestionnaires de pan gauche
        existants (retour user), mais un simple clic droit ponctuel
        (`on_secondary_tap`, sans recognizer de glissé concurrent) est un
        geste plus isolé, qui a de bonnes chances de fonctionner — d'où
        ce bouton en secours si jamais ce n'est pas le cas."""

        if self.rembg_mode == 2:
            self.on_pipette_sign_toggle(e)

    def on_pipette_sign_toggle(self, e):
        """Bascule ajoute/retire (clic droit sur le canevas, cf.
        `on_canvas_secondary_tap`)."""

        self._pipette.toggle_sign()
        self._sync_pipette_sign_btn()

    def _sync_pipette_sign_btn(self) -> None:
        """Aligne le sélecteur sur `self._pipette.sign` (après bascule/reset)."""

        adding = self._pipette.sign == 1
        btn = self.pipette_sign_btn
        btn.icon = (ft.Icons.ADD_CIRCLE_OUTLINE if adding
                    else ft.Icons.REMOVE_CIRCLE_OUTLINE)
        btn.icon_color = GREEN if adding else RED
        btn.tooltip = ("Pipette : ajoute à la sélection (cliquer pour passer en retrait)"
                       if adding else
                       "Pipette : retire de la sélection (cliquer pour repasser en ajout)")
        # Bouton retiré avec la pipette (Instantané) : plus sur la page.
        with contextlib.suppress(RuntimeError):
            btn.update()



    def on_rembg_erosion_change(self, e):
        """Met à jour le % d'érosion pendant le drag (pas de rendu)."""

        self.rembg_erosion_pct = round(e.control.value, 1)



    def on_rembg_erosion_end(self, e):
        """Regénère la preview au relâchement du slider d'érosion."""

        self.rembg_erosion_pct = round(e.control.value, 1)
        self._render_preview()
        self.page.update()

    def on_rembg_feather_change(self, e):
        """Met à jour le % d'adoucissement pendant le drag (pas de rendu)."""

        self.rembg_feather_pct = round(e.control.value, 2)

    def on_rembg_feather_end(self, e):
        """Regénère la preview au relâchement du slider d'adoucissement."""

        self.rembg_feather_pct = round(e.control.value, 2)
        self._render_preview()
        self.page.update()



    def _pipette_cancel(self):
        """Désarme la pipette (mode Instantané) sans rien appliquer —
        appelé si l'utilisateur change de mode ou d'image pendant que la
        pipette attend un clic."""

        if self._pipette.armed:
            self._pipette.disarm()
            self.gesture_detector.mouse_cursor = ft.MouseCursor.MOVE

    def _canvas_point_to_image(self, px: float, py: float) -> tuple[int, int]:
        """Convertit un point du canevas (repère de `gesture_detector`,
        même origine que `image_container.left/top`) en coordonnées pixel
        de l'image ORIGINALE, en inversant pan + zoom + rotation appliqués
        par `_update_transform`."""

        cx = self.canvas_w / 2 + self.offset_x
        cy = self.canvas_h / 2 + self.offset_y
        dx, dy = px - cx, py - cy
        theta = -math.radians(self.rotation)
        rdx = dx * math.cos(theta) - dy * math.sin(theta)
        rdy = dx * math.sin(theta) + dy * math.cos(theta)
        eff_scale = self.base_scale * self.scale
        ix = self.original_width / 2 + rdx / eff_scale
        iy = self.original_height / 2 + rdy / eff_scale
        ix = max(0, min(self.original_width - 1, round(ix)))
        iy = max(0, min(self.original_height - 1, round(iy)))
        return ix, iy

    # ================================================================ #
    #           RETOUCHE DU MASQUE (PINCEAUX, GRABCUT)                 #
    # ================================================================ #
    def _mask_reset(self) -> None:
        """Oublie les retouches du masque (autre image, nouveau
        détourage, fond restauré)."""
        self._mask_editor = None
        self._mask_baked = None
        self._stroke = None
        self._rembg_composite_cache = None
        self._affine_ok_show()

    def _mask_rebase(self) -> None:
        """Le détourage a changé (pipette) : il devient le masque de
        départ de l'éditeur, les retouches déjà faites sont gardées."""
        editor = self._mask_editor
        img = self.current_pil_image
        if editor is not None and img is not None and img.mode == "RGBA":
            editor.rebase(np.asarray(img.getchannel("A")))
            self._mask_baked = None

    def _mask_get_editor(self):
        """Éditeur du masque courant, créé à la première retouche. Sans
        détourage préalable, toute l'image est sujet : les traits Soustraire
        ou Recalculer font le détourage."""
        editor = self._mask_editor
        if editor is not None:
            return editor
        img = self.current_pil_image
        if img is None or not hasattr(self, 'original_width'):
            return None
        base = (np.asarray(img.getchannel("A")) if img.mode == "RGBA"
                else None)
        if self._rembg_original is None:
            self._rembg_original = img
            self.current_pil_image = img.convert("RGBA")
            self.rembg_btn.selected = True
            try:
                self.rembg_btn.update()
            except Exception:
                pass
        editor = image_ops.MaskEditor(self._rembg_original, base)
        self._mask_editor = editor
        return editor

    def _mask_source(self):
        """Image à recadrer : `current_pil_image`, ou la version
        retouchée en pleine résolution (calculée une fois par état de
        l'éditeur) s'il y a des retouches."""
        img = self.current_pil_image
        editor = self._mask_editor
        if (editor is None or not editor.has_edits or img is None
                or img is self._rembg_original):
            return img
        baked = self._mask_baked
        if (baked is None or baked[0] is not editor
                or baked[1] != editor.version):
            baked = (editor, editor.version, editor.compose())
            self._mask_baked = baked
        return baked[2]

    def _canvas_to_image_f(self, px: float, py: float):
        """Comme `_canvas_point_to_image`, en flottants et sans borner :
        un trait peut commencer ou finir hors de l'image."""
        cx = self.canvas_w / 2 + self.offset_x
        cy = self.canvas_h / 2 + self.offset_y
        dx, dy = px - cx, py - cy
        theta = -math.radians(self.rotation)
        rdx = dx * math.cos(theta) - dy * math.sin(theta)
        rdy = dx * math.sin(theta) + dy * math.cos(theta)
        eff_scale = self.base_scale * self.scale
        return (self.original_width / 2 + rdx / eff_scale,
                self.original_height / 2 + rdy / eff_scale)

    def _stroke_begin(self, px: float, py: float) -> None:
        if not self.image_paths or not hasattr(self, 'original_width'):
            return
        if self._stroke_busy:
            return  # trait précédent encore en calcul
        if self._mask_get_editor() is None:
            return
        # Rayon fixé en pixels écran : même taille apparente quel que
        # soit le zoom, plus fin en zoomant pour les détails.
        radius = self._brush_px / max(1e-6, self.base_scale * self.scale)
        # Les pinceaux agissent sur le rouge (fond retiré) : Ajouter
        # l'étend, Soustraire le rend au sujet (keep).
        self._stroke = [self._mask_tool == 2, radius,
                        [self._canvas_to_image_f(px, py)]]
        self._brush_ring_move(px, py)
        self._live_preview_tick()

    def _stroke_move(self, px: float, py: float) -> None:
        stroke = self._stroke
        if stroke is None:
            return
        stroke[2].append(self._canvas_to_image_f(px, py))
        self._brush_ring_move(px, py)
        self._live_preview_tick()

    def _stroke_end(self) -> None:
        stroke, self._stroke = self._stroke, None
        editor = self._mask_editor
        if stroke is None or editor is None:
            return
        # Ajouter / Soustraire : GrabCut local, sans attente. Affiner :
        # modèle précis sur la seule zone peinte.
        engine = "cheveux" if self._mask_tool == 3 else "instant"
        op = editor.add_stroke(stroke[0], stroke[1], stroke[2], engine)
        self._mask_baked = None
        # Rendu final par le fil d'aperçu live : il est peut-être encore
        # en train de rendre le trait en cours, le dernier rendu gagne.
        self._live_preview_tick()
        if op is not None and engine == "cheveux":
            self._affine_ok_show()
        elif op is not None and engine != "brut":
            self._stroke_busy = True
            self.page.run_task(self._stroke_refine, editor, op)

    def _affine_ok_show(self) -> None:
        editor = self._mask_editor
        on = bool(editor is not None and editor.pending_affine())
        if self.affine_ok_btn.visible != on:
            self.affine_ok_btn.visible = on
            self.mask_tool_btn.visible = not on
            with contextlib.suppress(RuntimeError):  # retiré de la page
                self.affine_ok_btn.update()
                self.mask_tool_btn.update()

    async def _affine_ok(self) -> None:
        """Calcule tous les traits Affiner en attente, sous un voile."""
        editor = self._mask_editor
        if editor is None or self._stroke_busy:
            return
        ops = editor.pending_affine()
        segment = (functools.partial(self._stroke_segment, True)
                   if REMBG_AVAILABLE and image_ops.big_model_ok()
                   else None)
        veil_text = self.load_veil.content.controls[1]
        self._stroke_busy = True
        try:
            veil_text.value = "Affinage…"
            async with ui_helpers.slow_veil(
                    self.page, self.load_veil, delay=0.4):
                for op in ops:
                    await asyncio.to_thread(editor.refine_stroke, op,
                                            segment)
                if editor is self._mask_editor:
                    self._mask_baked = None
                    await self._render_preview_async()
        except Exception as ex:
            self._set_status(f"[ERREUR] affinage : {ex}")
        finally:
            veil_text.value = "Chargement de l'image…"
            self._stroke_busy = False
        self._affine_ok_show()
        if editor is self._mask_editor:
            self._mask_baked = None
            # Affinage confirmé : retour à Déplacer, vue normale.
            ui_helpers.seg_grid_set(self.mask_tool_btn, 0)
            self.mask_tool_btn.update()
            self.on_mask_tool_change(0)
            self._live_preview_tick()

    def _stroke_segment(self, precise: bool, image):
        """Modèle rembg sur le recadrage d'un trait (thread). Reprend
        la session du détourage si elle est déjà chargée."""
        key = ("precise" if precise else "fast",
               "human" if self.rembg_human_seg else "general")
        name = image_ops._REMBG_MODEL_ALIASES[key]
        holder = (self._rembg_session if precise
                  else self._rembg_session_u2net)
        cache = self._stroke_sessions
        if holder[0] is not None:
            cache[name] = holder[0]
        with contextlib.redirect_stderr(io.StringIO()):
            alpha = image_ops.rembg_alpha(
                image, precise=precise, human=self.rembg_human_seg,
                session_cache=cache)
        holder[0] = cache[name]
        return alpha

    async def _stroke_refine(self, editor, op) -> None:
        """Finition du trait qui vient d'être posé (cf.
        MaskEditor.refine_stroke) : modèle IA sur la seule zone du trait,
        sous le voile, aperçu rendu avant qu'il se lève."""
        engine = op["engine"]
        veil_text = self.load_veil.content.controls[1]
        try:
            if engine == "instant":
                await asyncio.to_thread(editor.refine_stroke, op)
            elif engine == "cheveux":
                segment = (functools.partial(self._stroke_segment, True)
                           if REMBG_AVAILABLE and image_ops.big_model_ok()
                           else None)
                veil_text.value = "Affinage…"
                async with ui_helpers.slow_veil(
                        self.page, self.load_veil, delay=0.4):
                    await asyncio.to_thread(editor.refine_stroke, op,
                                            segment)
                    if editor is self._mask_editor:
                        self._mask_baked = None
                        await self._render_preview_async()
                return
            elif not REMBG_AVAILABLE:
                self._set_status("[ERREUR] rembg non installé — trait "
                                 "appliqué brut")
            else:
                segment = functools.partial(self._stroke_segment,
                                            engine == "precis")
                veil_text.value = "Retouche du masque…"
                async with ui_helpers.slow_veil(
                        self.page, self.load_veil, delay=0):
                    await asyncio.to_thread(editor.refine_stroke, op,
                                            segment)
                    if editor is self._mask_editor:
                        self._mask_baked = None
                        await self._render_preview_async()
                return
        except Exception as ex:
            self._set_status(f"[ERREUR] pinceau : {ex}")
        finally:
            veil_text.value = "Chargement de l'image…"
            self._stroke_busy = False
        if editor is self._mask_editor:
            self._mask_baked = None
            self._live_preview_tick()

    def _brush_ring_move(self, px: float, py: float) -> None:
        ring = self._brush_ring
        r = self._brush_px
        ring.width = ring.height = 2 * r
        ring.left, ring.top = px - r, py - r
        ring.border = ft.Border.all(
            2, (RED, RED, GREEN, VIOLET)[self._mask_tool])
        ring.visible = True
        try:
            ring.update()
        except Exception:
            pass

    def _brush_ring_hide(self) -> None:
        if self._brush_ring.visible:
            self._brush_ring.visible = False
            try:
                self._brush_ring.update()
            except Exception:
                pass

    def on_canvas_hover(self, e):
        if self._mask_tool:
            self._brush_ring_move(e.local_position.x, e.local_position.y)

    def on_canvas_exit(self, e):
        self._brush_ring_hide()

    def on_mask_tool_change(self, tool: int):
        """Déplacer / Ajouter / Soustraire : en mode pinceau, le glissé
        peint au lieu de déplacer l'image (la molette zoome toujours)."""
        self._mask_tool = tool
        self.brush_size_slider.active_color = (RED, RED, GREEN,
                                               VIOLET)[tool]
        self._brush_px = self._brush_sizes[tool == 3]
        self.brush_size_slider.value = self._brush_px
        self.brush_size_slider.update()
        if tool:
            self._pipette_cancel()
            self.gesture_detector.mouse_cursor = ft.MouseCursor.PRECISE
        else:
            self.gesture_detector.mouse_cursor = ft.MouseCursor.MOVE
            self._brush_ring_hide()
        # Vue masque avec les pinceaux, vue normale avec Déplacer ; le
        # bouton de vue reste libre entre-temps. Rendu hors du fil UI.
        if self._mask_overlay != bool(tool):
            self._set_mask_overlay(bool(tool))
            self._live_preview_tick()
        self.page.update()

    def on_brush_size_change(self, e):
        self._brush_px = int(e.control.value)
        self._brush_sizes[self._mask_tool == 3] = self._brush_px

    def _set_mask_overlay(self, on: bool) -> None:
        self._mask_overlay = on
        btn = self.mask_overlay_btn
        btn.icon = ft.Icons.LAYERS if on else ft.Icons.LAYERS_OUTLINED
        btn.icon_color = RED if on else LIGHT_GREY
        btn.tooltip = "Vue normale" if on else "Voir le masque"

    def on_mask_overlay_toggle(self, e):
        self._set_mask_overlay(not self._mask_overlay)
        self.page.update()
        self._live_preview_tick()

    def on_mask_undo(self, e):
        editor = self._mask_editor
        if (editor is None or self._stroke is not None
                or self._stroke_busy or not editor.undo()):
            return
        self._mask_baked = None
        self._set_status("Retouche du masque annulée")
        self._affine_ok_show()
        self.page.update()
        self._live_preview_tick()

    async def on_mask_recalc(self, e):
        """GrabCut guidé par les traits Ajouter/Soustraire (≈ 1 s, thread)."""
        editor = self._mask_get_editor()
        if editor is None or self._stroke_busy:
            return
        self.mask_recalc_btn.disabled = True
        veil_text = self.load_veil.content.controls[1]
        veil_text.value = "Recalcul du masque…"
        try:
            async with ui_helpers.slow_veil(self.page, self.load_veil):
                done = await asyncio.to_thread(editor.grabcut)
                if done:
                    self._mask_baked = None
                    await self._render_preview_async()
            if done:
                self._set_status("[OK] Masque recalculé — Ctrl+Z pour "
                                 "annuler")
            else:
                self._set_status("Rien à recalculer : aucun trait ne "
                                 "contredit le masque")
        except Exception as ex:
            self._set_status(f"[ERREUR] recalcul du masque : {ex}")
        finally:
            veil_text.value = "Chargement de l'image…"
            self.mask_recalc_btn.disabled = False
            self.page.update()

    async def _pipette_live_preview(self, ix: int, iy: int, tolerance: int) -> None:
        """Aperçu en direct pendant le glissé : calcule le flood fill du
        point courant, le combine (cf. `image_ops.FloodPipette.combine`)
        au masque déjà accumulé sans encore le persister — `on_pan_end`/
        `_apply_pipette_pick` fait la version définitive. Throttlé par
        le verrou `live_busy`, déjà posé par `_pipette.try_start_live()`
        (appelant, synchrone — cf. sa docstring pour la raison)."""

        my_gen = self._pipette.live_gen = self._pipette.live_gen + 1
        try:
            source = self._rembg_original or self.current_pil_image
            # Même résolution que la validation (_apply_pipette_pick) :
            # depuis le passage à cv2, le flood fill lui-même est
            # négligeable devant la réduction PIL, et 1500 px ne coûte pas
            # plus cher que 900. L'aperçu du glissé montre donc exactement
            # le masque qui sera appliqué.
            new_mask = await asyncio.to_thread(
                image_ops.flood_background_mask, source, (ix, iy),
                tolerance=tolerance, max_px=1500)
            if my_gen != self._pipette.live_gen:
                return  # un pick s'est terminé / un glissé plus récent a démarré entretemps
            combined = self._pipette.combine(new_mask)
            if combined is not None:
                self.current_pil_image = image_ops.compose_bg_alpha(source, combined)
                self._mask_rebase()
                self._render_preview()
                self.page.update()
        except Exception:
            pass  # un aperçu raté pendant le glissé n'est pas bloquant, cf. _apply_pipette_pick
        finally:
            self._pipette.live_busy = False

    async def _apply_pipette_pick(self, ix, iy, tolerance: int) -> None:
        """Version définitive du flood fill pipette : persiste le masque
        combiné (cf. `image_ops.FloodPipette.commit`) et laisse la
        pipette armée pour enchaîner un autre clic-glissé.

        `ix = None` : passe automatique depuis les coins et les bords, sans
        clic (cf. `_auto_border_pick`)."""

        source = self._rembg_original or self.current_pil_image
        seed = None if ix is None else (ix, iy)
        self._set_status("Détourage instantané…", processing=True)
        self.page.update()
        try:
            new_mask = await asyncio.to_thread(
                image_ops.flood_background_mask, source, seed,
                tolerance=tolerance, max_px=1500)
            # L'aperçu reste affiché pendant le calcul ; s'il est encore
            # en vol, il ne doit plus repasser par-dessus le résultat.
            self._pipette.live_gen += 1
            bg_mask = self._pipette.commit(new_mask)
            self._rembg_original = source
            if bg_mask is not None:
                self.current_pil_image = image_ops.compose_bg_alpha(source, bg_mask)
                self._mask_rebase()
                self.rembg_btn.selected = True
                # Un pick qui ne ramène presque rien annonçait quand même
                # "[OK] Fond supprimé" : rien ne distinguait un détourage
                # réussi d'un clic tombé sur une zone isolée. Le seuil est
                # volontairement bas — 0,5 % de l'image, soit une tache de
                # la taille d'un timbre sur un 24x36.
                if new_mask.mean() < 0.005:
                    self._set_status(
                        f"Zone quasi vide (tol. {tolerance}) — glissez vers "
                        "la droite pour élargir, ou cliquez ailleurs")
                elif seed is None:
                    self._set_status(
                        f"[OK] Fond détouré depuis les bords (tol. "
                        f"{tolerance}) — cliquez pour compléter, recliquer "
                        "sur le bouton pour restaurer")
                else:
                    self._set_status(
                        "[OK] Fond supprimé — glissez pour ajouter/retirer, recliquer pour restaurer")
            else:
                self.current_pil_image = source
                self._mask_reset()
                self.rembg_btn.selected = False
                self._set_status("Rien à retirer — glissez d'abord pour ajouter une sélection")
            self._rembg_tolerance_label.value = f"Tol. {tolerance}"
        except Exception as ex:
            self._set_status(f"[ERREUR] détourage : {ex}")
        finally:
            await self._render_preview_async()
            self.page.update()



    def on_rembg_bg_change(self, e):
        """Fond blanc / gris clair / flou."""

        self.rembg_bg_mode = int(e.control.selected_index)
        self._render_preview()
        self.page.update()



    async def on_rembg(self, e):
        """
        Bouton toggle de suppression du fond (``self.rembg_mode`` :
        0 = rapide/u2net, 2 = instantané/flood fill sans IA — pour fond
        studio quasi uniforme, cf. ``on_rembg_precise_change``).

        Comportement toggle
        -------------------
        * **Premier clic** (icône grise → violette) :
            Sauvegarde ``current_pil_image`` dans ``_rembg_original``, lance
            le traitement IA et remplace ``current_pil_image`` par le résultat
            RGBA. Le statut affiche ``[OK] Fond supprimé — recliquer pour
            restaurer``.
        * **Deuxième clic** (icône violette → grise) :
            Restaure ``_rembg_original`` dans ``current_pil_image`` sans
            relancer rembg. Rapide et réversible à tout moment.
        * Au chargement d'une nouvelle image, ``_rembg_original`` est remis
          à ``None`` et le bouton repasse en gris.

        Pipeline asynchrone
        -------------------
        Le calcul rembg (bloquant) est délégué à un thread pool via
        ``asyncio.to_thread(_do_rembg)``. Les mises à jour UI (``_render_preview``,
        ``page.update``) s'exécutent ensuite sur la boucle asyncio principale
        de Flet, garantissant un rafraîchissement immédiat sans avoir à
        utiliser des threads secondaires ou des callbacks explicites.

        Modèle IA
        ---------
        ``u2net_human_seg`` (Humain) ou ``u2net`` (Général), téléchargé
        automatiquement dans ``~/.u2net/`` à la première utilisation. La
        session est mise en cache dans ``self._rembg_session_u2net[0]``
        pour éviter de recharger le modèle à chaque clic.

        Sélection rapide / instantanée
        ------------------------------
        Voir ``on_rembg_precise_change`` (``self.rembg_mode``). Le modèle
        précis (birefnet) ne sert qu'à la finition des traits.

        Fond de remplacement
        --------------------
        ``current_pil_image`` reste en mode RGBA après traitement. L'aplatissement
        sur fond blanc (255,255,255) ou gris
        (CONSTANTS.RECADRAGE_REMBG_BG_GRAY) est effectué à la volée dans
        ``_render_preview`` et à l'export, selon ``self.rembg_bg_mode``
        (0=blanc, 1=gris, 2=flou).

        Parameters
        ----------
        e : ft.ControlEvent
            Événement du bouton icône (``on_click``).
        """

        if self.rembg_mode != 2 and not REMBG_AVAILABLE:
            self._set_status("[ERREUR] rembg non installé — pip install rembg onnxruntime")
            return
        if self.current_pil_image is None:
            self._set_status("[ERREUR] aucune image chargée")
            return



        # Pipette armée mais aucun pick encore appliqué : rien à
        # restaurer, ce clic annule juste l'armement.
        if self._pipette.armed and not self.rembg_btn.selected:
            self._pipette_cancel()
            self._set_status("Pipette désarmée")
            self.page.update()
            return

        # Deuxième clic : restaurer TOUT le masque accumulé (pas juste le
        # dernier pick ajouté/retiré) — retour user : un clic doit tout
        # annuler d'un coup, pas se figer d'abord en un état intermédiaire.
        if self.rembg_btn.selected and self._rembg_original is not None:
            self._pipette_cancel()
            self.current_pil_image = self._rembg_original
            self._rembg_original = None
            self._mask_reset()
            self._pipette.reset()
            self._sync_pipette_sign_btn()
            self.rembg_btn.selected = False
            self._set_status("Fond restauré")
            self._render_preview()
            self.page.update()
            return

        if self.rembg_mode == 2:
            # Mode instantané : arme la pipette, le flood fill part du
            # prochain clic-glissé sur l'image (cf. on_pan_down/_end).
            self._pipette.arm()
            self.gesture_detector.mouse_cursor = ft.MouseCursor.PRECISE
            if CONSTANTS.RECADRAGE_FLOOD_AUTO_BORDER:
                # Cas dominant en direct avec un client : photo d'identité
                # sur fond quasi blanc, qui touche les quatre bords. Une
                # passe automatique depuis les coins et les bords donne le
                # détourage sans le moindre clic ; la pipette reste armée
                # pour compléter à la main si besoin. Sans ça, cette voie
                # de flood_background_mask (seed_xy=None) n'était jamais
                # utilisée par l'interface.
                self._set_status("Détourage instantané…", processing=True)
                self.page.update()
                self.page.run_task(self._apply_pipette_pick, None, None,
                                   self._pipette.tolerance)
                return
            self._set_status("Cliquez sur le fond et glissez pour ajuster la sensibilité…")
            self.page.update()
            return

        self.rembg_btn.disabled = True
        self._set_status("Suppression du fond en cours…", processing=True)
        self.page.update()



        def _do_rembg():
            try:  # DLL CUDA/cuDNN des paquets pip nvidia-* (sinon repli CPU)
                import contextlib, io, onnxruntime
                with contextlib.redirect_stdout(io.StringIO()):  # avertissement torch cu12/cu13 bénin
                    onnxruntime.preload_dlls()
            except Exception:
                pass
            from rembg import remove as _rembg_remove
            # Sélection rapide : u2net (birefnet ne sert qu'à la finition
            # des traits, cf. _stroke_segment).
            model_name = ("u2net_human_seg" if self.rembg_human_seg
                          else "u2net")
            sess = image_ops.rembg_session(self._rembg_u2net_cache,
                                           model_name)
            source_rgb = self.current_pil_image.convert("RGB")
            with contextlib.redirect_stderr(io.StringIO()):
                result = _rembg_remove(source_rgb, session=sess)
            # Pixels d'origine + alpha IA : la découpe de rembg met le
            # fond à noir, qui réapparaissait en élargissant le masque
            # ou au pinceau Ajouter.
            source_rgb.putalpha(image_ops.crisp_alpha(
                source_rgb, result.getchannel("A")))
            return source_rgb

        veil_text = self.load_veil.content.controls[1]
        veil_text.value = "Détourage en cours…"
        try:
            async with ui_helpers.slow_veil(self.page, self.load_veil):
                result = await asyncio.to_thread(_do_rembg)
                self._rembg_original = self.current_pil_image
                self.current_pil_image = result
                self._mask_reset()
                # Aperçu rendu sous le voile : le détourage est affiché
                # dès qu'il se lève.
                await self._render_preview_async()
            self.rembg_btn.selected = True
            self._set_status("[OK] Fond supprimé — recliquer pour restaurer")
        except Exception as ex:
            self._set_status(f"[ERREUR] rembg : {ex}")
            self._render_preview()
        finally:
            veil_text.value = "Chargement de l'image…"
            self.rembg_btn.disabled = False
            self.page.update()



    def on_network_toggle(self, e):
        """
        Active ou désactive la sauvegarde des planches ID ×4 sur le réseau.

        Quand activé, les planches ID ×4 sont sauvegardées dans le dossier
        réseau `z2026` (NAS DiskStation) plutôt que dans le dossier source.
        Le chemin réseau est adapté automatiquement selon le système
        d'exploitation (Windows : UNC, macOS/Linux : point de montage).

        Parameters
        ----------
        e : ft.ControlEvent
            Événement du Switch « Sauver sur réseau ».
        """

        self.save_to_network = bool(e.control.value)



    def on_border_toggle_polaroid(self, e):
        """
        Active / désactive le cadre Polaroid.

        Place la photo 10x10 centrée avec des marges blanches égales
        sur un fond 127×152 mm (format Polaroid classique).
        Mutuellement exclusif avec le mode 13x10.

        Parameters
        ----------
        e : ft.ControlEvent
            Événement du Switch « Polaroid ».
        """

        self.border_polaroid = bool(e.control.value)
        self.page.update()



    def on_border_toggle_id2(self, e):
        """
        Active / désactive la planche ID ×2 (deux photos d'identité
        sur un tirage 10x10).

        Mutuellement exclusif avec la planche ID ×4 : activer ID X2
        désactive automatiquement ID X4.

        Parameters
        ----------
        e : ft.ControlEvent
            Événement du Switch « ID X2 ».
        """

        self.border_id2 = bool(e.control.value)
        if self.border_id2:
            self.border_id4 = False
            self.border_switch_ID4.value = False
            self.page.update()



    def on_border_toggle_id4(self, e):
        """
        Active / désactive la planche ID ×4 (quatre photos d'identité
        sur un tirage 10x13, espacées de 5 mm).

        Mutuellement exclusif avec la planche ID ×2 : activer ID X4
        désactive automatiquement ID X2.

        Parameters
        ----------
        e : ft.ControlEvent
            Événement du Switch « ID X4 ».
        """

        self.border_id4 = bool(e.control.value)
        if self.border_id4:
            self.border_id2 = False
            self.border_switch_ID2.value = False
        self.id4_10x20_switch.visible = self.border_id4
        self.page.update()



    def on_id4_10x20_toggle(self, e):
        """Active / désactive le format 10x20 pour la planche ID ×4."""
        self.id4_10x20 = bool(e.control.value)



    # Label uniquement (pendant le glissement)
    def on_shadows_label(self, e):
        """
        Mise à jour du label du slider Ombres pendant le glissement.

        Met à jour `self.shadows` et le label affiché sur le slider
        sans regénérer la prévisualisation (pour la fluidité du drag).
        Le rendu n'est déclenché qu'au relâchement via `on_shadows_end`.

        Parameters
        ----------
        e : ft.ControlEvent
            Événement Flet du slider.
        """

        self.shadows = e.control.value
        e.control.label = str(int(self.shadows))
        e.control.active_color = ORANGE if self.shadows else WHITE
        e.control.update()
        self._live_preview_tick()



    # Rendu au relâchement
    def on_shadows_end(self, e):
        """
        Rendu complet de la prévisualisation au relâchement du slider Ombres.

        Parameters
        ----------
        e : ft.ControlEvent
            Événement de fin de glissement (`on_change_end`).
        """

        self.shadows = e.control.value
        self._render_preview()
        self.page.update()



    def on_highlights_label(self, e):
        """
        Mise à jour du label du slider Hautes Lumières pendant le glissement.

        Même logique que `on_shadows_label` : mise à jour visuelle seule,
        pas de rendu.

        Parameters
        ----------
        e : ft.ControlEvent
            Événement Flet du slider.
        """

        self.highlights = e.control.value
        e.control.label = str(int(self.highlights))
        e.control.active_color = ORANGE if self.highlights else WHITE
        e.control.update()
        self._live_preview_tick()



    def on_highlights_end(self, e):
        """
        Rendu complet de la prévisualisation au relâchement du slider
        Hautes Lumières.

        Parameters
        ----------
        e : ft.ControlEvent
            Événement de fin de glissement (`on_change_end`).
        """

        self.highlights = e.control.value
        self._render_preview()
        self.page.update()



    def on_whites_label(self, e):
        """Mise à jour du label du slider Blancs pendant le glissement
        (aperçu live, rendu complet au relâchement)."""
        self.whites = e.control.value
        e.control.label = str(int(self.whites))
        e.control.active_color = ORANGE if self.whites else WHITE
        e.control.update()
        self._live_preview_tick()

    def on_whites_end(self, e):
        """Rendu complet au relâchement du slider Blancs."""
        self.whites = e.control.value
        self._render_preview()
        self.page.update()

    def on_blacks_label(self, e):
        """Mise à jour du label du slider Noirs pendant le glissement
        (aperçu live, rendu complet au relâchement)."""
        self.blacks = e.control.value
        e.control.label = str(int(self.blacks))
        e.control.active_color = ORANGE if self.blacks else WHITE
        e.control.update()
        self._live_preview_tick()

    def on_blacks_end(self, e):
        """Rendu complet au relâchement du slider Noirs."""
        self.blacks = e.control.value
        self._render_preview()
        self.page.update()

    def on_contrast_label(self, e):
        """
        Mise à jour du label du slider Contraste pendant le glissement.

        Parameters
        ----------
        e : ft.ControlEvent
            Événement Flet du slider.
        """

        self.contrast = e.control.value
        e.control.label = str(int(self.contrast))
        e.control.active_color = ORANGE if self.contrast else WHITE
        e.control.update()
        self._live_preview_tick()



    def on_contrast_end(self, e):
        """
        Rendu complet de la prévisualisation au relâchement du slider Contraste.

        Parameters
        ----------
        e : ft.ControlEvent
            Événement de fin de glissement.
        """

        self.contrast = e.control.value
        self._render_preview()
        self.page.update()



    def on_saturation_label(self, e):
        """
        Mise à jour du label du slider Saturation pendant le glissement.

        Parameters
        ----------
        e : ft.ControlEvent
            Événement Flet du slider.
        """

        self.saturation = e.control.value
        e.control.label = str(int(self.saturation))
        e.control.active_color = GREEN if self.saturation else WHITE
        e.control.update()
        self._live_preview_tick()



    def on_saturation_end(self, e):
        """
        Rendu complet de la prévisualisation au relâchement du slider Saturation.

        Parameters
        ----------
        e : ft.ControlEvent
            Événement de fin de glissement.
        """

        self.saturation = e.control.value
        self._render_preview()
        self.page.update()



    def on_exposure_label(self, e):
        """
        Mise à jour du label du slider Exposition pendant le glissement.

        Parameters
        ----------
        e : ft.ControlEvent
            Événement Flet du slider.
        """

        self.exposure = e.control.value
        e.control.label = str(int(self.exposure))
        e.control.active_color = ORANGE if self.exposure else WHITE
        e.control.update()
        self._live_preview_tick()



    def on_exposure_end(self, e):
        """
        Rendu complet de la prévisualisation au relâchement du slider Exposition.

        Parameters
        ----------
        e : ft.ControlEvent
            Événement de fin de glissement.
        """

        self.exposure = e.control.value
        self._render_preview()
        self.page.update()



    def on_vibrance_label(self, e):
        """Mise à jour du label du slider Vibrance pendant le glissement."""
        self.vibrance = e.control.value
        e.control.label = str(int(self.vibrance))
        e.control.active_color = GREEN if self.vibrance else WHITE
        e.control.update()
        self._live_preview_tick()

    def on_vibrance_end(self, e):
        """Rendu complet au relâchement du slider Vibrance."""
        self.vibrance = e.control.value
        self._render_preview()
        self.page.update()

    def on_hue_label(self, e):
        """Mise à jour du label du slider Teinte pendant le glissement."""
        self.hue = e.control.value
        e.control.label = str(int(self.hue))
        e.control.active_color = GREEN if self.hue else WHITE
        e.control.update()
        self._live_preview_tick()



    def on_hue_end(self, e):
        """Rendu complet au relâchement du slider Teinte."""
        self.hue = e.control.value
        self._render_preview()
        self.page.update()



    def on_wb_label(self, e):
        """Mise à jour du label du slider Balance des blancs pendant le glissement."""
        self.white_balance = e.control.value
        e.control.label = str(int(self.white_balance))
        e.control.active_color = GREEN if self.white_balance else WHITE
        e.control.update()
        self._live_preview_tick()



    def on_wb_end(self, e):
        """Rendu complet au relâchement du slider Balance des blancs."""
        self.white_balance = e.control.value
        self._render_preview()
        self.page.update()



    def reset_shadows(self, e):
        """
        Réinitialise simultanément les sliders Ombres et Hautes Lumières à 0.

        Remet à jour les valeurs internes, les labels affichés et les
        valeurs des widgets Flet, puis regénère la prévisualisation.

        Parameters
        ----------
        e : ft.ControlEvent
            Événement du bouton de réinitialisation (non utilisé directement).
        """

        self.shadows = 0.0
        self.shadows_slider.value = 0.0
        self.shadows_slider.label = "0"
        self.shadows_slider.active_color = WHITE
        self.shadows_slider.update()
        self.highlights = 0.0
        self.highlights_slider.value = 0.0
        self.highlights_slider.label = "0"
        self.highlights_slider.active_color = WHITE
        self.highlights_slider.update()
        self._render_preview()
        self.page.update()
        self._set_status("Ombres et Hautes Lumières remises à 0")



    def reset_adjustments(self, e):
        """Remet tous les réglages à zéro (bouton « Tout à 0 »)."""

        self.contrast = 0.0
        self.contrast_slider.value = 0.0
        self.contrast_slider.label = "0"
        self.contrast_slider.active_color = WHITE
        self.contrast_slider.update()
        self.saturation = 0.0
        self.saturation_slider.value = 0.0
        self.saturation_slider.label = "0"
        self.saturation_slider.active_color = WHITE
        self.saturation_slider.update()
        self.exposure = 0.0
        self.exposure_slider.value = 0.0
        self.exposure_slider.label = "0"
        self.exposure_slider.active_color = WHITE
        self.exposure_slider.update()
        self.shadows = 0.0
        self.shadows_slider.value = 0.0
        self.shadows_slider.label = "0"
        self.shadows_slider.active_color = WHITE
        self.shadows_slider.update()
        self.highlights = 0.0
        self.highlights_slider.value = 0.0
        self.highlights_slider.label = "0"
        self.highlights_slider.active_color = WHITE
        self.highlights_slider.update()
        self.whites = 0.0
        self.whites_slider.value = 0.0
        self.whites_slider.label = "0"
        self.whites_slider.active_color = WHITE
        self.whites_slider.update()
        self.blacks = 0.0
        self.blacks_slider.value = 0.0
        self.blacks_slider.label = "0"
        self.blacks_slider.active_color = WHITE
        self.blacks_slider.update()
        self.vibrance = 0.0
        self.vibrance_slider.value = 0.0
        self.vibrance_slider.label = "0"
        self.vibrance_slider.active_color = WHITE
        self.vibrance_slider.update()
        self.hue = 0.0
        self.hue_slider.value = 0.0
        self.hue_slider.label = "0"
        self.hue_slider.active_color = WHITE
        self.hue_slider.update()
        self.white_balance = 0.0
        self.white_balance_slider.value = 0.0
        self.white_balance_slider.label = "0"
        self.white_balance_slider.active_color = WHITE
        self.white_balance_slider.update()
        # La netteté restait active après un "Tout à 0" / passage en
        # mode ratio (qui appelle ce même reset) : seul réglage jamais
        # remis à zéro avec les autres (retour user).
        self.is_sharpen = False
        self.sharpen_switch.value = False
        self.sharpen_switch.update()
        self._sync_slider_rows()
        self._render_preview()
        self.page.update()
        self._set_status("Tous les réglages remis à 0")



    def reset_to_defaults(self, e):
        """Restaure les réglages à leurs valeurs par défaut (tels qu'au démarrage)."""

        self.contrast = float(CONSTANTS.RECADRAGE_DEFAULT_CONTRAST)
        self.contrast_slider.value = self.contrast
        self.contrast_slider.label = str(CONSTANTS.RECADRAGE_DEFAULT_CONTRAST)
        self.contrast_slider.active_color = ORANGE if self.contrast else WHITE
        self.contrast_slider.update()
        self.saturation = float(CONSTANTS.RECADRAGE_DEFAULT_SATURATION)
        self.saturation_slider.value = self.saturation
        self.saturation_slider.label = str(CONSTANTS.RECADRAGE_DEFAULT_SATURATION)
        self.saturation_slider.active_color = GREEN if self.saturation else WHITE
        self.saturation_slider.update()
        self.exposure = float(CONSTANTS.RECADRAGE_DEFAULT_EXPOSURE)
        self.exposure_slider.value = self.exposure
        self.exposure_slider.label = str(CONSTANTS.RECADRAGE_DEFAULT_EXPOSURE)
        self.exposure_slider.active_color = ORANGE if self.exposure else WHITE
        self.exposure_slider.update()
        self.shadows = float(CONSTANTS.RECADRAGE_DEFAULT_SHADOWS)
        self.shadows_slider.value = self.shadows
        self.shadows_slider.label = str(CONSTANTS.RECADRAGE_DEFAULT_SHADOWS)
        self.shadows_slider.active_color = ORANGE if self.shadows else WHITE
        self.shadows_slider.update()
        self.highlights = float(CONSTANTS.RECADRAGE_DEFAULT_HIGHLIGHTS)
        self.highlights_slider.value = self.highlights
        self.highlights_slider.label = str(CONSTANTS.RECADRAGE_DEFAULT_HIGHLIGHTS)
        self.highlights_slider.active_color = ORANGE if self.highlights else WHITE
        self.highlights_slider.update()
        # Blancs/Noirs : pas de valeur par défaut CONSTANTS, neutre = 0
        self.whites = 0.0
        self.whites_slider.value = 0.0
        self.whites_slider.label = "0"
        self.whites_slider.active_color = WHITE
        self.whites_slider.update()
        self.blacks = 0.0
        self.blacks_slider.value = 0.0
        self.blacks_slider.label = "0"
        self.blacks_slider.active_color = WHITE
        self.blacks_slider.update()
        self.vibrance = float(CONSTANTS.RECADRAGE_DEFAULT_VIBRANCE)
        self.vibrance_slider.value = self.vibrance
        self.vibrance_slider.label = str(CONSTANTS.RECADRAGE_DEFAULT_VIBRANCE)
        self.vibrance_slider.active_color = GREEN if self.vibrance else WHITE
        self.vibrance_slider.update()
        self.hue = float(CONSTANTS.RECADRAGE_DEFAULT_HUE)
        self.hue_slider.value = self.hue
        self.hue_slider.label = str(CONSTANTS.RECADRAGE_DEFAULT_HUE)
        self.hue_slider.active_color = GREEN if self.hue else WHITE
        self.hue_slider.update()
        self.white_balance = float(CONSTANTS.RECADRAGE_DEFAULT_WHITE_BALANCE)
        self.white_balance_slider.value = self.white_balance
        self.white_balance_slider.label = str(CONSTANTS.RECADRAGE_DEFAULT_WHITE_BALANCE)
        self.white_balance_slider.active_color = GREEN if self.white_balance else WHITE
        self.white_balance_slider.update()
        self._sync_slider_rows()
        self._render_preview()
        self.page.update()
        self._set_status("Réglages par défaut restaurés")

    # ================================================================ #
    #                  FORMAT & ORIENTATION                           #
    # ================================================================ #
    def _edge_drag(self, e, side):
        """Glisser un bord : seule la poignée suit la souris ; le canevas
        n'est recalculé qu'au relâchement (e=None) — recaler à chaque
        mouvement était trop lent (retour user)."""
        acc = self.__dict__.setdefault("_edge_acc", {"dx": 0.0, "dy": 0.0})
        handle = {"right": self._edge_handle_r, "left": self._edge_handle_l,
                  "bottom": self._edge_handle_b,
                  "top": self._edge_handle_t}[side]
        if e is not None and not (acc["dx"] or acc["dy"]):
            # Début du glissé : positions de référence.
            self._edge_img0 = (self.image_container.left or 0,
                               self.image_container.top or 0)
        if e is not None:
            dx = e.local_delta.x if side in ("left", "right") else 0.0
            dy = e.local_delta.y if side in ("top", "bottom") else 0.0
            acc["dx"] += dx
            acc["dy"] += dy
            handle.left = (handle.left or 0) + dx
            handle.top = (handle.top or 0) + dy
            # Aperçu : le canevas rétrécit bêtement avec le bord (pas de
            # recalage) ; agrandir ne se voit qu'au relâchement.
            sign = -1 if side in ("left", "top") else 1
            if side in ("left", "right"):
                cut = max(0.0, min(self.canvas_w - 4, -sign * acc["dx"]))
                self.canvas_container.width = self.canvas_w - cut
                if side == "left":
                    m = self._edge_base("left")
                    self.canvas_container.left = m + cut
                    self.image_container.left = (self._edge_img0[0] - cut)
            else:
                cut = max(0.0, min(self.canvas_h - 4, -sign * acc["dy"]))
                self.canvas_container.height = self.canvas_h - cut
                if side == "top":
                    m = self._edge_base("top")
                    self.canvas_container.top = m + cut
                    self.image_container.top = (self._edge_img0[1] - cut)
            self.canvas_stack.update()
            return
        if not (acc["dx"] or acc["dy"]):
            return
        delta = ft.Offset(acc["dx"], acc["dy"])
        acc.update(dx=0.0, dy=0.0)
        self._on_resize_edge(types.SimpleNamespace(local_delta=delta), side)
        if (self.canvas_container.width != self.canvas_w
                or self.canvas_container.height != self.canvas_h):
            self._refit_canvas()  # bord au maximum : annule l'aperçu

    def _edge_base(self, side):
        """Marge réservée autour du canevas (cf. update_canvas_size)."""
        return self._OUTLINE_GAP + self._EDGE_THICK

    def _on_resize_edge(self, e, side):
        """Glisser un bord (`side` = 'left'/'right'/'top'/'bottom') du
        canevas en mode Ratio + Personnalisé : ajuste Largeur/Hauteur (%)
        en direct, ET compense offset_x/offset_y pour que le bord OPPOSÉ
        reste ancré à la même position sur la photo (retour user : sans
        ça, agrandir/rétrécir % recentrait le cadrage sur la photo au
        lieu de ne bouger QUE le bord tiré — impossible de couper
        uniquement un bord de scan visible d'un seul côté). Recale la
        géométrie via `_refit_canvas` (pas de redécodage — même
        mécanisme que le redimensionnement de fenêtre)."""
        if self.crop_mode != 'ratio' or self.current_format_label != _CUSTOM_KEY:
            return
        # Image encore en chargement (très grand fichier, retour user) :
        # on ignore le geste plutôt que de planter.
        if not getattr(self, 'original_width', 0):
            return
        axis = 'w' if side in ('left', 'right') else 'h'
        if self.canvas_is_portrait:
            width_field, height_field = self.custom_w_field, self.custom_h_field
        else:
            width_field, height_field = self.custom_h_field, self.custom_w_field
        field = width_field if axis == 'w' else height_field
        canvas_dim = self.canvas_w if axis == 'w' else self.canvas_h
        if canvas_dim <= 0:
            return
        try:
            current_pct = float((field.value or "").strip())
        except ValueError:
            current_pct = 100.0
        raw_delta = e.local_delta.x if axis == 'w' else e.local_delta.y
        # Bord "de départ" (gauche/haut) : glisser vers l'extérieur (delta
        # négatif) agrandit le cadrage — signe inverse du bord "d'arrivée"
        # (droite/bas), où glisser vers l'extérieur (delta positif) agrandit.
        sign = -1 if side in ('left', 'top') else 1
        delta_px = sign * raw_delta
        new_pct = max(0.5, min(100.0, current_pct + delta_px / canvas_dim * current_pct))
        if new_pct == current_pct:
            return
        field.value = f"{new_pct:.1f}"
        try:
            w = float(self.custom_w_field.value)
            h = float(self.custom_h_field.value)
        except (TypeError, ValueError):
            return
        if w <= 0 or h <= 0:
            return
        self.current_format = (w, h)

        # Ancre l'image-espace du bord opposé AVANT le recalage (canvas_w/h
        # et base_scale changent tous les deux avec %, cf. update_canvas_size).
        orig_dim = (self.original_width if axis == 'w'
                   else self.original_height)
        old_canvas_dim = canvas_dim
        eff_scale_old = self.base_scale * self.scale
        old_offset = self.offset_x if axis == 'w' else self.offset_y
        if eff_scale_old <= 0:
            self._refit_canvas()
            return
        if side in ('right', 'bottom'):
            anchor_img = (((orig_dim * eff_scale_old - old_canvas_dim) / 2
                          - old_offset) / eff_scale_old)
        else:
            anchor_img = (((old_canvas_dim + orig_dim * eff_scale_old) / 2
                          - old_offset) / eff_scale_old)

        # L'autre axe garde la même zone de la photo : le canevas se
        # réagrandit au changement de proportions, donc on zoome d'autant
        # (retour user : sinon le cadrage regagnait de la place).
        other_canvas_old = self.canvas_h if axis == 'w' else self.canvas_w
        other_offset_old = self.offset_y if axis == 'w' else self.offset_x
        other_extent_img = other_canvas_old / eff_scale_old

        self._refit_canvas()

        other_canvas_new = self.canvas_h if axis == 'w' else self.canvas_w
        if not self.is_fit_in and self.base_scale > 0:
            self.scale = max(1.0, min(10.0, other_canvas_new
                                      / (other_extent_img * self.base_scale)))
        new_canvas_dim = self.canvas_w if axis == 'w' else self.canvas_h
        eff_scale_new = self.base_scale * self.scale
        other_offset_new = other_offset_old * eff_scale_new / eff_scale_old
        if axis == 'w':
            self.offset_y = other_offset_new
        else:
            self.offset_x = other_offset_new
        if side in ('right', 'bottom'):
            new_offset = ((orig_dim * eff_scale_new - new_canvas_dim) / 2
                         - anchor_img * eff_scale_new)
        else:
            new_offset = ((new_canvas_dim + orig_dim * eff_scale_new) / 2
                         - anchor_img * eff_scale_new)
        if axis == 'w':
            self.offset_x = new_offset
        else:
            self.offset_y = new_offset
        self._clamp_offsets()
        self._update_transform()

    def change_ratio(self, e=None):
        """
        Change le format d'impression actif et met à jour l'interface.

        Déclenché par le RadioGroup de sélection du format. Cette méthode :
          1. Met à jour `current_format` et `current_format_label`.
          2. Affiche / masque les switches de bordure et planches spéciales
             (13x15, 20x24, 13x10, Polaroid, ID X2, ID X4, réseau) selon
             le format choisi.
          3. Recalcule la taille du canevas.
          4. Recharge l'image courante en préservant l'orientation.

        Parameters
        ----------
        e : ft.ControlEvent or None
            Événement du RadioGroup ; `e.control.value` = clé du dict FORMATS.
        """

        if e.control.value == _REAL_KEY:
            self.current_format_label = _REAL_KEY
            self.current_format = self._real_dims()
            # Orientation de la photo, pas celle du cadre précédent
            # (sinon Taille réelle gardait un recadrage, retour user).
            if hasattr(self, "original_width"):
                self.canvas_is_portrait = (self.original_height
                                           >= self.original_width)
            self.update_canvas_size()
            if self.image_paths:
                self.load_image(preserve_orientation=True)
            return
        if e.control.value == _CUSTOM_KEY:
            self.current_format_label = _CUSTOM_KEY
            # Lire les champs si déjà initialisés
            try:
                w = float((self.custom_w_field.value or "").strip())
                h = float((self.custom_h_field.value or "").strip())
                if w > 0 and h > 0:
                    if getattr(self, 'custom_unit', 'mm') == 'px':
                        w = w * 25.4 / DPI
                        h = h * 25.4 / DPI
                    self.current_format = (w, h)
            except (ValueError, AttributeError):
                self.current_format = self.custom_format
            # Masquer tous les switches spéciaux
            for sw in [
                self.border_switch_polaroid, self.border_switch_ID2,
                self.border_switch_ID4, self.id4_10x20_switch,
                self.network_switch,
            ]:
                sw.visible = False
            if self.custom_panel is not None:
                self.custom_panel.visible = True
            self.update_canvas_size()
            if self.image_paths:
                self.load_image(preserve_orientation=True)
            return

        if self.custom_panel is not None:
            self.custom_panel.visible = True
        self.current_format = FORMATS[e.control.value]
        self.custom_format = self.current_format
        getattr(self, "sync_format_visibility", lambda: None)()
        try:
            self.current_format_label = e.control.value
        except Exception:
            pass
        if "10x10" in self.current_format_label:
            self.border_switch_polaroid.visible = True
            self.border_switch_ID2.visible = False
            self.border_switch_ID2.value = False
            self.border_switch_ID4.visible = False
            self.border_switch_ID4.value = False
            self.network_switch.visible = False
            self.id4_10x20_switch.visible = False
        elif "ID" in self.current_format_label:
            self.border_switch_ID2.visible = True
            self.border_switch_ID4.visible = True
            self.id4_10x20_switch.visible = self.border_id4
            self.network_switch.visible = True
            self.sharpen_switch.value = True
            self.border_switch_polaroid.visible = False
            self.border_switch_polaroid.value = False
            self.border_polaroid = False
        else:
            # USA : X2 et réseau cochés d'office (visa), à décocher pour
            # les aimants & co (retour user).
            is_usa = self.current_format_label == "USA"
            self.border_switch_ID2.visible = is_usa
            self.border_switch_ID2.value = self.border_id2 = is_usa
            if is_usa:
                self.save_to_network = self.network_switch.value = True
            self.border_switch_ID4.visible = False
            self.border_switch_ID4.value = False
            self.network_switch.visible = self.current_format_label == "USA"
            self.id4_10x20_switch.visible = False
            self.border_switch_polaroid.visible = False
            self.border_switch_polaroid.value = False
            self.border_polaroid = False
        self.update_canvas_size()
        if self.image_paths:
            self.load_image(preserve_orientation=True)



    def toggle_orientation(self, e):
        """
        Bascule l'orientation du canevas entre portrait et paysage.

        Inverse `canvas_is_portrait`, recalcule les dimensions du canevas
        et recharge l'image courante. Met à jour la visibilité des switches
        selon le format actif.

        Raccourci clavier : Cmd+Backspace (macOS) / Suppr (Windows, Linux).

        Parameters
        ----------
        e : ft.ControlEvent or ft.KeyboardEvent
            Événement déclencheur (bouton ou clavier).
        """

        self.canvas_is_portrait = not self.canvas_is_portrait
        self.update_canvas_size()
        if self.image_paths:
            self.load_image(preserve_orientation=True)

        self.border_switch_polaroid.visible = True if "10x10" in self.current_format_label else False
        self.border_switch_ID2.visible = "ID" in self.current_format_label or self.current_format_label == "USA"
        self.border_switch_ID4.visible = True if "ID" in self.current_format_label else False
        self.id4_10x20_switch.visible = True if "ID" in self.current_format_label and self.border_id4 else False
        self.network_switch.visible = "ID" in self.current_format_label or self.current_format_label == "USA"



    # ================================================================ #
    #                  FORMATS MULTIPLES & EXEMPLAIRES                 #
    # ================================================================ #
    def increment_copies(self, e):
        """
        Incrémente le compteur d'exemplaires (à l'infini).

        Chaque exemplaire produit un fichier supplémentaire lors de
        l'export (préfixe ``NX_`` dans le nom du fichier où N est le
        nombre d'exemplaires).

        Parameters
        ----------
        e : ft.ControlEvent
            Événement du bouton « + ».
        """

        self.copies_count += 1
        self.copies_text.value = str(self.copies_count)
        self.page.update()



    def decrement_copies(self, e):
        """
        Décrémente le compteur d'exemplaires (minimum 1).

        Parameters
        ----------
        e : ft.ControlEvent
            Événement du bouton « − ».
        """

        if self.copies_count > 1:
            self.copies_count -= 1
        self.copies_text.value = str(self.copies_count)
        self.page.update()



    def _snapshot_current(self):
        """État complet du cadrage courant (cf. `add_extra_format`)."""

        label = self.current_format_label
        dims = self.current_format
        is_portrait = self.canvas_is_portrait
        snapshot = {
            "label": label,
            "dims": dims,
            "is_portrait": is_portrait,
            "canvas_w": self.canvas_w,
            "canvas_h": self.canvas_h,
            "base_scale": self.base_scale,
            "scale": self.scale,
            "offset_x": self.offset_x,
            "offset_y": self.offset_y,
            "rotation": self.rotation,
            "copies": self.copies_count,
            "is_bw": self.is_bw,
            "is_sharpen": self.is_sharpen,
            "enhance_toggle": False,
            "fit_in": self.is_fit_in,
            "shadows": self.shadows,
            "highlights": self.highlights,
            "whites": getattr(self, 'whites', 0.0),
            "blacks": getattr(self, 'blacks', 0.0),
            "contrast": self.contrast,
            "saturation": self.saturation,
            "exposure": self.exposure,
            "hue": self.hue,
            "white_balance": self.white_balance,
            "vibrance": self.vibrance,
            "rembg_active": self.rembg_btn.selected,
            "crop_mode": getattr(self, 'crop_mode', 'resolution'),
        }
        return snapshot



    def _extra_formats_for_export(self):
        """Formats multiples + cadrage courant, sans devoir presser « + » sur
        le dernier (sinon il était ignoré dès qu'un format était déjà listé).
        Pas de doublon si le dernier « + » correspond déjà au cadrage."""

        extra = [dict(s) for s in self.extra_formats]
        if extra:
            cur = self._snapshot_current()
            # Tout compte (N&B, réglages…) sauf les exemplaires, remis à 1
            # par « + », et la taille du canevas (fenêtre redimensionnée).
            skip = {"copies", "canvas_w", "canvas_h", "base_scale"}
            if any(cur[k] != extra[-1][k] for k in cur.keys() - skip):
                extra.append(cur)
        return extra

    def add_extra_format(self, e):
        """
        Enregistre un snapshot du cadrage courant dans la liste des formats
        multiples (`extra_formats`).

        Un snapshot est un dictionnaire qui capture l'état complet de la
        vue à cet instant : format, orientation, dimensions du canevas,
        base_scale, scale, offsets, rotation, réglages actifs (N&B, netteté,
        ombres, hautes lumières, contraste, saturation, exposition, etc.).

        Après l'ajout :
          - L'affichage de la liste des formats est mis à jour.
          - Le compteur d'exemplaires est remis à 1.
          - Tous les filtres (N&B, ombres, hautes lumières, contraste,
            saturation, exposition) sont remis à zéro pour préparer le
            prochain cadrage.

        À la validation (`validate_and_next`), tous les snapshots de
        `extra_formats` seront exportés en plus du cadrage principal.

        Parameters
        ----------
        e : ft.ControlEvent
            Événement du bouton « Ajouter le format courant ».
        """

        snapshot = self._snapshot_current()
        self.extra_formats.append(snapshot)
        self._update_extra_formats_display()
        # Remettre uniquement le compteur d'exemplaires à 1 pour le prochain format
        self.copies_count = 1
        self.copies_text.value = "1"
        self.page.update()



    def clear_extra_formats(self, e):
        """
        Vide la liste des formats multiples (extra_formats).

        Met à jour l'affichage de la liste et rafraîchit la page.

        Parameters
        ----------
        e : ft.ControlEvent
            Événement du bouton « Vider la liste ».
        """

        self.extra_formats.clear()
        self._update_extra_formats_display()
        self.page.update()



    def _update_extra_formats_display(self):
        """
        Met à jour le texte récapitulatif des formats multiples.

        Pour chaque snapshot de `extra_formats`, génère une chaîne courte
        du type ``2X 10x15 P 2en1 N&B S+20 HL-10 C+5 Sat+30 E+15``
        indiquant le nombre d'exemplaires, le format, l'orientation, et les
        réglages non nuls actifs. Les snapshots sont joints par « + ».

        Met à jour `extra_formats_display.value` (affiché dans l'UI).
        Si la liste est vide, affiche « — ».
        """

        if self.extra_formats:
            parts = []
            for s in self.extra_formats:
                lbl = s["label"].split()[0]
                copies = s.get("copies", 1)
                parts.append(f"{copies}X {lbl}")
            self.extra_formats_display.value = " + ".join(parts)
        else:
            self.extra_formats_display.value = "—"



    # ================================================================ #
    #                            ACTIONS                               #
    # ================================================================ #
    # ================================================================ #
    #            EXPORT EN ARRIÈRE-PLAN (file FIFO, 1 thread)          #
    # ================================================================ #
    def _ensure_export_worker(self):
        if self._export_thread is not None:
            return
        self._export_queue = queue.Queue()
        self._export_thread = threading.Thread(
            target=self._export_worker_loop, daemon=True)
        self._export_thread.start()

    def _export_worker_loop(self):
        while True:
            job = self._export_queue.get()
            try:
                self._export_job_run(job)
            except Exception as exc:
                # ponytail: on a déjà eu ce thread daemon coupé net en
                # plein affichage de sa propre trace (fenêtre fermée juste
                # après le crash -> thread daemon tué à la fermeture de
                # l'appli, trace tronquée dans .hub_terminal.log sans
                # jamais atteindre la ligne "TypeError: ..."/message
                # final). On écrit donc la trace complète d'un seul coup,
                # ICI, synchrone, avant tout appel à _status_from_thread
                # (qui passe par page.run_task / une écriture fichier
                # séparée, donc un point de coupure de plus).
                self._log_to_file(
                    f"[ERREUR] Export : {exc}\n{traceback.format_exc()}")
                self._status_from_thread(f"[ERREUR] Export : {exc}")
            finally:
                job["done"].set()
                self._export_queue.task_done()

    def _status_from_thread(self, message):
        """_set_status depuis le thread d'export : les contrôles Flet se
        mettent à jour via la boucle d'événements (page.run_task)."""
        async def _apply():
            self._set_status(message)
        # Sur certaines versions de flet (constaté sur le Mac du magasin,
        # requirements.txt n'épingle qu'un plancher flet>=0.85.0 donc les
        # machines peuvent dériver sur des versions différentes),
        # run_task planifie la coroutine sur self.session.connection.loop
        # sans vérifier qu'il existe encore — session déjà fermée (export
        # qui se termine pendant/après la fermeture de la fenêtre) donne
        # une coroutine jamais awaited (RuntimeWarning, inoffensif mais
        # bruyant dans les logs). On ne tente run_task que si une boucle
        # est effectivement rattachée.
        # page.session lève RuntimeError (pas AttributeError) quand la
        # fenêtre est déjà fermée : getattr(..., None) ne suffit pas.
        try:
            loop = self.page.session.connection.loop
        except Exception:
            loop = None
        if loop is not None:
            try:
                self.page.run_task(_apply)
            except Exception:
                pass
        self._log_to_file(message)

    def _log_to_file(self, message):
        # Persisté en plus de l'affichage éphémère (retour user) — même
        # rotation (garde la 2e moitié) que Hub.pyw:_log_to_terminal,
        # même fichier .hub_terminal.log : une seule trace, peu importe
        # quel outil a tourné.
        message = (message or "").strip()
        if not message:
            return
        try:
            if (os.path.exists(_TERMINAL_LOG_PATH)
                    and os.path.getsize(_TERMINAL_LOG_PATH)
                    > CONSTANTS.HUB_TERMINAL_LOG_MAX_BYTES):
                with open(_TERMINAL_LOG_PATH, "rb") as f:
                    f.seek(-CONSTANTS.HUB_TERMINAL_LOG_MAX_BYTES // 2,
                          os.SEEK_END)
                    tail = f.read()
                with open(_TERMINAL_LOG_PATH, "wb") as f:
                    f.write(tail)
            with open(_TERMINAL_LOG_PATH, "a", encoding="utf-8") as f:
                f.write(
                    f"{datetime.datetime.now().isoformat(timespec='seconds')} "
                    f"[Recadrage manuel] {message}\n")
        except Exception:
            pass

    def _snapshot_export_state(self):
        """Copie de tout l'état nécessaire à l'export : le worker ne lit
        JAMAIS self.* pendant son calcul (l'UI est déjà passée à l'image
        suivante). `image` est partagée SANS copie : elle n'est jamais
        mutée en place (load_image / rembg en créent une nouvelle)."""
        editor = self._mask_editor
        return {
            "image": self.current_pil_image,
            # Retouches du masque : rejouées en pleine résolution par le
            # worker (cf. _export_job_run), pas ici sur le thread UI.
            "mask_editor": (editor.snapshot()
                            if editor is not None and editor.has_edits
                            else None),
            "rembg_original": self._rembg_original,
            "icc_profile": getattr(self, 'icc_profile', None),
            "source_exif": getattr(self, 'source_exif', None),
            "source_path": self.image_paths[self.current_index],
            "index": self.current_index,
            "source_folder": self.source_folder,
            "crop_mode": getattr(self, 'crop_mode', 'resolution'),
            "is_portrait": self.canvas_is_portrait,
            "format_dims": self.current_format,
            "format_label": self.current_format_label,
            "canvas_w": self.canvas_w, "canvas_h": self.canvas_h,
            "base_scale": self.base_scale, "scale": self.scale,
            "offset_x": self.offset_x, "offset_y": self.offset_y,
            "rotation": self.rotation,
            "display_w": self.display_w, "display_h": self.display_h,
            "original_width": self.original_width,
            "original_height": self.original_height,
            "is_bw": self.is_bw, "is_fit_in": self.is_fit_in,
            "is_sharpen": self.is_sharpen,
            "white_border": self.white_border,
            "contrast": self.contrast, "saturation": self.saturation,
            "exposure": self.exposure, "hue": self.hue,
            "white_balance": self.white_balance, "vibrance": self.vibrance,
            "shadows": self.shadows, "highlights": self.highlights,
            "whites": getattr(self, 'whites', 0.0),
            "blacks": getattr(self, 'blacks', 0.0),
            "rembg_erosion_pct": getattr(self, 'rembg_erosion_pct', 0.0),
            "rembg_feather_pct": getattr(self, 'rembg_feather_pct', 0.0),
            "rembg_bg_mode": getattr(self, 'rembg_bg_mode', 0),
            "border_polaroid": self.border_polaroid,
            "border_id2": self.border_id2,
            "border_id4": self.border_id4,
            "id4_10x20": self.id4_10x20,
            "save_to_network": self.save_to_network,
            "copies_count": self.copies_count,
            "extra_formats": self._extra_formats_for_export(),
        }

    @staticmethod
    def _job_crop(job, target_w_px, target_h_px, *, canvas_w, canvas_h,
                  base_scale, offset_x, offset_y, scale, rotation,
                  is_bw, source_image=None):
        """Recadrage depuis les valeurs du job (équivalent de
        _compute_crop_with_canvas, sans lire ni muter self)."""
        view = image_ops.CropView(
            canvas_w=canvas_w, canvas_h=canvas_h, base_scale=base_scale,
            offset_x=offset_x, offset_y=offset_y, scale=scale,
            rotation=rotation,
            original_width=job["original_width"],
            original_height=job["original_height"],
            display_w=job["display_w"], display_h=job["display_h"],
        )
        return image_ops.compute_crop_with_canvas(
            source_image if source_image is not None else job["image"],
            target_w_px, target_h_px, view, is_bw=is_bw,
            rembg_erosion_pct=job["rembg_erosion_pct"],
            rembg_feather_pct=job["rembg_feather_pct"],
            rembg_bg_mode=job["rembg_bg_mode"],
            rembg_original=job["rembg_original"],
        )

    @staticmethod
    def _job_fit_in(job, target_w_px, target_h_px, *, is_bw,
                    source_image=None):
        """Fit-in depuis les valeurs du job (équivalent de
        _compute_fit_in, sans lire ni muter self)."""
        return image_ops.compute_fit_in(
            source_image if source_image is not None else job["image"],
            target_w_px, target_h_px,
            job["original_width"], job["original_height"], is_bw=is_bw,
            rembg_erosion_pct=job["rembg_erosion_pct"],
            rembg_feather_pct=job["rembg_feather_pct"],
            rembg_bg_mode=job["rembg_bg_mode"],
            rembg_original=job["rembg_original"],
        )

    def _export_job_run(self, job):
        """Calcule et enregistre tous les exports d'un job (cadrage
        principal + formats multiples) — corps de l'ancien
        validate_and_next, exécuté sur le thread d'export dans l'ordre
        des validations. Ne lit self.* que pour l'état PROPRE au worker
        (_id4_10x20_pending / _id4_10x20_seq)."""
        used_paths = set()
        if job.get("mask_editor") is not None:
            job["image"] = job["mask_editor"].compose()

        def unique_path(path):
            """Chemin unique dans la session d'export de CE job (suffixe
            _2, _3… si déjà attribué)."""
            if path not in used_paths:
                used_paths.add(path)
                return path
            file_base, file_extension = os.path.splitext(path)
            suffix_number = 2
            while True:
                candidate_path = f"{file_base}_{suffix_number}{file_extension}"
                if candidate_path not in used_paths:
                    used_paths.add(candidate_path)
                    return candidate_path
                suffix_number += 1

        _crop_mode = job["crop_mode"]
        output_is_portrait = job["is_portrait"]
        format_width_mm, format_height_mm = job["format_dims"]

        # Dimensions de sortie selon le mode
        if _crop_mode == 'ratio':
            _fw = format_width_mm if output_is_portrait else format_height_mm
            _fh = format_height_mm if output_is_portrait else format_width_mm
            if job["format_label"] == _CUSTOM_KEY:
                # Taille manuelle en % : pourcentages réels des dimensions
                # d'origine (100% = pleine largeur/hauteur), pas un ratio.
                output_width_px = max(1, round(job["original_width"] * _fw / 100))
                output_height_px = max(1, round(job["original_height"] * _fh / 100))
            else:
                _k = min(job["original_width"] / _fw,
                         job["original_height"] / _fh)
                output_width_px = max(1, math.floor(_fw * _k))
                output_height_px = max(1, math.floor(_fh * _k))
            _zoom = max(job["scale"], 1.0)  # zoom -> moins de pixels source visibles
            output_width_px = max(1, round(output_width_px / _zoom))
            output_height_px = max(1, round(output_height_px / _zoom))
        elif _crop_mode == 'none':
            output_width_px = job["original_width"]
            output_height_px = job["original_height"]
        elif output_is_portrait:
            output_width_px = mm_to_pixels(format_width_mm)
            output_height_px = mm_to_pixels(format_height_mm)
        else:
            output_width_px = mm_to_pixels(format_height_mm)
            output_height_px = mm_to_pixels(format_width_mm)

        # Image de sortie selon le mode
        if _crop_mode == 'none':
            _src = job["image"]
            if _src.mode == 'RGBA':
                _src = image_ops.refine_alpha(
                    _src, job["rembg_erosion_pct"], job["rembg_feather_pct"])
                _bg_m = job["rembg_bg_mode"]
                if _bg_m == 2 and job["rembg_original"] is not None:
                    _bg = job["rembg_original"].convert('RGB').filter(
                        ImageFilter.GaussianBlur(radius=64)).convert('RGBA')
                else:
                    _c = (CONSTANTS.RECADRAGE_REMBG_BG_GRAY if _bg_m == 1
                          else (255, 255, 255, 255))
                    _bg = Image.new('RGBA', _src.size, _c)
                output_image = Image.alpha_composite(_bg, _src).convert('RGB')
                output_image.info["rembg_alpha"] = _src.getchannel("A")
            else:
                output_image = _src.convert('RGB')
            if job["is_bw"]:
                output_image = output_image.convert('L').convert('RGB')
        # Fit-in zoomé : on garde le cadrage vu à l'écran (retour user).
        elif job["is_fit_in"] and job["scale"] <= 1.001:
            output_image = self._job_fit_in(
                job, output_width_px, output_height_px, is_bw=job["is_bw"])
        else:
            output_image = self._job_crop(
                job, output_width_px, output_height_px,
                canvas_w=job["canvas_w"], canvas_h=job["canvas_h"],
                base_scale=job["base_scale"], offset_x=job["offset_x"],
                offset_y=job["offset_y"], scale=job["scale"],
                rotation=job["rotation"], is_bw=job["is_bw"])

        source_filename = os.path.basename(job["source_path"])
        base_filename, _ = os.path.splitext(source_filename)
        base_filename = re.sub(r'^\d+X_', '', base_filename)
        if _crop_mode == 'none':
            format_short_name = 'Retouche'
        elif _crop_mode == 'ratio':
            format_short_name = 'Ratio'
        else:
            format_short_name = job["format_label"].split()[0]
        copies_count_prefix = f"{job['copies_count']}X_"
        output_filename = copies_count_prefix + base_filename + ".jpg"

        # Appliquer les réglages couleur sur la photo AVANT l'ajout des
        # bordures/marges, pour que les zones blanches (13x15, Polaroid,
        # ID grille…) restent blanc pur.
        unadjusted_image = output_image
        output_image = image_ops.apply_adjustments(
            output_image, exposure=job["exposure"],
            contrast=job["contrast"], saturation=job["saturation"],
            hue=job["hue"], white_balance=job["white_balance"],
            vibrance=job.get("vibrance", 0))
        if job["shadows"] != 0:
            output_image = image_ops.apply_shadows(output_image,
                                                    job["shadows"])
        if job["highlights"] != 0:
            output_image = image_ops.apply_highlights(output_image,
                                                       job["highlights"])
        if job["whites"] != 0:
            output_image = image_ops.apply_whites(output_image,
                                                   job["whites"])
        if job["blacks"] != 0:
            output_image = image_ops.apply_blacks(output_image,
                                                   job["blacks"])
        output_image = image_ops.keep_background(output_image,
                                                 unadjusted_image)

        if _crop_mode != 'none' and job["white_border"]:
            border_px = mm_to_pixels(5)
            inner_w = output_width_px - 2 * border_px
            inner_h = output_height_px - 2 * border_px
            ratio = min(inner_w / output_image.width,
                        inner_h / output_image.height)
            new_w = round(output_image.width * ratio)
            new_h = round(output_image.height * ratio)
            fitted = output_image.resize((new_w, new_h),
                                         Image.Resampling.LANCZOS)
            canvas = Image.new("RGB", (output_width_px, output_height_px),
                               "white")
            canvas.paste(fitted, ((output_width_px - new_w) // 2,
                                  (output_height_px - new_h) // 2))
            output_image = canvas

        if job["border_polaroid"] and "10x10" in format_short_name:
            POLAROID_WIDTH_PX = mm_to_pixels(127)
            POLAROID_HEIGHT_PX = mm_to_pixels(152)
            framed_image = Image.new(
                "RGB", (POLAROID_WIDTH_PX, POLAROID_HEIGHT_PX), "white")
            paste_offset_x = (POLAROID_WIDTH_PX - output_image.width) // 2
            paste_offset_y = paste_offset_x
            framed_image.paste(output_image, (paste_offset_x, paste_offset_y))
            output_image = framed_image
            format_short_name = "Polaroid"

        if (_crop_mode != 'none' and job["border_id4"]
                and "ID" in job["format_label"]):
            SPACING_PX = mm_to_pixels(5)
            id_photo = output_image
            if id_photo.height > id_photo.width:
                id_photo = id_photo.rotate(90, expand=True)
            id4_10x20_seq_filename = None
            if job["id4_10x20"]:
                if job.get("id4_hold"):
                    # 1ère identité de la paire : mise en attente, la 2e
                    # ira à droite du même feuillet. Décision prise côté
                    # UI (validate_and_next) — rien n'est écrit ici.
                    self._id4_10x20_pending = id_photo
                    self._status_from_thread(
                        "Identité mise en attente, recadrez la suivante...")
                    return

                # Format 10x20 : une identité par moitié (grille 2x2 = 4
                # copies chacune). S'il n'y a qu'une identité isolée en
                # fin de batch, l'autre moitié reste blanche (comme avant).
                SHEET_WIDTH_PX = mm_to_pixels(102)
                SHEET_HEIGHT_PX = mm_to_pixels(203)
                sheet_image = Image.new(
                    "RGB", (SHEET_WIDTH_PX, SHEET_HEIGHT_PX), "white")
                half_height = SHEET_HEIGHT_PX // 2
                total_width = id_photo.width * 2 + SPACING_PX
                total_height = id_photo.height * 2 + SPACING_PX
                start_x = (SHEET_WIDTH_PX - total_width) // 2
                bottom_y = half_height + (half_height - total_height) // 2
                top_y = (half_height - total_height) // 2

                def _paste_id4_block(photo, y_offset):
                    for row in range(2):
                        for col in range(2):
                            paste_x = start_x + col * (photo.width
                                                       + SPACING_PX)
                            paste_y = y_offset + row * (photo.height
                                                        + SPACING_PX)
                            sheet_image.paste(photo, (paste_x, paste_y))

                first_half_y = (bottom_y if ID_X4_10x20_PHOTOS_BOTTOM
                                else top_y)
                second_half_y = (top_y if ID_X4_10x20_PHOTOS_BOTTOM
                                 else bottom_y)
                if self._id4_10x20_pending is not None:
                    first_photo = self._id4_10x20_pending
                    self._id4_10x20_pending = None
                    _paste_id4_block(first_photo, first_half_y)
                    _paste_id4_block(id_photo, second_half_y)
                else:
                    # dernière identité isolée du batch : une seule
                    # moitié, 4 copies comme avant
                    _paste_id4_block(id_photo, first_half_y)
                # Numérotation séquentielle des feuillets sauvegardés
                # (ID_01, ID_02, ...), indépendante de l'index des photos
                # sources consommées par paire.
                self._id4_10x20_seq += 1
                id4_10x20_seq_filename = (
                    f"{copies_count_prefix}ID {self._id4_10x20_seq:02}.jpg")
                format_short_name = "ID_X4_10x20"
            else:
                SHEET_WIDTH_PX = mm_to_pixels(127)
                SHEET_HEIGHT_PX = mm_to_pixels(102)
                sheet_image = Image.new(
                    "RGB", (SHEET_WIDTH_PX, SHEET_HEIGHT_PX), "white")
                total_width = id_photo.width * 2 + SPACING_PX
                total_height = id_photo.height * 2 + SPACING_PX
                start_x = (SHEET_WIDTH_PX - total_width) // 2
                start_y = (SHEET_HEIGHT_PX - total_height) // 2
                for row in range(2):
                    for col in range(2):
                        paste_x = start_x + col * (id_photo.width
                                                   + SPACING_PX)
                        paste_y = start_y + row * (id_photo.height
                                                   + SPACING_PX)
                        sheet_image.paste(id_photo, (paste_x, paste_y))
                format_short_name = "ID_X4"
            output_image = sheet_image
            output_filename = (id4_10x20_seq_filename
                               or f"{copies_count_prefix}ID "
                                  f"{job['index'] + 1:02}.jpg")

        elif (_crop_mode != 'none' and job["format_label"] == "USA"
                and not job["border_id2"]):
            # USA seul (aimants 5x5...) : une photo par fichier, nommée
            # comme les identités.
            output_filename = (f"{copies_count_prefix}ID "
                               f"{job['index'] + 1:02}.jpg")

        elif _crop_mode != 'none' and job["format_label"] == "USA":
            # Visa USA (switch X2) : 2 photos 2x2 po l'une sous l'autre sur
            # un 10x15, espacements égaux.
            sheet_w, sheet_h = mm_to_pixels(102), mm_to_pixels(152)
            sheet_image = Image.new("RGB", (sheet_w, sheet_h), "white")
            gap = (sheet_h - 2 * output_image.height) // 3
            x = (sheet_w - output_image.width) // 2
            sheet_image.paste(output_image, (x, gap))
            sheet_image.paste(output_image,
                              (x, 2 * gap + output_image.height))
            output_image = sheet_image
            format_short_name = "USA_X2"
            # Même nom que les identités (retour user : aimants 5x5,
            # visas... traités comme des ID, réseau compris).
            output_filename = (f"{copies_count_prefix}ID "
                               f"{job['index'] + 1:02}.jpg")

        elif (_crop_mode != 'none' and job["border_id2"]
                and "ID" in job["format_label"]):
            SHEET_WIDTH_PX = mm_to_pixels(102)
            SHEET_HEIGHT_PX = mm_to_pixels(102)
            SPACING_PX = mm_to_pixels(5)
            sheet_image = Image.new(
                "RGB", (SHEET_WIDTH_PX, SHEET_HEIGHT_PX), "white")
            id_photo = output_image
            if id_photo.width > id_photo.height:
                id_photo = id_photo.rotate(90, expand=True)
            paste_offset_x = (SHEET_WIDTH_PX - id_photo.width) // 2
            first_paste_y = SPACING_PX
            sheet_image.paste(id_photo, (paste_offset_x, first_paste_y))
            second_paste_y = SHEET_HEIGHT_PX - id_photo.height - SPACING_PX
            sheet_image.paste(id_photo, (paste_offset_x, second_paste_y))
            output_image = sheet_image
            format_short_name = "ID_X2"
            output_filename = (f"{copies_count_prefix}ID "
                               f"{job['index'] + 1:02}.jpg")

        if (format_short_name in ("ID_X4", "ID_X4_10x20", "USA_X2", "USA")
                and job["save_to_network"]):
            # ID_X4 et ID_X4_10x20 partagent explicitement le même
            # chemin réseau, centralisé dans CONSTANTS.TRAVAUX_EN_COURS
            # (un seul endroit à changer au changement d'année).
            output_directory = CONSTANTS.TRAVAUX_EN_COURS
            parts = output_directory.split(os.sep)
            mac_unmounted = (output_directory.startswith("/Volumes/")
                             and not os.path.ismount(os.sep.join(parts[:3])))
            try:
                if mac_unmounted:
                    raise OSError("partage non monté")
                os.makedirs(output_directory, exist_ok=True)
            except OSError:
                # Partage absent : on garde le travail en local plutôt que
                # de le perdre (retour audit), et on le dit clairement.
                output_directory = os.path.join(job["source_folder"],
                                                format_short_name)
                self._status_from_thread(
                    "[ERREUR] Réseau indisponible : enregistré dans "
                    f"{output_directory}")
        else:
            output_directory = os.path.join(job["source_folder"],
                                            format_short_name)
        if job["is_sharpen"]:
            output_image = output_image.filter(
                ImageFilter.UnsharpMask(radius=4, percent=13, threshold=0))
            output_image = output_image.filter(
                ImageFilter.UnsharpMask(radius=2, percent=21, threshold=0))

        # Conversion vers sRGB (correction colorimétrique)
        output_image = convert_to_srgb(output_image, job["icc_profile"])

        _exif_bytes = job["source_exif"]
        jpeg_save_options = {"quality": 100, "format": "JPEG",
                             "dpi": (DPI, DPI), "icc_profile": _SRGB_ICC}
        if _exif_bytes:
            jpeg_save_options["exif"] = _exif_bytes

        saved_file_path = None
        if _crop_mode == 'ratio' and not job["extra_formats"]:
            # Mode Ratio : comme Retouche photo, l'original part dans
            # ORIGINAUX/ (une seule fois) et la version recadrée le
            # remplace dans le dossier courant.
            src = job["source_path"]
            folder = os.path.dirname(src)
            backup_dir = os.path.join(folder, "ORIGINAUX")
            backup = os.path.join(backup_dir, os.path.basename(src))
            os.makedirs(backup_dir, exist_ok=True)
            moved = not os.path.exists(backup)
            if moved:
                shutil.move(src, backup)
            elif os.path.exists(src):
                os.remove(src)
            # Pour « précédent » : remettre la source telle qu'avant.
            job["restore"] = (backup, src, moved)
            saved_file_path = os.path.join(
                folder, os.path.splitext(os.path.basename(src))[0] + ".jpg")
            output_image.save(saved_file_path, **jpeg_save_options)
            job["saved"].append(saved_file_path)
        elif not job["extra_formats"]:
            os.makedirs(output_directory, exist_ok=True)
            saved_file_path = unique_path(
                os.path.join(output_directory, output_filename))
            output_image.save(saved_file_path, **jpeg_save_options)
            job["saved"].append(saved_file_path)

        # Exports formats supplémentaires (ou tous les exports si
        # extra_formats non vide)
        for snapshot_index, snapshot in enumerate(job["extra_formats"],
                                                  start=1):
            snapshot_format_label = snapshot["label"]
            snapshot_format_short_name = snapshot_format_label.split()[0]
            snapshot_is_portrait = snapshot["is_portrait"]

            snapshot_width_mm, snapshot_height_mm = snapshot["dims"]
            _snap_mode = snapshot.get("crop_mode", "resolution")
            if _snap_mode == "ratio":
                _fw = (snapshot_width_mm if snapshot_is_portrait
                       else snapshot_height_mm)
                _fh = (snapshot_height_mm if snapshot_is_portrait
                       else snapshot_width_mm)
                if snapshot_format_label == _CUSTOM_KEY:
                    # Taille manuelle en % : pourcentages réels des
                    # dimensions d'origine, pas un ratio.
                    snapshot_output_width_px = max(
                        1, round(job["original_width"] * _fw / 100))
                    snapshot_output_height_px = max(
                        1, round(job["original_height"] * _fh / 100))
                else:
                    _k = min(job["original_width"] / _fw,
                             job["original_height"] / _fh)
                    snapshot_output_width_px = max(1, math.floor(_fw * _k))
                    snapshot_output_height_px = max(1, math.floor(_fh * _k))
                _zoom = max(snapshot["scale"], 1.0)  # zoom -> moins de pixels source visibles
                snapshot_output_width_px = max(
                    1, round(snapshot_output_width_px / _zoom))
                snapshot_output_height_px = max(
                    1, round(snapshot_output_height_px / _zoom))
                snapshot_format_short_name = "Ratio"
            elif _snap_mode == "none":
                snapshot_output_width_px = job["original_width"]
                snapshot_output_height_px = job["original_height"]
                snapshot_format_short_name = "Retouche"
            elif snapshot_is_portrait:
                snapshot_output_width_px = mm_to_pixels(snapshot_width_mm)
                snapshot_output_height_px = mm_to_pixels(snapshot_height_mm)
            else:
                snapshot_output_width_px = mm_to_pixels(snapshot_height_mm)
                snapshot_output_height_px = mm_to_pixels(snapshot_width_mm)

            # Si rembg n'était pas actif lors du snapshot mais l'est
            # maintenant, utiliser l'image originale pour ce format.
            snapshot_source = None
            if (not snapshot.get("rembg_active", False)
                    and job["image"].mode == "RGBA"
                    and job["rembg_original"] is not None):
                snapshot_source = job["rembg_original"]

            if _snap_mode == "none":
                _ss = job["image"]
                if _ss.mode == 'RGBA':
                    _sb = Image.new('RGBA', _ss.size, (255, 255, 255, 255))
                    snapshot_output_image = Image.alpha_composite(
                        _sb, _ss).convert('RGB')
                else:
                    snapshot_output_image = _ss.convert('RGB')
                if snapshot.get("is_bw", False):
                    snapshot_output_image = snapshot_output_image.convert(
                        'L').convert('RGB')
            elif (snapshot.get("fit_in", False)
                  and snapshot["scale"] <= 1.001):
                snapshot_output_image = self._job_fit_in(
                    job, snapshot_output_width_px,
                    snapshot_output_height_px,
                    is_bw=snapshot.get("is_bw", False),
                    source_image=snapshot_source)
            else:
                snapshot_output_image = self._job_crop(
                    job, snapshot_output_width_px,
                    snapshot_output_height_px,
                    canvas_w=snapshot["canvas_w"],
                    canvas_h=snapshot["canvas_h"],
                    base_scale=snapshot["base_scale"],
                    offset_x=snapshot["offset_x"],
                    offset_y=snapshot["offset_y"],
                    scale=snapshot["scale"],
                    rotation=snapshot["rotation"],
                    is_bw=snapshot.get("is_bw", False),
                    source_image=snapshot_source)

            # Réglages couleur du snapshot AVANT les bordures, via
            # image_ops directement (aucune mutation temporaire de self :
            # l'UI travaille déjà sur l'image suivante).
            unadjusted_image = snapshot_output_image
            snapshot_output_image = image_ops.apply_adjustments(
                snapshot_output_image,
                exposure=snapshot.get("exposure", 0),
                contrast=snapshot.get("contrast", 0),
                saturation=snapshot.get("saturation", 0),
                hue=snapshot.get("hue", 0),
                white_balance=snapshot.get("white_balance", 0),
                vibrance=snapshot.get("vibrance", 0))
            if snapshot.get("shadows", 0) != 0:
                snapshot_output_image = image_ops.apply_shadows(
                    snapshot_output_image, snapshot["shadows"])
            if snapshot.get("highlights", 0) != 0:
                snapshot_output_image = image_ops.apply_highlights(
                    snapshot_output_image, snapshot["highlights"])
            if snapshot.get("whites", 0) != 0:
                snapshot_output_image = image_ops.apply_whites(
                    snapshot_output_image, snapshot["whites"])
            if snapshot.get("blacks", 0) != 0:
                snapshot_output_image = image_ops.apply_blacks(
                    snapshot_output_image, snapshot["blacks"])
            snapshot_output_image = image_ops.keep_background(
                snapshot_output_image, unadjusted_image)

            snapshot_copies_count = snapshot.get("copies", 1)
            snapshot_copies_prefix = f"{snapshot_copies_count}X_"
            snapshot_output_filename = (snapshot_copies_prefix
                                        + base_filename
                                        + f"_{snapshot_index}.jpg")
            snapshot_output_directory = os.path.join(
                job["source_folder"], snapshot_format_short_name)
            os.makedirs(snapshot_output_directory, exist_ok=True)
            snapshot_saved_path = unique_path(os.path.join(
                snapshot_output_directory, snapshot_output_filename))

            if snapshot.get("is_sharpen", job["is_sharpen"]):
                snapshot_output_image = snapshot_output_image.filter(
                    ImageFilter.UnsharpMask(radius=4, percent=13,
                                            threshold=0))
                snapshot_output_image = snapshot_output_image.filter(
                    ImageFilter.UnsharpMask(radius=2, percent=21,
                                            threshold=0))

            # Conversion vers sRGB (correction colorimétrique)
            snapshot_output_image = convert_to_srgb(snapshot_output_image,
                                                    job["icc_profile"])

            snapshot_output_image.save(snapshot_saved_path,
                                       **jpeg_save_options)
            job["saved"].append(snapshot_saved_path)
            saved_file_path = snapshot_saved_path

        if saved_file_path:
            self._status_from_thread(
                f"[OK] {os.path.basename(saved_file_path)} enregistré !")
            self._write_commande_file(job["source_folder"])

    def _unit_price(self, format_name, total_count):
        """Prix unitaire selon `self.tariff_mode` — mêmes tarifs et même
        logique de tranches dégressives que kiosk_flet.pyw::_get_unit_price
        (CONSTANTS.STUDIOS / CONSTANTS.PRINTS). `None` si `format_name` ne
        correspond à aucun format tarifé (Ratio, Retouche, ID_X2…)."""
        return CONSTANTS.unit_price(format_name, total_count,
                                    self.tariff_mode)

    def _write_commande_file(self, source_folder):
        """(Re)génère commande.txt à la racine du dossier traité : le
        détail par format (sous-dossier) des fichiers exportés avec leur
        nombre d'exemplaires (préfixe NX_) et le prix du format
        (self.tariff_mode — Studio ou Impression, cf. `_unit_price`),
        pour comptabiliser la commande automatiquement. Reconstruit
        entièrement depuis les fichiers déjà présents sur disque à
        chaque export — pas d'état séparé à tenir à jour, donc toujours
        exact même entre deux lancements de l'outil sur le même
        dossier."""
        def _fmt_eur(value):
            return f"{value:.2f}".replace(".", ",") + "€"

        try:
            subfolders = sorted(
                d for d in os.listdir(source_folder)
                if os.path.isdir(os.path.join(source_folder, d)))
            lines = []
            grand_total_price = 0.0
            any_priced = False
            for sub in subfolders:
                sub_path = os.path.join(source_folder, sub)
                rows = []
                subtotal_qty = 0
                for name in sorted(os.listdir(sub_path)):
                    # Même motif tolérant que Hub.pyw::_update_commande_file
                    match = re.match(r'^\W*(\d+)\s*[xX×хХ]_', name)
                    if not match:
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
                unit = self._unit_price(sub, subtotal_qty)
                if unit is None:
                    lines.append(f"{subtotal_qty} photo(s) (non tarifé)")
                else:
                    sub_price = round(subtotal_qty * unit, 2)
                    grand_total_price += sub_price
                    any_priced = True
                    lines.append(
                        f"{subtotal_qty} photo(s) = {_fmt_eur(sub_price)}")
                lines.append("")
            if self.tariff_mode == "PRINTS" and any_priced:
                grand_total_price += CONSTANTS.ORDER_SETUP_FEE
                lines.append("+ Frais d'amorçage = "
                             f"{_fmt_eur(CONSTANTS.ORDER_SETUP_FEE)}")
            lines.append("======================")
            lines.append(f"TOTAL = {_fmt_eur(grand_total_price)}")
            commande_path = os.path.join(source_folder, "commande.txt")
            with open(commande_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines))
        except OSError:
            pass  # ne doit jamais faire échouer un export

    def validate_and_next(self, e):
        """
        Fige l'état courant dans un job d'export et passe immédiatement à
        l'image suivante.

        Le calcul pleine résolution (recadrage 300 dpi, réglages, netteté,
        sRGB, JPEG qualité 100, formats multiples — cf. _export_job_run)
        s'exécute sur le thread d'export, dans l'ordre des validations :
        appuyer sur Entrée n'attend plus la fin de l'enregistrement
        (retour user : latence à chaque photo avec un client). go_previous
        attend/supprime le dernier job ; close_window attend la fin de la
        file avant de fermer.

        Raccourci clavier : Entrée.

        Parameters
        ----------
        e : ft.ControlEvent or ft.KeyboardEvent
            Événement déclencheur (bouton « Valider & Suivant » ou clavier).
        """

        if not self.image_paths or self.current_index >= len(self.image_paths):
            self._set_status("Toutes les images ont été traitées.")
            return

        self._ensure_export_worker()
        job = self._snapshot_export_state()
        job["done"] = threading.Event()
        job["saved"] = []
        job["id4_hold"] = False
        # Décision d'appairage ID X4 10x20 prise ICI, en synchrone (le
        # worker n'a peut-être pas encore traité les jobs précédents) :
        # _id4_pair_waiting est le miroir UI de _id4_10x20_pending côté
        # worker — même parité, tenue au moment de la validation.
        if (job["crop_mode"] != 'none' and job["border_id4"]
                and "ID" in job["format_label"] and job["id4_10x20"]):
            has_next_image = self.current_index + 1 < len(self.image_paths)
            if not self._id4_pair_waiting and has_next_image:
                job["id4_hold"] = True
                self._id4_pair_waiting = True
            else:
                self._id4_pair_waiting = False
        self._export_jobs.append(job)
        self._export_queue.put(job)
        if not job["id4_hold"]:
            self._set_status("Enregistrement en arrière-plan…")

        if self.batch_mode:
            self.current_index += 1
            self.extra_formats.clear()
            self._update_extra_formats_display()
            self.copies_count = 1
            self.copies_text.value = "1"
            if self.current_index < len(self.image_paths):
                self.load_image(preserve_orientation=False)
                return
            self.batch_mode = False
            self.canvas_stack.visible = False
            self.validate_button.visible = False
            self.previous_button.visible = False

            self._set_status("[OK] Toutes les images sont traitées !")
            self.page.update()
            asyncio.create_task(self.close_window())
            return
        self.extra_formats.clear()
        self._update_extra_formats_display()
        self.copies_count = 1
        self.copies_text.value = "1"
        self.page.update()

    # ================================================================ #
    #                   IGNORER UNE IMAGE                             #
    # ================================================================ #
    def ignore_image(self, e):
        """
        Ignore l'image courante sans l'exporter et passe à la suivante.

        Réinitialise les formats multiples et le compteur d'exemplaires,
        puis charge l'image suivante. Si toutes les images ont été ignorées
        ou traitées, ferme la fenêtre.

        Raccourci clavier : Espace.

        Parameters
        ----------
        e : ft.ControlEvent or ft.KeyboardEvent
            Événement déclencheur (bouton « Ignorer Image » ou espace clavier).
        """

        if not self.image_paths or self.current_index >= len(self.image_paths):
            self._set_status("Toutes les images ont été traitées.")
            asyncio.create_task(self.close_window())
            return

        self.current_index += 1

        if self.current_index >= len(self.image_paths):
            self._set_status("Toutes les images ont été traitées.")
            asyncio.create_task(self.close_window())
            return

        self._set_status("Image ignorée.")
        self.extra_formats.clear()
        self._update_extra_formats_display()
        self.copies_count = 1
        self.copies_text.value = "1"
        self.load_image(preserve_orientation=False)
        self.page.update()



    def go_previous(self, e):
        """Revient à l'image précédente et supprime les fichiers exportés
        lors du dernier validate — en attendant d'abord la fin de son job
        d'export s'il tourne encore (export en arrière-plan)."""
        if not self.image_paths or self.current_index <= 0:
            return
        last_job = self._export_jobs.pop() if self._export_jobs else None
        if last_job is not None and not last_job["done"].is_set():
            self._set_status("Annulation de l'export précédent…",
                             processing=True)
            last_job["done"].wait(timeout=60)
        dirs_to_check = set()
        for path in (last_job["saved"] if last_job else []):
            with contextlib.suppress(OSError):
                os.remove(path)
                dirs_to_check.add(os.path.dirname(path))
        restore = last_job.get("restore") if last_job else None
        if restore:
            backup, src, moved = restore
            with contextlib.suppress(OSError):
                (shutil.move if moved else shutil.copy2)(backup, src)
                dirs_to_check.add(os.path.dirname(backup))
        for d in dirs_to_check:
            with contextlib.suppress(OSError):
                if not os.listdir(d):
                    os.rmdir(d)
        self.current_index -= 1
        self.extra_formats.clear()
        self._update_extra_formats_display()
        self.copies_count = 1
        self.copies_text.value = "1"
        self.load_image(preserve_orientation=False)



    # ── Onglet Recadrage de Retouche photo ───────────────────────────
    # L'hôte choisit la photo (miniatures) et récupère le recadrage en
    # mémoire pour son propre « Valider » — pas d'export ici.
    _EMBED_KEYS = ("label", "dims", "is_portrait", "scale", "offset_x",
                   "offset_y", "rotation", "rembg_active", "crop_mode")

    def _embed_key(self):
        snap = self._snapshot_current()
        key = tuple(snap[k] for k in self._EMBED_KEYS)
        if snap["rembg_active"]:
            # Fond (Blanc/Gris/Flou), bords et retouches du masque :
            # en changer seul doit aussi renvoyer le résultat à l'hôte.
            editor = self._mask_editor
            key += (getattr(self, 'rembg_bg_mode', 0),
                    getattr(self, 'rembg_erosion_pct', 0.0),
                    getattr(self, 'rembg_feather_pct', 0.0),
                    id(self._rembg_original), id(editor),
                    editor.version if editor is not None else -1)
        return key

    def _real_dims(self):
        """(petit côté, grand côté) en pixels de la photo courante :
        l'orientation auto de load_image fait le reste."""
        try:
            with Image.open(self.image_paths[self.current_index]) as im:
                w, h = im.size
        except Exception:
            return (100, 150)
        return (min(w, h), max(w, h))

    def full_frame(self):
        """Mode Ratio, taille manuelle : cadre = photo entière."""
        self.custom_w_field.value = self.custom_h_field.value = "100"
        if self.current_format_label == _CUSTOM_KEY:
            self.current_format = (100.0, 100.0)

    def embedded_show(self, path, folder):
        self.image_paths = [path]
        self.current_index = 0
        self.batch_mode = True
        # Nouvelle série (autre dossier) : Résolution + Taille réelle ;
        # même série : on garde le mode et le format choisis (retour user).
        # `folder` : dossier de la série, pas celui de `path` (copie
        # temporaire d'une photo déjà retouchée).
        same = folder == getattr(self, "_embed_dir", None)
        self._embed_dir = folder
        if not same:
            self.current_format_label = _REAL_KEY
            self.format_radio_group.value = _REAL_KEY
            reset = getattr(self, "reset_crop_mode", None)
            if reset is not None:
                reset()
        if self.current_format_label == _REAL_KEY:
            self.current_format = self._real_dims()
            self.update_canvas_size()
        if self.crop_mode == "ratio":
            # Les % de la photo précédente rognaient celle-ci.
            self.full_frame()
        self.load_image(preserve_orientation=False)
        sw = getattr(self, "custom_mode_switch", None)
        if sw is not None and sw.value:
            # Switch resté sur Personnalisé : sans ça, les bords à étirer
            # restaient cachés jusqu'à off/on (retour user).
            self.change_ratio(types.SimpleNamespace(
                control=types.SimpleNamespace(value=_CUSTOM_KEY)))
        self._embed_base = self._embed_key()

    def embedded_crop(self):
        """Image recadrée si le cadrage a changé depuis embedded_show,
        False s'il est revenu à l'image entière, sinon None."""
        if not self.image_paths or not hasattr(self, "original_width"):
            return None
        key = self._embed_key()
        if key == getattr(self, "_embed_base", None):
            return None
        self._embed_base = key
        if (self.current_format_label == _REAL_KEY and self.scale <= 1.0
                and not self.rotation and not self.rembg_btn.selected):
            # Image entière, intacte : False = annuler un recadrage
            # déjà validé (retour à Taille réelle, retour user).
            return False
        # Préfixe du fichier validé (« 13x18_ »), comme Recadrage manuel.
        # Hors mode 300 DPI : « Ratio_13x18_ » ou « Ratio_2400x1800_ ».
        short = (self.current_format_label or "").split(" ")[0]
        img = self._compute_crop_from_snapshot(self._snapshot_current())
        named = re.match(r"^\d+(?:[.,]\d+)?x\d", short)
        if named and getattr(self, "crop_mode",
                             "resolution") == "resolution":
            self.embedded_format = short
        elif img is not None:
            self.embedded_format = (
                f"Ratio_{short if named else f'{img.width}x{img.height}'}")
        else:
            self.embedded_format = None
        return img

    async def close_window(self, e=None):
        """
        Ferme la fenêtre de l'application en toute sécurité.

        Utilise un verrou interne (`_closing`) pour éviter les appels
        multiples simultanés (double-validation rapide, fermeture système).

        Tente d'abord de masquer la fenêtre visuellement (`window.visible =
        False`) avant d'appeler `window.destroy()`, ce qui produit une
        fermeture plus fluide sur macOS et Windows.

        Parameters
        ----------
        e : optional
            Événement déclencheur (non utilisé). Peut être None.
        """

        if getattr(self, '_closing', False):
            return
        if getattr(self.page, "embedded", False):
            # Onglet de Retouche photo : la fenêtre appartient à l'hôte.
            return
        self._closing = True
        for timer in getattr(self, '_status_timers', []):
            timer.cancel()

        # Fenêtre masquée EN PREMIER : l'interface vide restait affichée
        # plusieurs secondes pendant la finalisation des exports (retour
        # user) — le process, lui, reste vivant jusqu'à la fin des
        # écritures ci-dessous.
        try:
            self.page.window.visible = False
            self.page.update()
        except Exception:
            pass

        # Attendre la fin des exports en cours : la file tourne sur un
        # thread daemon — détruire tout de suite tronquerait les derniers
        # fichiers en cours d'écriture.
        pending_jobs = [j for j in self._export_jobs
                        if not j["done"].is_set()]
        for pending_job in pending_jobs:
            try:
                await asyncio.to_thread(pending_job["done"].wait, 120)
            except Exception:
                pass

        # Nettoyer le dossier de cache de prévisualisation
        try:
            if os.path.isdir(self._preview_tmp_dir):
                shutil.rmtree(self._preview_tmp_dir, ignore_errors=True)
        except Exception:
            pass
        # Laisse les minuteurs annulés se terminer avant la fermeture.
        await asyncio.sleep(0.05)
        try:
            await self.page.window.destroy()
        except Exception:
            pass



#############################################################
#                           MAIN                            #
#############################################################
class _ToggleButton(ft.Button):
    """Bouton plein à état (comme « Supprimer le fond » de Retouche
    photo) : `selected` le colore en violet quand le fond est retiré."""

    @property
    def selected(self):
        return self.data is True

    @selected.setter
    def selected(self, value):
        self.data = bool(value)
        self.bgcolor = VIOLET if value else GREY
        self.color = DARK if value else WHITE


def _srow(app, label, slider, attr, accent, gradient=None):
    """Ligne de curseur façon Retouche photo : libellé à gauche, valeur
    à droite, piste fine neutre (accent si modifiée), dégradé optionnel."""
    track_col = ft.Colors.with_opacity(0.22, WHITE)
    value = ft.Text(size=12, color=WHITE, weight=ft.FontWeight.W_500)
    slider.divisions = None
    slider.thumb_color = WHITE
    slider.padding = ft.Padding.symmetric(horizontal=8)

    def sync():
        v = slider.value or 0
        value.value = str(int(round(v)))
        if gradient:
            slider.active_color = ft.Colors.TRANSPARENT
            slider.inactive_color = ft.Colors.TRANSPARENT
        else:
            slider.active_color = accent if v else track_col
            slider.inactive_color = track_col

    orig = slider.on_change

    def on_change(e):
        orig(e)
        sync()
        value.update()
        slider.update()

    slider.on_change = on_change
    sync()
    app._slider_rows = getattr(app, "_slider_rows", []) + [
        lambda: (sync(), value.update())]
    track = slider
    if gradient:
        track = ft.Stack([
            ft.Container(height=4, border_radius=2,
                         margin=ft.Margin.symmetric(horizontal=8),
                         gradient=ft.LinearGradient(colors=gradient)),
            slider], alignment=ft.Alignment.CENTER)
    return ft.Column([
        ft.Row([ft.Text(label, size=12, color=LIGHT_GREY), value],
               alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
        ft.GestureDetector(
            content=track,
            on_double_tap=lambda e: app._reset_slider(
                slider, attr, 0.0, "0")),
    ], spacing=0)


def main(page: ft.Page):
    """
    Point d'entrée de l'application Flet.

    Cette fonction est passée à `ft.run(main)` et reçoit en paramètre
    la page Flet créée par le runtime.

    Elle réalise :
      1. Configuration de la fenêtre (titre, thème sombre, maximisée,
         couleur de fond).
      2. Instanciation de `PhotoCropper`.
      3. Attachement du gestionnaire de clavier (`on_keyboard_event`) :
           - Entrée    → validate_and_next
           - Cmd+Backspace (macOS) / Suppr → toggle_orientation
           - Espace    → ignore_image
      4. Construction de la mise en page complète :
           - Panneau gauche  : sliders de réglages (rotation, exposition,
             hautes lumières, ombres, contraste, saturation, netteté).
           - Zone centrale   : barre d'opérations (exemplaires, formats
             multiples, N&B, Fit-in, orientation) + canvas interactif.
           - Panneau droit   : sélecteur de format et boutons d'action.
           - Overlay bas-droit : texte de statut.
      5. Gestionnaire de redimensionnement de la fenêtre.
      6. Lancement différé du batch (0,3 s) via `asyncio.create_task`
         pour laisser le temps à la fenêtre de s'initialiser complètement.

    Parameters
    ----------
    page : ft.Page
        Page Flet fournie par le runtime.
    """

    CONSTANTS.attach_error_copy_snackbar(
        page, ignore=("Codec failed to produce an image",))
    page.title = "Recadrage Photo"
    page.theme_mode = ft.ThemeMode.DARK
    page.theme = ft.Theme(slider_theme=ft.SliderTheme(
        track_height=2, year_2023=True, thumb_color=WHITE,
        overlay_color=ft.Colors.with_opacity(0.08, WHITE),
        active_tick_mark_color=ft.Colors.TRANSPARENT,
        inactive_tick_mark_color=ft.Colors.TRANSPARENT))
    embedded = getattr(page, "embedded", False)
    if not embedded:
        page.window.maximized = True
        page.bgcolor = GREY
        page.run_task(ui_helpers.force_front, page)

    app = PhotoCropper(page)
    if embedded:
        # Réglages faits dans Retouche photo : aperçu brut, sans les
        # valeurs par défaut de Recadrage (exposition/saturation…).
        for attr in ("contrast", "saturation", "exposure", "shadows",
                     "highlights", "whites", "blacks", "vibrance", "hue",
                     "white_balance"):
            setattr(app, attr, 0.0)
        app.is_sharpen = False
        for btn in (app.validate_button, app.previous_button,
                    app.ignore_button):
            btn.visible = False
        # Format choisi conservé partout (photos, retour dans l'onglet,
        # prochaines sessions) jusqu'à ce qu'on le change (retour user).
        _embed_state_file = CONSTANTS.state_file(".recadrage_onglet.json")

        def _embed_save():
            ratio = app.crop_mode == "ratio"
            unit, w, h = (app._before_ratio if ratio else (
                app.custom_unit, app.custom_w_field.value,
                app.custom_h_field.value))
            CONSTANTS.save_json(_embed_state_file, {
                "label": app.format_radio_group.value,
                "custom": bool(app.custom_mode_switch.value),
                "w": w, "h": h, "unit": unit, "ratio": ratio})

        _orig_change_ratio = app.change_ratio

        def _change_ratio_saved(e=None):
            _orig_change_ratio(e)
            _embed_save()
        app.change_ratio = _change_ratio_saved



    def on_key(event: ft.KeyboardEvent):
        """
        Gestionnaire global des raccourcis clavier de la page.

        Raccourcis pris en charge :
          - ``Entrée``    → :meth:`validate_and_next`  – valider et passer
            à l'image suivante.
          - ``Cmd+Backspace`` (macOS) / ``Suppr`` → :meth:`toggle_orientation` – basculer
            portrait / paysage.
          - ``Espace``    → :meth:`ignore_image`       – ignorer l'image
            courante sans l'exporter.

        Parameters
        ----------
        event : ft.KeyboardEvent
            Événement clavier Flet exposant ``event.key`` (nom textuel
            de la touche, p. ex. ``"Enter"``, ``"Backspace"``, ``" "``).
        """

        if event.key == "Tab":
            app._scroll_rotates = not app._scroll_rotates
            app._update_shift_badge()
            # Tab fait aussi avancer le focus de Flutter de bouton en
            # interrupteur : Entrée activait ensuite ce contrôle EN PLUS de
            # valider (photos sautées, options changées, retour user). On
            # renvoie le focus sur un champ invisible qui ignore Entrée.
            page.run_task(key_sink.focus)
        elif event.key == "Enter":
            app.validate_and_next(event)
        elif event.key in ("Backspace", "Delete"):
            app.toggle_orientation(event)
        elif event.key == "Escape":
            app.ignore_image(event)
        elif event.key in ("+", "=", "Add") and not event.meta and not event.ctrl:
            if app.image_paths and hasattr(app, 'original_width'):
                app.scale = min(10.0, app.scale * 1.05)
                app.zoom_slider.value = min(app.scale, app.zoom_slider.max)
                app.zoom_slider.label = f"{app.scale:.2f}×"
                app.zoom_slider.update()
                app._clamp_offsets()
                app._update_transform()
        elif event.key in ("-", "Subtract") and not event.meta and not event.ctrl:
            if app.image_paths and hasattr(app, 'original_width'):
                app.scale = max(1.0, app.scale / 1.05)
                app.zoom_slider.value = min(app.scale, app.zoom_slider.max)
                app.zoom_slider.label = f"{app.scale:.2f}×"
                app.zoom_slider.update()
                app._clamp_offsets()
                app._update_transform()
        elif event.key == "0" and not event.meta and not event.ctrl:
            app.reset_zoom(event)
        elif event.key == "Z" and (event.ctrl or event.meta):
            app.on_mask_undo(event)
    page.on_keyboard_event = on_key
    key_sink = ft.TextField(width=1, height=1, border=ft.NoInputBorder(),
                            on_change=lambda e: setattr(
                                e.control, "value", ""))
    page.overlay.append(ft.Container(
        content=key_sink, left=0, top=0, width=1, height=1, opacity=0))

    # ── Champs de format personnalisé ────────────────────────────────
    def _on_custom_dim_change(e):
        """Met à jour current_format quand l'utilisateur modifie les champs personnalisés."""
        if app.current_format_label != _CUSTOM_KEY:
            return
        try:
            w = float((app.custom_w_field.value or "").strip())
            h = float((app.custom_h_field.value or "").strip())
            if w > 0 and h > 0:
                if getattr(app, 'custom_unit', 'mm') == 'px':
                    w = w * 25.4 / DPI
                    h = h * 25.4 / DPI
                app.current_format = (w, h)
                app.update_canvas_size()
                if app.image_paths:
                    app.load_image(preserve_orientation=True)
                if embedded:
                    _embed_save()
        except ValueError:
            pass

    app.custom_w_field = ft.TextField(
        label="Largeur (mm)", value="100", expand=True,
        text_size=12, keyboard_type=ft.KeyboardType.NUMBER,
        border=CONSTANTS.input_border(BLUE), bgcolor=BG,
        disabled=True,
        on_submit=_on_custom_dim_change, on_blur=_on_custom_dim_change,
    )
    app.custom_h_field = ft.TextField(
        label="Hauteur (mm)", value="100", expand=True,
        text_size=12, keyboard_type=ft.KeyboardType.NUMBER,
        border=CONSTANTS.input_border(BLUE), bgcolor=BG,
        disabled=True,
        on_submit=_on_custom_dim_change, on_blur=_on_custom_dim_change,
    )
    app.custom_fields_row = ft.Row(
        [app.custom_w_field, app.custom_h_field],
        spacing=6,
        alignment=ft.MainAxisAlignment.CENTER,
    )

    # Pavé numérique tactile (retour user : le clavier virtuel Windows
    # n'apparaît pas toujours sur le poste tactile) — décimales
    # autorisées, ces champs acceptent des valeurs comme "101.6" en mm.
    # Éditable seulement quand la saisie manuelle est active (les champs
    # sont désactivés sinon), cf. _apply_custom_mode — et, dans ce mode,
    # masqué tant qu'aucun des deux champs n'a le focus, même motif que
    # les dialogues du Hub (retour user).
    app.custom_keypad_box = ft.Row(
        visible=False, alignment=ft.MainAxisAlignment.CENTER)

    def _show_custom_keypad(event=None):
        app.custom_keypad_box.visible = True
        page.update()

    for _f in (app.custom_w_field, app.custom_h_field):
        _f.on_focus = _show_custom_keypad

    app.custom_keypad = ui_helpers.numeric_keypad(
        page, [app.custom_w_field, app.custom_h_field],
        {"dark": DARK, "red": RED, "grey": GREY, "green": GREEN,
         "white": WHITE},
        allow_decimal=True)
    app.custom_keypad_box.controls = [app.custom_keypad]

    app.custom_unit = "mm"

    def _on_unit_change(e):
        new_unit = e.control.value
        try:
            w = float((app.custom_w_field.value or "").strip())
            h = float((app.custom_h_field.value or "").strip())
            if w > 0 and h > 0:
                if app.custom_unit == "mm" and new_unit == "px":
                    w = round(w / 25.4 * DPI)
                    h = round(h / 25.4 * DPI)
                elif app.custom_unit == "px" and new_unit == "mm":
                    w = round(w * 25.4 / DPI, 1)
                    h = round(h * 25.4 / DPI, 1)
                app.custom_w_field.value = str(w)
                app.custom_h_field.value = str(h)
        except ValueError:
            pass
        app.custom_unit = new_unit
        app.custom_w_field.label = f"Largeur ({new_unit})"
        app.custom_h_field.label = f"Hauteur ({new_unit})"
        page.update()

    app.unit_dropdown = ft.Dropdown(
        value="mm",
        options=[ft.dropdown.Option("mm"), ft.dropdown.Option("px")],
        width=90,
        text_size=12,
        bgcolor=BG,
        border=CONSTANTS.input_border(BLUE),
        on_select=_on_unit_change,
        content_padding=ft.Padding.symmetric(horizontal=8, vertical=0),
        disabled=True,
    )

    app.custom_mode_switch = ft.Switch(
        label="Taille manuelle",
        value=False,
        active_color=YELLOW_GREEN,
    )

    def _apply_custom_mode(enabled: bool):
        app.custom_w_field.disabled = not enabled
        app.custom_h_field.disabled = not enabled
        app.unit_dropdown.disabled = not enabled
        app.format_radio_group.disabled = enabled
        if not enabled:
            # Champs redevenus désactivés : plus moyen de les
            # refocaliser pour masquer le pavé via _show_custom_keypad.
            app.custom_keypad_box.visible = False
        _sync_custom_unit_for_crop_mode()
        if enabled:
            if app.crop_mode == "ratio":
                app.full_frame()
            # Appliquer immédiatement les dimensions saisies en mode personnalisé
            app.change_ratio(type("Evt", (), {"control": type("Ctl", (), {"value": _CUSTOM_KEY})()})())
        else:
            # Retour au format standard actuellement sélectionné
            app.change_ratio(type("Evt", (), {"control": type("Ctl", (), {"value": app.format_radio_group.value})()})())
        page.update()

    def _on_custom_mode_toggle(e):
        _apply_custom_mode(bool(e.control.value))

    app.custom_mode_switch.on_change = _on_custom_mode_toggle

    # En mode Ratio, seule la PROPORTION largeur/hauteur compte (cf.
    # update_canvas_size : le format n'est jamais converti en pixels
    # imprimés) — proposer mm/px y suggère à tort une taille physique
    # réelle (retour user). On verrouille alors l'unité sur "%" ; le
    # mm/px choisi avant d'entrer en mode Ratio est restauré en sortie.
    def _sync_custom_unit_for_crop_mode():
        is_ratio = getattr(app, "crop_mode", "resolution") == "ratio"
        if is_ratio:
            if app.custom_unit != "%":
                # Des mm lus comme des % changeaient le ratio (retour user).
                app._before_ratio = (app.custom_unit,
                                     app.custom_w_field.value,
                                     app.custom_h_field.value)
                app.full_frame()
            app.custom_unit = "%"
            app.unit_dropdown.options = [ft.dropdown.Option("%")]
            app.unit_dropdown.value = "%"
            app.unit_dropdown.disabled = True
            app.custom_w_field.label = "Largeur (%)"
            app.custom_h_field.label = "Hauteur (%)"
        else:
            if app.custom_unit == "%":
                (app.custom_unit, app.custom_w_field.value,
                 app.custom_h_field.value) = app._before_ratio
            app.unit_dropdown.options = [ft.dropdown.Option("mm"), ft.dropdown.Option("px")]
            app.unit_dropdown.value = app.custom_unit
            app.unit_dropdown.disabled = not app.custom_mode_switch.value
            app.custom_w_field.label = f"Largeur ({app.custom_unit})"
            app.custom_h_field.label = f"Hauteur ({app.custom_unit})"
        # En mode Ratio + Personnalisé, les bords à étirer du canevas
        # remplacent la saisie des pourcentages (retour user) — inutile
        # d'occuper la place avec les champs.
        app.custom_dims_zone.visible = not is_ratio

    def _restyle_crop_mode():
        # Curseur bleu, libellé sélectionné en sombre (comme _seg).
        for i, t in enumerate(crop_mode_seg.controls):
            t.color = DARK if i == crop_mode_seg.selected_index else WHITE

    def _on_crop_mode_change_and_sync(e):
        _restyle_crop_mode()
        app.crop_mode = ("resolution", "ratio")[
            int(e.control.selected_index)]
        _sync_custom_unit_for_crop_mode()
        app.on_crop_mode_change(e)
        if app.custom_mode_switch.value and app.crop_mode != "ratio":
            app.change_ratio(types.SimpleNamespace(
                control=types.SimpleNamespace(value=_CUSTOM_KEY)))
        if (app.crop_mode != "ratio"
                and app.format_radio_group.value in CINE_FORMATS):
            app.format_radio_group.value = _REAL_KEY
            app.change_ratio(types.SimpleNamespace(
                control=types.SimpleNamespace(value=_REAL_KEY)))
        _sync_format_visibility()
        page.update()

    format_radios = [ft.Radio(value=fmt, label=fmt, fill_color=BLUE)
                     for fmt in ([_REAL_KEY, *CINE_FORMATS] if embedded
                                 else [])
                     + list(FORMATS.keys())]
    if embedded:
        FORMATS.update(CINE_FORMATS)
    format_radios_values = [r.value for r in format_radios]
    app.format_radio_group = ft.RadioGroup(
        content=ft.Column(format_radios, scroll=ft.ScrollMode.AUTO),
        value=_REAL_KEY if embedded else "ID",
        on_change=app.change_ratio,
    )
    if embedded:  # Retouche photo : Taille réelle par défaut
        app.current_format_label = _REAL_KEY
    show_all_formats = {"on": False}

    def _sync_format_visibility():
        """Formats rares masqués sauf « tout afficher » — le format
        sélectionné (ex. lu dans le nom de fichier) reste toujours
        visible."""
        for radio in format_radios:
            radio.visible = (show_all_formats["on"]
                             or radio.value not in
                             CONSTANTS.RECADRAGE_HIDDEN_FORMATS
                             or radio.value == app.format_radio_group.value)
            # Formats cinéma : mode Ratio seulement (retour user).
            if radio.value in CINE_FORMATS and app.crop_mode != "ratio":
                radio.visible = False
    app.sync_format_visibility = _sync_format_visibility
    _sync_format_visibility()

    def _toggle_all_formats(e):
        show_all_formats["on"] = not show_all_formats["on"]
        show_all_btn.icon = (ft.Icons.VISIBILITY_OFF_OUTLINED
                             if show_all_formats["on"]
                             else ft.Icons.VISIBILITY_OUTLINED)
        show_all_btn.icon_color = BLUE if show_all_formats["on"] else LIGHT_GREY
        _sync_format_visibility()
        page.update()

    show_all_btn = ft.IconButton(
        ft.Icons.VISIBILITY_OUTLINED, icon_color=LIGHT_GREY,
        icon_size=CONSTANTS.ICON_SM, tooltip="Tous les formats",
        on_click=_toggle_all_formats)

    app.custom_dims_zone = ft.Column([
        ft.Container(content=app.custom_fields_row, margin=ft.Margin.only(top=8)),
        ft.Row(
            [ft.Text("Unité :", size=12, color=LIGHT_GREY), app.unit_dropdown],
            spacing=8,
            alignment=ft.MainAxisAlignment.CENTER,
        ),
        app.custom_keypad_box,
    ], spacing=6, horizontal_alignment=ft.CrossAxisAlignment.CENTER)

    app.custom_panel = ft.Container(
        content=ft.Column([
            app.custom_mode_switch,
            app.custom_dims_zone,
        ], spacing=6, horizontal_alignment=ft.CrossAxisAlignment.CENTER),
        visible=True,
        border=ft.Border.all(1, BLUE),
        bgcolor=DARK,
        border_radius=8,
        padding=ft.Padding.symmetric(horizontal=10, vertical=10),
    )

    app.format_list_container = ft.Container(
        # ── Panneau droite : Choix des dimensions des photos ──────────────────────
        content=ft.Column([
            ft.Row([
                ft.Text("Formats Photos", size=16,
                        weight=ft.FontWeight.BOLD, color=WHITE),
                show_all_btn,
            ], alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
            ft.Divider(height=4),
            app.format_radio_group,
        ], scroll=ft.ScrollMode.AUTO),
        height=CONSTANTS.RECADRAGE_FORMAT_LIST_HEIGHT,
        border=ft.Border.all(1, GREY),
        bgcolor=DARK,
        border_radius=8,
        padding=ft.Padding.symmetric(horizontal=10, vertical=12),
    )

    # ── Colonne droite : corps défilant + bloc d'action épinglé ────────
    # La colonne ne défilait pas et son contenu occupe ~1000 px de haut :
    # sur un écran de 768 px, ce qui débordait par le bas, c'était
    # précisément Valider / Précédent / Ignorer — les trois boutons de la
    # séance (retour user : interface incomplète sur certaines machines).
    #
    # Rendre toute la colonne défilante aurait déplacé le problème : les
    # boutons auraient pu sortir de vue vers le haut. On sépare donc, comme
    # dans Retouche photo.pyw, ce qui peut défiler de ce qui doit rester
    # visible en permanence.
    crop_mode_seg = ft.CupertinoSlidingSegmentedButton(
            selected_index=0,
            controls=[
                ft.Text("Résolution", size=12),
                ft.Text("Ratio", size=12),
            ],
            on_change=_on_crop_mode_change_and_sync,
            thumb_color=BLUE, bgcolor=DARK,
            padding=ft.Padding.symmetric(horizontal=4, vertical=4),
            # Intégré : toute la largeur de la colonne commune.
            width=(page.panel_w - 2 * CONSTANTS.SPACE_MD if embedded
                   else RIGHT_COL_WIDTH),
        )
    _restyle_crop_mode()

    def _reset_crop_mode():
        # Taille manuelle restée active = cadre carré (100 x 100 mm).
        app.custom_mode_switch.value = False
        app.custom_w_field.disabled = app.custom_h_field.disabled = True
        app.unit_dropdown.disabled = True
        app.format_radio_group.disabled = False
        if app.crop_mode != "resolution":
            crop_mode_seg.selected_index = 0
            _restyle_crop_mode()
            app.crop_mode = "resolution"
            _sync_custom_unit_for_crop_mode()
        _sync_format_visibility()
    app.reset_crop_mode = _reset_crop_mode
    right_scroll_body = ft.Column([
        crop_mode_seg,
        app.format_list_container,
        app.custom_panel,
        ft.Container(
            content=ft.Column([
                app.border_switch_polaroid,
                # Onglet de Retouche photo : ni ID x2/x4 ni réseau
                # (retour user).
                *([] if embedded else [
                    app.border_switch_ID2,
                    app.border_switch_ID4,
                    app.id4_10x20_switch,
                    app.network_switch,
                ]),
            ], spacing=0),
            padding=ft.Padding.only(bottom=8),
        ),
        ft.Divider(height=8, visible=app.show_histogram),
        ft.Text("Histogramme", size=11, color=LIGHT_GREY, text_align=ft.TextAlign.CENTER, visible=app.show_histogram),
        app.histogram_image,
        ft.Divider(height=4, visible=app.show_histogram),
    ], scroll=ft.ScrollMode.AUTO, expand=True)

    # Pas d'`expand=True` ici : dans un Row, `expand` joue sur l'axe
    # PRINCIPAL, donc la largeur — la colonne prenait toute la place
    # restante et recouvrait le canevas. La hauteur est donnée
    # explicitement par _fit_right_column, ce qui borne aussi
    # `right_scroll_body` et permet à son défilement de fonctionner.
    controls = ft.Column([
        right_scroll_body,
        ft.Divider(height=4, color=GREY),
        app.validate_button,
        app.previous_button,
        app.ignore_button,
    ], width=RIGHT_COL_WIDTH)
    app.right_col = controls
    if embedded:
        # Même colonne droite que les autres onglets de Retouche photo
        # (largeur, fond, « Valider » de l'hôte en bas) — retour user.
        controls.controls[1:] = [page.footer]  # séparateur fourni
        controls.width = None
        controls.expand = True
        page.side.content = controls  # pleine hauteur, cf. hôte

    page.add(
        ft.Stack([
            ft.Row([


                # ── Panneau gauche : réglages sliders ──────────────────────
                ft.Container(
                    # Marge à droite pour la barre de défilement : elle
                    # recouvrait le « + » des exemplaires (retour user).
                    content=ft.Column([ft.Container(ft.Column([
                        ft.Text("Réglages", size=16, weight=ft.FontWeight.BOLD, color=WHITE),
                        ft.Divider(height=4),


                        # ── Luminosité ────────────────────────────────────
                        # Liseré coloré + titre, sans boîte complète (fond +
                        # bordure sur les 4 côtés) : le panneau "Réglages"
                        # a déjà sa propre boîte, en remettre une par groupe
                        # empilait les rectangles et rendait la colonne
                        # difficile à lire (retour user). Même traitement
                        # que les catégories du panneau Actions de Hub.pyw.
                        ft.Container(
                            content=ft.Column([
                                ft.Text("LUMINOSITÉ", size=10, color=ORANGE, weight=ft.FontWeight.BOLD),
                                _srow(app, "Exposition", app.exposure_slider, "exposure", ORANGE),
                                _srow(app, "Contraste", app.contrast_slider, "contrast", ORANGE),
                                _srow(app, "Hautes lumières", app.highlights_slider, "highlights", ORANGE),
                                _srow(app, "Ombres", app.shadows_slider, "shadows", ORANGE),
                                _srow(app, "Blancs", app.whites_slider, "whites", ORANGE),
                                _srow(app, "Noirs", app.blacks_slider, "blacks", ORANGE),
                            ], spacing=4),
                            border=ft.Border(left=ft.BorderSide(2, ORANGE)),
                            padding=ft.Padding.only(left=8),
                        ),
                        ft.Divider(height=10),


                        # ── Couleur ───────────────────────────────────────
                        ft.Container(
                            content=ft.Column([
                                ft.Text("COULEUR", size=10, color=GREEN, weight=ft.FontWeight.BOLD),
                                _srow(app, "Saturation", app.saturation_slider, "saturation", GREEN, CONSTANTS.RETOUCHE_LOT_GRADIENT_SAT),
                                _srow(app, "Vibrance", app.vibrance_slider, "vibrance", GREEN, CONSTANTS.RETOUCHE_LOT_GRADIENT_VIB),
                                _srow(app, "Balance des blancs", app.white_balance_slider, "white_balance", GREEN, CONSTANTS.RETOUCHE_LOT_GRADIENT_WB),
                                _srow(app, "Teinte", app.hue_slider, "hue", GREEN, CONSTANTS.RETOUCHE_LOT_GRADIENT_HUE),
                            ], spacing=4),
                            border=ft.Border(left=ft.BorderSide(2, GREEN)),
                            padding=ft.Padding.only(left=8),
                        ),
                        ft.Divider(height=10),


                        # ── Netteté ───────────────────────────────────────
                        ft.Container(
                            content=ft.Column([
                                ft.Text("NETTETÉ", size=10, color=BLUE, weight=ft.FontWeight.BOLD),
                                app.sharpen_switch,
                            ], spacing=2),
                            border=ft.Border(left=ft.BorderSide(2, BLUE)),
                            padding=ft.Padding.only(left=8),
                            width=LEFT_COL_WIDTH - 20,
                        ),
                        ft.Divider(height=10),
                        ft.Button("Tout à 0", on_click=app.reset_adjustments, bgcolor=BG, color=WHITE, width=LEFT_COL_WIDTH - 20),
                        ft.Button("Réglages par défaut", on_click=app.reset_to_defaults, bgcolor=DARK, color=LIGHT_GREY, width=LEFT_COL_WIDTH - 20),
                        ft.Divider(height=10),


                        # ── Sortie (ex-bloc Opérations) ───────────────────
                        ft.Container(
                            content=ft.Column([
                                ft.Text("SORTIE", size=10, color=YELLOW, weight=ft.FontWeight.BOLD),
                                ft.Row([
                                    ft.Text("Exemplaires", size=12, color=LIGHT_GREY, expand=True),
                                    app.copies_minus_btn,
                                    app.copies_text,
                                    app.copies_plus_btn,
                                ], spacing=0, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                                ft.Row([
                                    ft.Text("Formats multiples", size=12, color=LIGHT_GREY, expand=True),
                                    ft.IconButton(
                                        icon=ft.Icons.CLEAR,
                                        icon_color=RED,
                                        tooltip="Vider la liste",
                                        on_click=app.clear_extra_formats,
                                        icon_size=20,
                                    ),
                                    ft.IconButton(
                                        icon=ft.Icons.ADD_CIRCLE_OUTLINE,
                                        icon_color=BLUE,
                                        tooltip="Ajouter le format courant à la liste",
                                        on_click=app.add_extra_format,
                                        icon_size=20,
                                    ),
                                ], spacing=0, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                                ft.Row([app.extra_formats_display],
                                       scroll=ft.ScrollMode.AUTO),
                                app.bw_switch,
                                app.fit_in_switch,
                                app.white_border_switch,
                            ], spacing=4),
                            border=ft.Border(left=ft.BorderSide(2, YELLOW)),
                            padding=ft.Padding.only(left=8),
                            width=LEFT_COL_WIDTH - 20,
                        ),
                        ft.Divider(height=10),


                        # ── Fond IA ───────────────────────────────────────
                        ft.Container(
                            content=ft.Column([
                                ft.Text("FOND IA", size=10, color=VIOLET, weight=ft.FontWeight.BOLD),
                                _framed(app.rembg_bg_btn),
                                app.rembg_btn,
                                _framed(app.rembg_model_btn),
                                ft.Row([
                                    ft.Text("Ér.", size=11, color=LIGHT_GREY),
                                    app.rembg_erosion_track,
                                ], spacing=2, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                                ft.Row([
                                    ft.Text("Ad.", size=11, color=LIGHT_GREY),
                                    app.rembg_feather_slider,
                                ], spacing=2, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                                app.mask_tool_btn,
                                app.affine_ok_btn,
                                ft.Row([
                                    ft.Text("Taille", size=11,
                                            color=LIGHT_GREY),
                                    app.brush_size_slider,
                                ], spacing=2,
                                    vertical_alignment=_vcenter),
                                ft.Row([
                                    app.mask_overlay_btn, app.mask_undo_btn,
                                    app.mask_recalc_btn,
                                ], spacing=4,
                                    vertical_alignment=_vcenter),
                            ], spacing=8, horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
                            border=ft.Border(left=ft.BorderSide(2, VIOLET)),
                            padding=ft.Padding.only(left=8),
                            width=LEFT_COL_WIDTH - 20,
                        ),
                    ], spacing=4), padding=ft.Padding.only(right=14))],
                        # Au doigt, la barre capte 48 px de large, marge
                        # ou pas : elle reste visible mais laisse passer
                        # les appuis.
                        scroll=ft.Scrollbar(interactive=False)),
                    width=LEFT_COL_WIDTH,
                    # Onglet de Retouche photo : réglages déjà dans l'hôte
                    # (retour user).
                    visible=not embedded,
                    bgcolor=DARK,
                    padding=ft.Padding(10, 12, 2, 12),
                    border=ft.Border.all(1, GREY),
                    border_radius=8,
                ),
                ft.Container(


                # ── Panneau du dessus : Opérations ──────────────────────
                    content=ft.Column(
                        [
                            # Barre d'outils de cadrage au-dessus du canevas
                            # (l'ancien bloc « Opérations » est réparti :
                            # Sortie et Fond IA dans la colonne gauche).
                            ft.Container(
                                content=ft.Row([
                                    # Deux côtés expand=1 : le groupe reste
                                    # centré quelle que soit la largeur du
                                    # statut à droite (retour user).
                                    ft.Container(expand=1),
                                    ft.IconButton(
                                        icon=ft.Icons.ROTATE_LEFT,
                                        icon_color=BLUE,
                                        tooltip="Rotation 90° (antihoraire)",
                                        on_click=lambda e: app.rotate_90(e, -90.0),
                                        icon_size=20,
                                    ),
                                    ft.IconButton(
                                        icon=ft.Icons.ROTATE_RIGHT,
                                        icon_color=BLUE,
                                        tooltip="Rotation 90° (horaire)",
                                        on_click=lambda e: app.rotate_90(e, 90.0),
                                        icon_size=20,
                                    ),
                                    ft.TextButton(
                                        "Orientation",
                                        icon=ft.Icons.SWAP_HORIZ,
                                        on_click=app.toggle_orientation,
                                        style=ft.ButtonStyle(color=BLUE),
                                    ),
                                    app.grid_switch,
                                    ft.Container(
                                        app._status_row, expand=1,
                                        alignment=ft.Alignment(1, 0)),
                                ], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                                padding=ft.Padding.symmetric(horizontal=12, vertical=2),
                                bgcolor=DARK,
                                border_radius=8,
                                border=ft.Border.all(1, GREY),
                            ),


                            # ── Zone centrale : Canevas de l'image ──────────────────────
                            ft.Container(
                                content=ft.Row([
                                    app.rotation_slider_col,
                                    app.canvas_stack,
                                    app.zoom_slider_col,
                                ], alignment=ft.MainAxisAlignment.CENTER, vertical_alignment=ft.CrossAxisAlignment.CENTER, spacing=30),
                                expand=True,
                                alignment=ft.Alignment(0, 0),
                                # Intégré : même cadre foncé que les autres
                                # onglets de Retouche photo (retour user).
                                bgcolor=DARK if embedded else None,
                                border_radius=8 if embedded else None,
                                margin=(ft.Margin(0, 8, 0, 0) if embedded
                                        else None),
                            ),
                        ],
                        spacing=0,
                        expand=True,
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    expand=True,
                ),
                *([] if embedded else [ft.VerticalDivider(width=1),
                                       controls]),
            ], expand=True),
        ], expand=True)
    )



    def _fit_right_column(e=None):
        """Cale la colonne droite sur la hauteur de la fenêtre.

        Deux réglages liés :

        * la hauteur de la colonne elle-même, donnée explicitement — elle
          borne `right_scroll_body`, sans quoi son défilement n'a pas de
          référence et le contenu déborde par le bas ;
        * la hauteur de la liste des formats, plus gros bloc figé de la
          colonne (350 px sur un écran de 768, soit près de la moitié de la
          hauteur pour une liste de formats). Elle reçoit ce qui reste une
          fois les blocs incompressibles déduits, sans jamais dépasser la
          valeur de CONSTANTS — les grands écrans gardent exactement le
          comportement d'avant — ni descendre sous
          RECADRAGE_FORMAT_LIST_MIN_HEIGHT, la liste défilant déjà de son
          côté.
        """
        page_h = int(getattr(e, "height", None) or page.height or 900)
        if embedded:
            # Liste des formats : tout l'espace sous le sélecteur et au-
            # dessus de Taille manuelle + Valider (retour user).
            app.format_list_container.height = max(
                CONSTANTS.RECADRAGE_FORMAT_LIST_MIN_HEIGHT, page_h - 360)
            with contextlib.suppress(Exception):
                app.format_list_container.update()
            return
        app.right_col.height = max(320, page_h - 24)  # marge du page.padding
        free = page_h - RIGHT_COL_FIXED_HEIGHT
        app.format_list_container.height = max(
            CONSTANTS.RECADRAGE_FORMAT_LIST_MIN_HEIGHT,
            min(CONSTANTS.RECADRAGE_FORMAT_LIST_HEIGHT, free))
        with contextlib.suppress(Exception):
            app.right_col.update()

    # Gestionnaire de redimensionnement de la fenêtre
    def on_window_resize(e):
        """
        Gestionnaire de redimensionnement de la fenêtre principale.

        Recalcule les dimensions du canevas puis réapplique la transformation
        affine courante (pan / zoom / rotation), et réajuste la hauteur de la
        liste des formats à la nouvelle hauteur de fenêtre.

        Parameters
        ----------
        e : ft.ControlEvent
            Événement de redimensionnement émis par Flet.
        """

        app.update_canvas_size()
        _fit_right_column(e)
        if app.image_paths:
            app._update_transform()

    page.on_resize = on_window_resize
    _fit_right_column()



# Start directly in interactive batch mode on launch (avec délai pour s'assurer que la fenêtre est initialisée)
    async def delayed_start():
        """
        Coroutine de démarrage différé du mode batch interactif.

        Attend 0,3 s après l'ouverture de la fenêtre pour laisser le
        temps à Flet de maximiser la fenêtre et d'initialiser les
        dimensions du canevas, puis démarre
        :meth:`batch_process_interactive`. Un second délai de 0,1 s
        force un recalcul des dimensions après le premier chargement
        d'image.

        Planifiée via ``asyncio.create_task(delayed_start())`` dans
        :func:`main`.

        Notes
        -----
        Les exceptions sont silencieusement ignorées afin d'éviter un
        crash au démarrage si aucun fichier n'est sélectionné.
        """

        await asyncio.sleep(0.3)  # Attendre que la fenêtre soit maximisée
        try:
            app.batch_process_interactive(None)
            # Recalage des dimensions après maximisation : géométrie
            # seulement (_refit_canvas) — l'ancien load_image() complet
            # redécodait et re-rendait la première image une 2e fois à
            # CHAQUE lancement (retour user : démarrage lent depuis Hub).
            await asyncio.sleep(0.1)
            if app.image_paths and app.batch_mode and app.current_index < len(app.image_paths):
                app._refit_canvas()
        except Exception:
            pass
    
    if embedded:
        saved = CONSTANTS.load_json(
            CONSTANTS.state_file(".recadrage_onglet.json"), {}) or {}
        if saved.get("ratio"):
            crop_mode_seg.selected_index = 1
            _restyle_crop_mode()
            app.crop_mode = "ratio"
        if saved.get("w"):
            app.custom_w_field.value = saved["w"]
            app.custom_h_field.value = saved.get("h") or saved["w"]
        if saved.get("unit") in ("mm", "px"):
            app.custom_unit = app.unit_dropdown.value = saved["unit"]
        label = saved.get("label")
        if saved.get("custom"):
            app.custom_mode_switch.value = True
            _apply_custom_mode(True)
        elif label in format_radios_values:
            app.format_radio_group.value = label
            app.change_ratio(type("Evt", (), {"control": type(
                "Ctl", (), {"value": label})()})())
        _sync_custom_unit_for_crop_mode()
        return app
    asyncio.create_task(delayed_start())

# Utilisation de la syntaxe recommandée pour éviter le DeprecationWarning
if __name__ == "__main__":
    # Lancé sur une seule photo (visionneuse de Hub) : la lire pendant que
    # la fenêtre s'ouvre, pas après (retour user : client qui attend).
    _only = os.environ.get("SELECTED_FILES", "")
    if _only and "|" not in _only:
        _only = os.path.join(os.environ.get("FOLDER_PATH", os.getcwd()),
                             _only)
        _first_load[_only] = ThreadPoolExecutor(1).submit(
            PhotoCropper._decode_for_load, None, _only)
    ft.run(main)
