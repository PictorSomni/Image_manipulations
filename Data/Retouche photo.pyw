# -*- coding: utf-8 -*-
"""
Retouche photo.pyw — aperçu live sur une image représentative, puis
application de la même pipeline (débruitage, réglages couleur, virage,
LUT 3D, netteté, grain pellicule, copyright) en pleine résolution sur tout
le dossier/sélection.

Chaque étape est indépendamment activable et partage sa logique, via
`image_ops.py`, avec les anciens scripts autonomes du même nom
(Débruiter.py, Virage.py, Copyright.py, Améliorer netteté.py, Grain
pellicule.py) — tous retirés, remplacés par cet outil unique (aperçu et
export identiques à la résolution près).

Variables d'environnement :
  FOLDER_PATH     — dossier source (défaut : répertoire du script).
  SELECTED_FILES  — liste de noms séparés par ``|`` (filtre optionnel).

Onglet « IA » : retouche_ia.py (ex-Augmentation IA), dont main() reçoit
un proxy de page (_TabPage). START_TAB=ia ouvre directement cet onglet.

Dépendances : Flet, Pillow (PIL), NumPy, OpenCV (cv2)
"""


#############################################################
#                          IMPORTS                          #
#############################################################
import math
import contextlib
import asyncio
import base64
import inspect
import copy
import ctypes
import errno
import gc
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import importlib.machinery
import importlib.util
import types
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import CONSTANTS
import colorsys
import hub_toasts
import image_ops
import ui_helpers
import flet as ft
import flet.canvas as cv
import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageOps

DARK = CONSTANTS.COLOR_DARK
BG = CONSTANTS.COLOR_BACKGROUND
GREY = CONSTANTS.COLOR_GREY
BLUE = CONSTANTS.COLOR_BLUE
BLUE_LIGHT = CONSTANTS.COLOR_BLUE_LIGHT
BLUE_DARK = CONSTANTS.COLOR_BLUE_DARK
VIOLET = CONSTANTS.COLOR_VIOLET
PINK = CONSTANTS.COLOR_PINK
GREEN = CONSTANTS.COLOR_GREEN
YELLOW_GREEN = CONSTANTS.COLOR_YELLOW_GREEN
MINT = CONSTANTS.COLOR_MINT
YELLOW = CONSTANTS.COLOR_YELLOW
ORANGE = CONSTANTS.COLOR_ORANGE
RED = CONSTANTS.COLOR_RED
WHITE = CONSTANTS.COLOR_WHITE
LIGHT_GREY = CONSTANTS.COLOR_LIGHT_GREY

# Image 1x1 transparente — placeholder avant chargement du premier aperçu.
_BLANK_SRC = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGBgAAAABQABpfZFQAAAAABJRU5ErkJggg=="

EXTENSION = (".JPG", ".JPEG", ".PNG", ".BMP", ".TIFF", ".TIF", ".WEBP",
             ".DNG", ".CR2", ".CR3", ".NEF", ".ARW", ".RAF", ".ORF",
             ".RW2", ".PEF", ".SRW")


#############################################################
#                    RÉGLAGES PAR DÉFAUT                    #
#############################################################
_FMT_PREFIX = re.compile(
    r"^(?:(?:Ratio_)?\d+(?:[.,]\d+)?x\d+(?:[.,]\d+)?_)+")

def _default_virage():
    # Pas de remontée des ombres ici : gérée par la section "Réglages
    # couleur" (slider Ombres) — les deux se chevauchaient (retour user).
    # hue/sat/light/mode viennent de RETOUCHE_LOT_VIRAGE_* (dernier état
    # enregistré via "Enregistrer comme réglages par défaut"), pas du
    # préréglage : l'utilisateur peut avoir dévié du préréglage de départ.
    C = CONSTANTS
    return {
        "enabled": C.RETOUCHE_LOT_VIRAGE_ENABLED,
        "preset": C.VIRAGE_DEFAULT_PRESET,
        "mode": C.RETOUCHE_LOT_VIRAGE_MODE,
        "hue": C.RETOUCHE_LOT_VIRAGE_HUE,
        "sat": C.RETOUCHE_LOT_VIRAGE_SAT,
        "light": C.RETOUCHE_LOT_VIRAGE_LIGHT,
    }


def _seg_ink(seg):
    """Texte noir sur le segment choisi, blanc ailleurs."""
    for i, c in enumerate(seg.controls):
        c.color = "#000000" if i == seg.selected_index else WHITE


def _update_in_place(dst, src):
    """Recopie récursivement `src` dans `dst` en conservant l'identité des
    dicts imbriqués (jamais `dst[k] = src[k]` sur un sous-dict) — les
    contrôles Flet capturent ces sous-dicts par référence à la
    construction de l'UI ; les remplacer désynchroniserait affichage et
    état. Utilisé par le bouton Réinitialiser."""
    for key, value in src.items():
        if isinstance(value, dict) and isinstance(dst.get(key), dict):
            _update_in_place(dst[key], value)
        else:
            dst[key] = value


def _why(exc):
    """Erreur de lecture / d'écriture en clair."""
    code = getattr(exc, "errno", None)
    if isinstance(exc, PermissionError) or code == errno.EROFS:
        return "protégé en écriture"
    if code == errno.ENOSPC:
        return "disque plein"
    if isinstance(exc, FileNotFoundError):
        return "introuvable"
    return str(exc) or type(exc).__name__


class _ErrorWatch:
    """stderr recopié : chaque erreur s'affiche aussi dans la fenêtre
    (elles ne se voyaient que dans Hub, réduit derrière — retour user)."""

    def __init__(self, stream, show):
        self._stream, self._show = stream, show
        self._seen = {}

    def write(self, text):
        if self._stream:
            self._stream.write(text)
        for line in text.splitlines():
            # Lignes en retrait = code cité par la trace, pas l'erreur.
            if line[:1].isspace() or not re.search(
                    r"(Error|Exception)\b", line):
                continue
            now = time.monotonic()
            # Une même erreur en boucle ne donne qu'une carte.
            if now - self._seen.get(line, -60) > 30:
                self._seen[line] = now
                try:
                    self._show(f"[ERREUR] {line[:300]}")
                except Exception:
                    pass  # fenêtre déjà fermée
        return len(text)

    def flush(self):
        if self._stream:
            self._stream.flush()

    def __getattr__(self, name):
        return getattr(self._stream, name)


def default_params():
    """Nouvelle copie des réglages par défaut (jamais partagée entre deux
    exécutions — chaque appelant doit avoir son propre dict mutable)."""
    C = CONSTANTS
    return {
        "denoise": {
            "enabled": C.RETOUCHE_LOT_DENOISE_ENABLED,
            "h": C.DENOISE_H, "h_color": C.DENOISE_H_COLOR,
            "template_window": C.DENOISE_TEMPLATE_WINDOW,
            "search_window": C.DENOISE_SEARCH_WINDOW,
        },
        "couleur": {
            "enabled": C.RETOUCHE_LOT_COULEUR_ENABLED,
            "auto_cast": C.RETOUCHE_LOT_COULEUR_AUTO_CAST,
            "exposure": C.RETOUCHE_LOT_COULEUR_EXPOSURE,
            "contrast": C.RETOUCHE_LOT_COULEUR_CONTRAST,
            "saturation": C.RETOUCHE_LOT_COULEUR_SATURATION,
            "hue": C.RETOUCHE_LOT_COULEUR_HUE,
            "white_balance": C.RETOUCHE_LOT_COULEUR_WHITE_BALANCE,
            "vibrance": C.RETOUCHE_LOT_COULEUR_VIBRANCE,
            "shadows": C.RETOUCHE_LOT_COULEUR_SHADOWS,
            "highlights": C.RETOUCHE_LOT_COULEUR_HIGHLIGHTS,
            "whites": C.RETOUCHE_LOT_COULEUR_WHITES,
            "blacks": C.RETOUCHE_LOT_COULEUR_BLACKS,
            "hsl": {**{b: {"h": 0, "s": 0, "l": 0}
                       for b in list(image_ops.HSL_BANDS) + ["autres"]},
                    "plage": {"h": 0, "s": 0, "l": 0, "from": 0,
                              "to": 120}},
        },
        "virage": _default_virage(),
        "lut": {
            "enabled": C.RETOUCHE_LOT_LUT_ENABLED,
            "name": C.RETOUCHE_LOT_LUT_NAME,
            "intensity": C.RETOUCHE_LOT_LUT_INTENSITY,
        },
        "nettete": {
            "enabled": C.RETOUCHE_LOT_NETTETE_ENABLED,
            "radius1": C.RETOUCHE_LOT_NETTETE_RADIUS1,
            "percent1": C.RETOUCHE_LOT_NETTETE_PERCENT1,
            "radius2": C.RETOUCHE_LOT_NETTETE_RADIUS2,
            "percent2": C.RETOUCHE_LOT_NETTETE_PERCENT2,
        },
        "grain": {
            "enabled": C.RETOUCHE_LOT_GRAIN_ENABLED,
            "ca": {"enabled": C.CA_ENABLED, "strength": C.CA_STRENGTH,
                   "axial_ratio": C.CA_AXIAL_RATIO},
            "desat": {"enabled": C.DESAT_ENABLED,
                      "shadow_threshold": C.DESAT_SHADOW_THRESHOLD,
                      "shadow_intensity": C.DESAT_SHADOW_INTENSITY,
                      "highlight_threshold": C.DESAT_HIGHLIGHT_THRESHOLD,
                      "highlight_intensity": C.DESAT_HIGHLIGHT_INTENSITY,
                      "midtone_boost": C.DESAT_MIDTONE_BOOST},
            "halation": {"enabled": C.HALATION_ENABLED,
                        "threshold": C.HALATION_THRESHOLD,
                        "radius": C.HALATION_RADIUS,
                        "intensity": C.HALATION_INTENSITY,
                        "red_shift": C.HALATION_RED_SHIFT},
            "bloom": {"enabled": C.BLOOM_ENABLED, "radius": C.BLOOM_RADIUS,
                     "intensity": C.BLOOM_INTENSITY},
            "structure": {"enabled": C.STRUCTURE_ENABLED,
                          "amount": C.STRUCTURE_AMOUNT,
                          "radius": C.STRUCTURE_RADIUS},
            "bokeh": {"enabled": False, "amount": 30, "focus": 0.2,
                      "dof": 10, "soft": 40, "highlights": 50},
            "vignette": {"enabled": C.VIGNETTE_ENABLED,
                         "amount": C.VIGNETTE_AMOUNT,
                         "size": C.VIGNETTE_SIZE,
                         "feather": C.VIGNETTE_FEATHER,
                         "roundness": C.VIGNETTE_ROUNDNESS},
            "mystique": {"enabled": C.MYSTIQUE_ENABLED,
                         "amount": C.MYSTIQUE_AMOUNT,
                         "softness": C.MYSTIQUE_SOFTNESS,
                         "shadows": C.MYSTIQUE_SHADOWS},
            "dramatic": {"enabled": C.DRAMATIC_ENABLED,
                         "amount": C.DRAMATIC_AMOUNT,
                         "contrast": C.DRAMATIC_CONTRAST,
                         "brightness": C.DRAMATIC_BRIGHTNESS,
                         "saturation": C.DRAMATIC_SATURATION},
            "brume": {"enabled": C.BRUME_ENABLED,
                      "amount": C.BRUME_AMOUNT, "depth": C.BRUME_DEPTH,
                      "warmth": C.BRUME_WARMTH,
                      "precise": C.BRUME_PRECISE,
                      "clouds": C.BRUME_CLOUDS,
                      "cloud_size": C.BRUME_CLOUD_SIZE,
                      "edge": C.BRUME_EDGE,
                      "bumps": C.BRUME_BUMPS,
                      "contrast": C.BRUME_CONTRAST,
                      "seed": 0, "visible": 0.0, "grain": 1.0,
                      "sx": 0.0, "sy": 0.0, "zone": 0.5,
                      "zone_w": 100, "zone_soft": 20, "height": 42, "holes": 0.0,
                      "holes_size": 0.8, "horizon": 0,
                      "horizon_tilt": 0, "ramp": 0.5,
                      "fond": C.BRUME_FOND,
                      "distort": C.BRUME_DISTORT,
                      "ground": C.BRUME_GROUND,
                      "ground_height": C.BRUME_GROUND_HEIGHT,
                      "show_depth": False, "volume": 1},
            "rayons": {"enabled": C.RAYONS_ENABLED, "x": C.RAYONS_X,
                       "y": C.RAYONS_Y, "length": C.RAYONS_LENGTH,
                       "intensity": C.RAYONS_INTENSITY,
                       "warmth": C.RAYONS_WARMTH,
                       "threshold": C.RAYONS_THRESHOLD,
                       "sun_size": C.RAYONS_SUN_SIZE,
                       "influence": C.RAYONS_INFLUENCE,
                       "depth": C.RAYONS_DEPTH,
                       "precise": C.RAYONS_PRECISE,
                       "parallel": C.RAYONS_PARALLEL,
                       "rays": C.RAYONS_RAYS,
                       "count": C.RAYONS_COUNT,
                       "ray_width": C.RAYONS_WIDTH,
                       "shadows": C.RAYONS_SHADOWS,
                       "volume": 1, "azimuth": 0, "elevation": 20,
                       "show_depth": False},
            "grain1": {"enabled": C.RETOUCHE_LOT_GRAIN1_ENABLED,
                      "amount": C.GRAIN_AMOUNT,
                      "size": C.GRAIN_SIZE, "color_ratio": C.GRAIN_COLOR_RATIO,
                      "shadow_boost": C.GRAIN_SHADOW_BOOST,
                      "floor": C.GRAIN_FLOOR,
                      "chroma_shift": C.GRAIN_CHROMA_SHIFT},
            "grain2": {"enabled": C.RETOUCHE_LOT_GRAIN2_ENABLED,
                      "amount": C.GRAIN2_AMOUNT,
                      "size": C.GRAIN2_SIZE,
                      "color_ratio": C.GRAIN2_COLOR_RATIO,
                      "shadow_boost": C.GRAIN2_SHADOW_BOOST,
                      "floor": C.GRAIN2_FLOOR,
                      "chroma_shift": C.GRAIN2_CHROMA_SHIFT},
        },
        "copyright": {
            "enabled": C.RETOUCHE_LOT_COPYRIGHT_ENABLED,
            "mode": C.RETOUCHE_LOT_COPYRIGHT_MODE,
            "custom_text": C.RETOUCHE_LOT_COPYRIGHT_CUSTOM_TEXT,
        },
        "masques": [],
        # Pinceau de profondeur : traits propres à la photo, jamais
        # dans les préréglages (cf. image_ops.depth_fix).
        "depth_fix": [],
    }


#############################################################
#                   PRÉRÉGLAGES NOMMÉS                      #
#############################################################
# Un préréglage = un fichier .json de paramètres, même format que le
# retouche_params.json déposé par chaque lot — les deux sont donc
# interchangeables : on peut déposer le fichier d'un lot réussi dans
# PRESETS_DIR pour en faire un préréglage.
#
# ponytail: pas de bouton Supprimer. Tout est lancé depuis Hub.pyw, dont la
# surface Fichiers sait déjà supprimer un .json — dupliquer ça ici
# ajouterait un dialogue de confirmation pour une action déjà accessible.
PRESETS_DIR = Path(__file__).resolve().parent / "presets_retouche"

# Un nom de préréglage devient un nom de fichier : tout ce qui n'est pas
# lettre/chiffre/espace/tiret/underscore est écarté, ce qui neutralise au
# passage « ../ » et les séparateurs de chemin (le nom vient d'un champ
# libre). Accents conservés : les noms sont en français.
_PRESET_NAME_RE = re.compile(r"[^\w \-]", re.UNICODE)


def sanitize_preset_name(name):
    """Nom de préréglage -> nom de fichier sûr, ou "" si rien n'en reste."""
    cleaned = _PRESET_NAME_RE.sub("", (name or "").strip())
    # Points de tête exclus : ils produiraient un fichier caché, invisible
    # dans la liste comme dans Hub.
    return cleaned.strip(" .")[:60].strip()


def list_presets():
    """Noms des préréglages disponibles, triés alphabétiquement."""
    if not PRESETS_DIR.is_dir():
        return []
    return sorted(p.stem for p in PRESETS_DIR.glob("*.json"))


def load_preset(name):
    """Paramètres d'un préréglage. Lève si le nom est vide ou introuvable."""
    safe = sanitize_preset_name(name)
    if not safe:
        raise ValueError("Nom de préréglage invalide.")
    with open(PRESETS_DIR / f"{safe}.json", "r", encoding="utf-8") as f:
        return json.load(f)


def save_preset(name, params):
    """Écrit un préréglage et renvoie le nom retenu (après nettoyage)."""
    safe = sanitize_preset_name(name)
    if not safe:
        raise ValueError("Nom de préréglage invalide.")
    PRESETS_DIR.mkdir(exist_ok=True)
    # Les retouches de la carte de profondeur suivent la photo, pas
    # le préréglage.
    params = {k: v for k, v in params.items() if k != "depth_fix"}
    with open(PRESETS_DIR / f"{safe}.json", "w", encoding="utf-8") as f:
        json.dump(params, f, indent=2, ensure_ascii=False)
    return safe


#############################################################
#              PIPELINE PURE (aperçu + batch)                #
#############################################################
def _scale_to_image(value_px, image):
    """Met à l'échelle une valeur calibrée à RETOUCHE_LOT_REFERENCE_PX vers
    la résolution réelle de `image` (côté le plus petit) — un même réglage
    produit un effet proportionnellement identique sur le proxy d'aperçu
    et sur l'export plein format, quelle que soit leur résolution."""
    return value_px * min(image.size) / CONSTANTS.RETOUCHE_LOT_REFERENCE_PX


def _round_odd(value, minimum=3):
    v = max(minimum, round(value))
    return v if v % 2 == 1 else v + 1


def apply_photo_overrides(params, overrides, name):
    """Réglages d'une photo : son jeu propre s'il existe, sinon `params`
    (réglages de départ)."""
    return overrides.get(name) or params


def _apply_light_color(result, c):
    """Réglages Lumière + Couleur (hors dominante) — section Base et
    masques locaux."""
    exposure = c["exposure"]
    if c.get("exposure_stops") and exposure:
        # Exposition « IL » : gain en lumière linéaire, ±3 IL à ±100 —
        # va jusqu'au noir / blanc, contrairement au décalage LAB.
        lin = (np.asarray(result, np.float32) / 255) ** 2.2
        lin *= 2 ** (exposure * 3 / 100)
        result = Image.fromarray((np.clip(lin, 0, 1) ** (1 / 2.2)
                                  * 255 + 0.5).astype(np.uint8))
        exposure = 0
    result = image_ops.apply_adjustments(
        result, exposure=exposure, contrast=c["contrast"],
        saturation=c["saturation"], hue=c["hue"],
        white_balance=c["white_balance"],
        vibrance=c.get("vibrance", 0))
    if c.get("hsl"):
        result = image_ops.hsl_mixer(result, c["hsl"])
    # Une seule courbe pour les 4 réglages de tons (un passage au lieu
    # de quatre) ; hautes lumières / ombres en local si activé.
    local = CONSTANTS.RETOUCHE_LOT_LOCAL_TONE
    if local:
        result = image_ops.apply_local_tone(
            result, c["highlights"], c["shadows"])
    return image_ops.apply_tone_curve(
        result, 0 if local else c["highlights"],
        0 if local else c["shadows"], c["whites"], c["blacks"])


def _has_adj(adj):
    """Au moins un curseur Lumière / Couleur d'un masque est réglé."""
    return any((adj or {}).get(k) for k in image_ops.MASK_ADJ_KEYS)


def run_pipeline(image, params, *, date_label=None, filename_stem="",
                 ref_size=None, cache=None):
    """Applique les étapes activées, dans l'ordre : débruiter → couleur →
    virage → LUT → netteté → grain pellicule → copyright. Pure PIL/image_ops,
    aucun appel Flet — appelée identique sur le proxy réduit (aperçu) et
    sur le plein format (batch). Part toujours d'une copie : ne mute
    jamais `image` (qui peut être un proxy mis en cache entre deux
    appels).

    Rayon de netteté et fenêtres de débruitage sont calibrés pour une
    image de RETOUCHE_LOT_REFERENCE_PX (côté le plus petit) puis mis à
    l'échelle vers la résolution réelle de `image` — sans ça, un même
    réglage de netteté paraît beaucoup plus fort sur le proxy d'aperçu
    (petit) que sur l'export plein format (retour user).

    `cache` (dict, aperçu seulement) : garde le résultat débruitage +
    couleur tant qu'ils ne changent pas — régler un masque ne refait plus
    le débruitage à chaque geste (~10 s par retouche, retour user)."""
    if cache is not None:
        # Masques sans aucun réglage (on place / déplace / dimensionne) :
        # l'image finale est identique → rendu précédent, sans calcul
        # (retour user : 10 s d'attente à chaque geste sur un masque vide).
        masks = params.get("masques", [])
        active = any(m.get("enabled", True) and (
            _has_adj(m) or _has_adj(m.get("out"))) for m in masks)
        full_key = (id(image), date_label, filename_stem, ref_size,
                    repr({k: v for k, v in params.items()
                          if k != "masques"}),
                    repr(masks) if active else "")
        if cache.get("full_key") == full_key:
            return cache["full"].copy()
    key = (id(image), repr(params["denoise"]), repr(params["couleur"]))
    if cache is not None and cache.get("key") == key:
        result = cache["result"].copy()
    else:
        result = _pipeline_base(image, params)
        if cache is not None:
            cache["key"], cache["result"] = key, result.copy()
    result = _pipeline_rest(result, params, date_label=date_label,
                            filename_stem=filename_stem, ref_size=ref_size,
                            image=image)
    if cache is not None:
        cache["full_key"], cache["full"] = full_key, result.copy()
    return result


def _pipeline_base(image, params):
    """Débruitage puis Lumière/Couleur globales."""
    result = image.copy()

    d = params["denoise"]
    if d["enabled"]:
        template_window = _round_odd(_scale_to_image(d["template_window"], image))
        search_window = _round_odd(_scale_to_image(d["search_window"], image),
                                   minimum=template_window + 2)
        result = image_ops.apply_denoise(
            result, h=d["h"], h_color=d["h_color"],
            template_window=template_window,
            search_window=search_window)

    c = params["couleur"]
    if c["enabled"]:
        if c["auto_cast"] > 0:
            # Avant les autres réglages : neutralise la dominante d'abord,
            # exposition/contraste/etc. affinent ensuite sur une base
            # déjà rééquilibrée plutôt que de composer avec le virage.
            result = image_ops.apply_auto_color_cast(
                result, strength=c["auto_cast"])
        result = _apply_light_color(result, c)
    return result


def _pipeline_rest(result, params, *, date_label, filename_stem, ref_size,
                   image):
    """Masques locaux puis virage, LUT, netteté, grain, copyright."""
    c = params["couleur"]
    # Masques locaux : mêmes réglages Lumière/Couleur, fondus selon le
    # masque (radial ou linéaire) par-dessus le résultat courant. Un
    # masque « lié » ajoute sa forme au précédent (union, puis inversion
    # et réglages du premier du groupe).
    groups = []
    for m in params.get("masques", []):
        if m.get("link") and groups:
            groups[-1].append(m)
        else:
            groups.append([m])
    depth = None
    fix = params.get("depth_fix")
    image_ops.depth_nb3 = bool(params.get("depth_nb3"))
    if any(m.get("type") == "depth" and m.get("enabled", True)
           for m in params.get("masques", [])):
        depth = image_ops.source_depth(image, fix)
    for lead, *linked in groups:
        # Réglages dans le masque et hors du masque (« out »), tous deux
        # calculés sur la même image de départ (retour user).
        sides = [(adj, inside) for adj, inside in (
            (lead, True), (lead.get("out"), False)) if _has_adj(adj)]
        if not lead.get("enabled", True) or not sides:
            continue
        alpha = None
        for m in [lead] + linked:
            if m.get("enabled", True):
                a = image_ops.mask_array({**m, "invert": False},
                                         *result.size, depth, image)
                alpha = a if alpha is None else np.maximum(alpha, a)
        if lead.get("invert"):
            alpha = 1 - alpha
        alpha = alpha[..., None]
        base = np.asarray(result, np.float32)
        total = base.copy()
        for adj, inside in sides:
            adjusted = np.asarray(_apply_light_color(result, adj),
                                  np.float32)
            total += (adjusted - base) * (alpha if inside else 1 - alpha)
        result = Image.fromarray(np.clip(total, 0, 255).astype(np.uint8))

    v = params["virage"]
    if v["enabled"]:
        # colorize_hsl/colorize_multiply repartent d'un gris pur (toute
        # trace de couleur de la photo d'origine est perdue) : le slider
        # Saturation de "Réglages couleur" n'avait donc aucun effet une
        # fois le virage actif (retour user). On le réutilise comme
        # multiplicateur sur l'intensité du virage lui-même — +100 double
        # la saturation de la teinte, -100 la ramène à 0 — plutôt que de
        # laisser ce slider sans effet visible dans ce cas.
        sat_scale = max(0.0, 1 + c["saturation"] / 100) if c["enabled"] else 1.0
        virage_sat = min(100, v["sat"] * sat_scale)
        if v["mode"] == "multiply":
            result = image_ops.colorize_multiply(
                result, v["hue"], virage_sat, v["light"])
        else:
            result = image_ops.colorize_hsl(result, v["hue"], virage_sat)

    lu = params["lut"]
    if lu["enabled"]:
        result = image_ops.apply_cube_lut(
            result, lu["name"], lu["intensity"])

    n = params["nettete"]
    if n["enabled"]:
        result = image_ops.apply_sharpen(
            result, radius1=_scale_to_image(n["radius1"], image),
            percent1=n["percent1"],
            radius2=_scale_to_image(n["radius2"], image),
            percent2=n["percent2"])

    g = params["grain"]
    if g["ca"]["enabled"]:
        a = g["ca"]
        result = image_ops.add_chromatic_aberration(
            result, a["strength"], a["axial_ratio"])
    if g["desat"]["enabled"]:
        a = g["desat"]
        result = image_ops.add_desaturate_extremes(
            result, a["shadow_threshold"], a["shadow_intensity"],
            a["highlight_threshold"], a["highlight_intensity"],
            a["midtone_boost"])
    if g["halation"]["enabled"]:
        a = g["halation"]
        result = image_ops.add_halation(
            result, a["threshold"], a["radius"], a["intensity"],
            a["red_shift"])
    if g["bloom"]["enabled"]:
        a = g["bloom"]
        result = image_ops.add_bloom(result, a["radius"], a["intensity"])
    fx = [("structure", image_ops.add_structure,
           ("amount", "radius")),
          ("dramatic", image_ops.add_dramatic,
           ("amount", "contrast", "brightness", "saturation")),
          ("mystique", image_ops.add_mystical,
           ("amount", "softness", "shadows")),
          ("brume", image_ops.add_haze,
           ("amount", "depth", "warmth", "precise", "clouds",
            "cloud_size", "show_depth", "ground",
            "ground_height", "fond", "distort", "edge", "contrast",
            "seed", "visible", "grain",
            "bumps", "volume", "sx", "sy", "horizon", "horizon_tilt",
            "ramp", "height", "holes", "holes_size")),
          ("rayons", image_ops.add_sunrays,
           ("x", "y", "length", "intensity", "warmth", "threshold",
            "sun_size", "influence", "depth", "precise", "rays",
            "count", "ray_width", "shadows", "parallel",
            "volume", "azimuth", "elevation", "show_depth")),
          ("bokeh", image_ops.add_bokeh,
           ("amount", "focus", "dof", "soft", "highlights")),
          ("vignette", image_ops.add_vignette,
           ("amount", "size", "feather", "roundness"))]
    # Une seule carte de profondeur, calculée sur la source, pour brume
    # et rayons (pas recalculée quand un réglage amont change).
    image_ops.pin_depth(image if any(
        g[n].get("enabled") for n in ("brume", "rayons")) else None, fix)
    for name, func, keys in fx:
        a = g.get(name)
        if a and a.get("enabled"):
            kw = {k: a[k] for k in keys if k in a}
            if name == "brume" and g["rayons"].get("enabled"):
                # Volume éclairé depuis le soleil des Rayons.
                kw["sun"] = (g["rayons"]["x"], g["rayons"]["y"])
            if name == "bokeh":
                kw["depth"] = image_ops.source_depth(image, fix)
            before = result
            if name == "brume":
                kw.update(depth=0.0, fond=1.0, visible=0.0, ground=0.0,
                          # Réglages retirés (retour user) : valeurs
                          # fixes, même sur d'anciennes photos.
                          contrast=CONSTANTS.BRUME_CONTRAST, holes=0.0,
                          sx=0.0, sy=0.0)
                # Intensité 0-1 = 0-0,4 de l'ancienne échelle (1 déjà
                # trop dense, retour user).
                kw["amount"] = float(kw.get("amount", 0)) * 0.55
                kw["far"] = image_ops.source_depth(image, fix)
                kw["f35"] = float(image.info.get("f35", 0))
            result = func(result, **kw)
            if name == "brume":
                b = np.asarray(before.convert("RGB"), np.float32)
                delta = np.asarray(result.convert("RGB"), np.float32) - b
                hh, ww = b.shape[:2]
                # Atmosphère : sa propre hauteur, pas la coupe au sol.
                m = image_ops.brume_mask(
                    image_ops.source_depth(image, fix),
                    {**a, "height": 100, "holes": 0, "sx": 0,
                     "sy": 0, "zone_soft": 20}, image)
                delta *= cv2.resize(m, (ww, hh), interpolation=cv2.
                                    INTER_LINEAR)[..., None]
                result = Image.fromarray(
                    np.clip(b + delta + 0.5, 0, 255).astype(np.uint8))
    if g["grain1"]["enabled"]:
        a = g["grain1"]
        result = image_ops.add_film_grain(
            result, a["amount"], a["size"], a["color_ratio"],
            a["shadow_boost"], a["floor"], a["chroma_shift"],
            ref_size=ref_size)
    if g["grain2"]["enabled"]:
        a = g["grain2"]
        result = image_ops.add_film_grain(
            result, a["amount"], a["size"], a["color_ratio"],
            a["shadow_boost"], a["floor"], a["chroma_shift"],
            ref_size=ref_size)

    cp = params["copyright"]
    if cp["enabled"]:
        if cp["mode"] == "custom" and cp["custom_text"]:
            label = cp["custom_text"]
        elif cp["mode"] == "filename":
            label = filename_stem
        else:
            label = date_label or filename_stem
        result = image_ops.add_copyright(result, label)

    return result.convert("RGB")


#############################################################
#                        HISTOGRAMME                         #
#############################################################
_HISTOGRAM_HEIGHT = 90
_HISTOGRAM_CHANNEL_COLORS = ((235, 70, 70), (70, 220, 100), (80, 150, 255))


def _remap_counts(counts_256, width):
    """Reprojette 256 bins sur `width` colonnes sans interpolation continue
    (même logique que Recadrage manuel.pyw)."""
    if width < 256:
        counts = np.zeros(width, dtype=np.float32)
        mapped_x = np.clip((np.arange(256, dtype=np.int32) * width) // 256,
                           0, width - 1)
        np.add.at(counts, mapped_x, counts_256)
    elif width > 256:
        mapped_x = np.round(np.linspace(0, 255, width)).astype(np.int32)
        counts = counts_256[mapped_x]
    else:
        counts = counts_256.copy()
    return counts


def render_histogram(pil_image, width, height=_HISTOGRAM_HEIGHT):
    """Histogramme RVB superposé (canaux semi-transparents), pour visualiser
    l'effet des réglages couleur/virage en temps réel."""
    arr = np.asarray(pil_image.convert("RGB"), dtype=np.uint8)
    base = Image.new("RGBA", (width, height), (20, 20, 26, 255))
    baseline = height - 1
    for ch, color in enumerate(_HISTOGRAM_CHANNEL_COLORS):
        counts_256 = np.bincount(
            arr[:, :, ch].ravel(), minlength=256)[:256].astype(np.float32)
        counts = _remap_counts(counts_256, width)
        peak = max(float(np.percentile(counts, 99.9)), 1.0)
        heights = np.clip((counts / peak) * (height - 1), 0, height - 1)
        layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        for x in range(width):
            if counts[x] <= 0 or heights[x] < 1:
                continue
            top_y = max(0, baseline - int(round(float(heights[x]))))
            draw.line([(x, baseline), (x, top_y)], fill=(*color, 140))
        base = Image.alpha_composite(base, layer)
    return base.convert("RGB")


#############################################################
#                           MAIN                             #
#############################################################
def main(page: ft.Page):
    CONSTANTS.attach_error_copy_snackbar(
        page, ignore=("Codec failed to produce an image",))
    page.title = "Retouche photo"
    page.theme_mode = ft.ThemeMode.DARK
    # Rail plus fin (retour user) — global : Flet ne permet pas de varier
    # l'épaisseur par curseur ni selon sa valeur, seule la couleur l'est.
    page.theme = ft.Theme(slider_theme=ft.SliderTheme(
        track_height=2, year_2023=True,
        thumb_color=WHITE,
        overlay_color=ft.Colors.with_opacity(0.08, WHITE),
        active_tick_mark_color=ft.Colors.TRANSPARENT,
        inactive_tick_mark_color=ft.Colors.TRANSPARENT),
        # Arrondi des boutons du Hub — repris de l'onglet IA, dont le
        # propre thème est ignoré une fois intégré (cf. _TabPage).
        **{k: cls(style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(
            radius=CONSTANTS.BUTTON_RADIUS)))
           for k, cls in (("button_theme", ft.ButtonTheme),
                          ("icon_button_theme", ft.IconButtonTheme),
                          ("text_button_theme", ft.TextButtonTheme),
                          ("outlined_button_theme", ft.OutlinedButtonTheme),
                          ("filled_button_theme", ft.FilledButtonTheme))})
    page.bgcolor = BG
    page.padding = 0
    page.run_task(ui_helpers.force_front, page)
    toasts = hub_toasts.Toasts(page)
    sys.stderr = _ErrorWatch(
        sys.stderr, lambda msg: page.run_task(toasts.show, msg, RED))

    folder_path = Path(os.environ.get(
        "FOLDER_PATH", str(Path(__file__).resolve().parent)))
    selected_files_str = os.environ.get("SELECTED_FILES", "")
    selected_files_set = (set(selected_files_str.split("|"))
                          if selected_files_str else None)
    all_files = sorted(
        f.name for f in folder_path.iterdir()
        if f.is_file() and f.suffix.upper() in EXTENSION
        and f.name != "watermark.png")
    file_names = ([f for f in all_files if f in selected_files_set]
                  if selected_files_set else all_files)

    if not file_names:
        page.add(ft.Text("Aucune image trouvée dans ce dossier.",
                         color=RED, size=CONSTANTS.TEXT_LG))
        return

    state = {
        "index": 0,
        "source_image": None,
        "proxy": None,
        "date_label": None,
        "live_req": 0,
        "live_lock": threading.Lock(),
        "live_running": False,
        "params": default_params(),
        # Chaque photo a ses propres réglages (retour user) :
        # {nom_fichier: params}. state["params"] contient ceux de la photo
        # affichée ("cur"), rangés dans "overrides" quand on la quitte ;
        # une photo jamais réglée part de "base".
        "overrides": {},
        "cur": None,
        "base": None,
        "checked": set(),
        "batch_ok": {},  # enregistrées par le lot : {nom: réglages}
        "out_dir": folder_path,
        # Résultats IA / Redresser en attente (nom → image pleine taille),
        # écrits sur disque seulement à « Valider ».
        # ponytail: tout en RAM, à revoir si on retouche des centaines
        # de photos IA dans une même session.
        "staged": {},
    }

    # Contrôles à resynchroniser quand le bouton Réinitialiser recharge
    # state["params"] depuis CONSTANTS.py — alimenté par _make_section,
    # _slider_row, _num_field et _grain_tile au fil de la construction de
    # l'UI ci-dessous.
    reset_registry = {"switches": [], "sliders": [], "fields": []}

    # ── Aperçu ────────────────────────────────────────────────────────
    # Pan/zoom natif Flet (même widget que le viewer plein écran de
    # Hub.pyw) : ft.InteractiveViewer a besoin d'un width/height explicite
    # (pas `expand`), sinon `constrained=True` le dimensionne sur le
    # rectangle CONTAIN de l'image au lieu du viewport voulu, et zoomer
    # agrandit l'image dans ce rectangle fixe au lieu du cadre disponible.
    # Taille de départ raisonnable ; recalculée d'après la résolution de
    # la fenêtre dans _apply_preview_size (page.on_resize).
    state["preview_w"], state["preview_h"] = 760, 560
    state["hist_w"] = 360
    image_display = ft.Image(src=_BLANK_SRC, gapless_playback=True,
                             fit=ft.BoxFit.CONTAIN,
                             width=state["preview_w"], height=state["preview_h"])
    # Avant / Après : l'original (proxy brut, encodé une fois par photo)
    # est posé par-dessus le rendu tant que le bouton est maintenu — rien
    # n'est recalculé ni à l'appui ni au relâchement.
    original_display = ft.Image(src=_BLANK_SRC, gapless_playback=True,
                                fit=ft.BoxFit.CONTAIN, visible=False,
                                width=state["preview_w"],
                                height=state["preview_h"])
    # Carte de profondeur posée par-dessus, comme l'original : la carte
    # est en cache, rien n'est re-rendu à l'affichage ni au retour.
    depth_display = ft.Image(src=_BLANK_SRC, gapless_playback=True,
                             fit=ft.BoxFit.CONTAIN, visible=False,
                             width=state["preview_w"],
                             height=state["preview_h"])

    # Pinceau de profondeur : on peint sur la carte affichée la distance
    # voulue (« ceci est proche / loin »). Traits dans
    # params["depth_fix"], coordonnées 0..1 de la photo.
    brush = {"on": False, "tool": 0, "size": 1.0, "value": 0.3,
             "edge": True, "cur": None, "hover": None}
    brush_ui = []  # rafraîchisseurs des blocs pinceau (Brume, Rayons…)
    brush_canvas = cv.Canvas(shapes=[], visible=False)
    depth_view = {"want": 0, "busy": False, "shown": False, "key": None}

    def _depth_fix_now():
        """Traits de la photo, plus celui en cours de tracé."""
        fix = list(state["params"].get("depth_fix") or [])
        if brush["cur"]:
            fix.append(brush["cur"])
        return fix

    def _depth_wanted():
        return ((depth_view["shown"] or brush["on"])
                and state["proxy"] is not None)

    def _render_depth():
        """Carte affichée recalculée en tâche de fond ; les demandes
        rapprochées (trait en cours) sont regroupées."""
        depth_view["want"] += 1
        if depth_view["busy"]:
            return
        depth_view["busy"] = True

        async def _apply(src):
            if src:
                depth_display.src = src
            depth_display.visible = True
            depth_display.update()
            # Voile « Création de la carte » posé par l'inférence : aucun
            # rendu d'aperçu en attente pour le lever.
            if (load_veil.opacity and state.get("rendered_req", 0)
                    >= state.get("live_req", 0)):
                ui_helpers.set_busy_veil(load_veil, False)
                load_veil.update()

        def work():
            try:
                while _depth_wanted():
                    want, proxy = depth_view["want"], state["proxy"]
                    fix = _depth_fix_now()
                    key = (id(proxy), repr(fix))
                    src = None
                    if key != depth_view["key"]:
                        # Même carte (et même cache) que les effets.
                        far = image_ops.source_depth(proxy, fix)
                        buf = io.BytesIO()
                        Image.fromarray(
                            (np.clip(far, 0, 1) * 255).astype(np.uint8)
                        ).save(buf, format="JPEG", quality=90)
                        src = ("data:image/jpeg;base64,"
                               + base64.b64encode(buf.getvalue()).decode())
                        depth_view["key"] = key
                    if not _depth_wanted():
                        break
                    page.run_task(_apply, src)
                    if depth_view["want"] == want:
                        break
            except Exception:
                import traceback
                traceback.print_exc()
            finally:
                depth_view["busy"] = False
        threading.Thread(target=work, daemon=True).start()

    def _depth_overlay():
        if _depth_wanted():
            _render_depth()
        elif depth_display.visible:
            depth_display.visible = False
            depth_display.update()

    def _show_depth(on):
        depth_view["shown"] = on
        _depth_overlay()

    # Photo changée, carte affichée : elle suit.
    state.setdefault("tick_hooks", []).append(
        lambda: depth_display.visible and _render_depth())

    def _brush_set(on):
        brush["on"], brush["cur"], brush["hover"] = on, None, None
        brush_canvas.visible = on
        preview_viewer.pan_enabled = not on
        preview_tap.mouse_cursor = ft.MouseCursor.PRECISE if on else None
        preview_viewer.update()
        preview_tap.update()
        _brush_draw()
        _brush_sync()
        _depth_overlay()
        if not on:
            # Aperçu (brume, flou, rayons) remis à jour à la sortie
            # seulement : pas de rendu complet à chaque trait sur le Pi.
            live_preview_tick()

    def _brush_sync():
        for refresh in brush_ui:
            refresh()

    def _brush_hex(v):
        g = int(round(np.clip(v, 0, 1) * 255))
        return f"#{g:02x}{g:02x}{g:02x}"

    def _brush_draw():
        w, h = image_display.width or 1, image_display.height or 1
        rpx = brush["size"] / 100 * max(w, h)
        shapes = []
        cur = brush["cur"]
        if cur:
            pts = [(x * w, y * h) for x, y in cur["p"]]
            path = [cv.Path.MoveTo(*pts[0])] + [
                cv.Path.LineTo(*p) for p in pts[1:]]
            if len(pts) == 1:
                path.append(cv.Path.LineTo(pts[0][0] + 0.01, pts[0][1]))
            color = RED if cur["v"] is None else ORANGE
            shapes.append(cv.Path(path, paint=ft.Paint(
                color=ft.Colors.with_opacity(0.3, color),
                style=ft.PaintingStyle.STROKE, stroke_width=2 * rpx,
                stroke_cap=ft.StrokeCap.ROUND,
                stroke_join=ft.StrokeJoin.ROUND)))
        if brush["hover"]:
            x, y = brush["hover"]
            fill = (RED if brush["tool"] == 1
                    else _brush_hex(brush["value"]))
            shapes += [
                cv.Circle(x, y, rpx, paint=ft.Paint(
                    color=fill, style=ft.PaintingStyle.STROKE,
                    stroke_width=3)),
                cv.Circle(x, y, rpx + 2, paint=ft.Paint(
                    color=ORANGE, style=ft.PaintingStyle.STROKE,
                    stroke_width=1.5))]
        brush_canvas.shapes = shapes
        brush_canvas.update()

    def _brush_hover(e):
        if not brush["on"]:
            return
        brush["hover"] = (e.local_position.x, e.local_position.y)
        _brush_draw()

    def _brush_exit(e):
        if brush["on"] and brush["hover"]:
            brush["hover"] = None
            _brush_draw()

    def _brush_pick(x, y):
        """Pipette : distance de la carte (corrigée) sous le curseur."""
        fx, fy = _to_image_frac(x, y)
        far = image_ops.source_depth(state["proxy"], _depth_fix_now())
        hh, ww = far.shape
        brush["value"] = round(float(far[
            int(np.clip(fy * hh, 0, hh - 1)),
            int(np.clip(fx * ww, 0, ww - 1))]), 2)
        brush["tool"] = 0
        _brush_sync()

    def _brush_down(e):
        x, y = e.local_position.x, e.local_position.y
        brush["hover"] = (x, y)
        if brush["tool"] == 2:
            brush["cur"] = None
            _brush_pick(x, y)
            return
        fx, fy = _to_image_frac(x, y)
        erase = brush["tool"] == 1
        brush["cur"] = {"p": [[round(fx, 4), round(fy, 4)]],
                        "r": round(brush["size"] / 100, 4),
                        "v": None if erase else round(brush["value"], 3),
                        "e": brush["edge"] and not erase}
        _brush_draw()
        _render_depth()

    def _brush_move(e):
        cur = brush["cur"]
        x, y = e.local_position.x, e.local_position.y
        brush["hover"] = (x, y)
        if cur:
            w, h = image_display.width or 1, image_display.height or 1
            fx, fy = _to_image_frac(x, y)
            px, py = cur["p"][-1]
            # Un point par quart de rayon : traits légers dans les
            # réglages.
            if math.hypot((fx - px) * w, (fy - py) * h) \
                    >= max(1.0, brush["size"] / 400 * max(w, h)):
                cur["p"].append([round(fx, 4), round(fy, 4)])
                _render_depth()
        _brush_draw()

    def _brush_up(e=None):
        cur = brush["cur"]
        if not cur:
            return
        brush["cur"] = None
        state["params"].setdefault("depth_fix", []).append(cur)
        _brush_draw()
        _render_depth()
        _brush_sync()

    def _brush_undo(e=None):
        fix = state["params"].get("depth_fix") or []
        if fix:
            fix.pop()
            _render_depth()
            _brush_sync()

    def _brush_clear(e=None):
        def _go():
            state["params"]["depth_fix"] = []
            _render_depth()
            _brush_sync()
            if not brush["on"]:
                live_preview_tick()
        if state["params"].get("depth_fix"):
            ui_helpers.confirm_dialog(
                page, "Effacer les retouches de la carte ?", _go,
                {"white": WHITE}, confirm_label="Effacer",
                confirm_color=RED)

    # Pipette (Blanc / Peau) : un tap sur l'aperçu prend la zone cliquée
    # comme référence. Coordonnées locales = espace non zoomé de l'image.
    pick = {"mode": None}

    def _to_image_frac(x, y):
        """Position locale sur l'aperçu → fraction (0..1) de l'image,
        bornée (rendu CONTAIN : marges de part et d'autre)."""
        proxy = state["proxy"]
        w, h = image_display.width, image_display.height
        scale = min(w / proxy.width, h / proxy.height)
        fx = (x - (w - proxy.width * scale) / 2) / (proxy.width * scale)
        fy = (y - (h - proxy.height * scale) / 2) / (proxy.height * scale)
        return min(1, max(0, fx)), min(1, max(0, fy))

    sel_rect = ft.Container(
        border=ft.Border.all(1, BLUE), visible=False,
        bgcolor=ft.Colors.with_opacity(0.15, BLUE))

    # Poignées des masques (onglet Masques), au-dessus de l'aperçu.
    mask_canvas = cv.Canvas(shapes=[], visible=False)

    def _armed():
        return pick["mode"] is not None and state["proxy"] is not None

    # « Placer le soleil » : clic ou glisser sur l'aperçu, hors cadre
    # permis en glissant au-delà des bords de l'image.
    sun = {"on": False}
    sun_marker = ft.Container(
        content=ft.Icon(ft.Icons.WB_SUNNY, color=ORANGE, size=28),
        width=28, height=28, visible=False)

    # « Placer l'horizon » : ligne glissée sur l'aperçu (Brume).
    hz = {"on": False}
    hz_line = ft.Container(height=3, bgcolor=ORANGE, visible=False)
    # Poignées : bouts (pencher) et centre (déplacer toute la ligne).
    hz_dots = [ft.Container(width=d, height=d, border_radius=d / 2,
                            bgcolor=ORANGE, visible=False,
                            border=ft.Border.all(2, ft.Colors.WHITE))
               for d in (14, 22, 14)]

    def _place_hz():
        proxy = state["proxy"]
        if proxy is None:
            return
        w, h = image_display.width, image_display.height
        scale = min(w / proxy.width, h / proxy.height)
        b = state["params"]["grain"]["brume"]
        y = b.get("horizon", 0) or 50
        iw, ih = proxy.width * scale, proxy.height * scale
        hz_line.left = (w - iw) / 2
        hz_line.width = iw
        hz_line.top = (h - ih) / 2 + y / 100 * ih - 1
        hz_line.rotate = ft.Rotate(math.atan2(
            b.get("horizon_tilt", 0) / 100 * ih, iw))
        hz_line.visible = hz["on"]
        hz_line.update()
        t = b.get("horizon_tilt", 0) / 100 * ih
        yc = hz_line.top + 1
        for k, dot in enumerate(hz_dots):
            dot.left = hz_line.left + iw * k / 2 - dot.width / 2
            dot.top = yc + t * (k - 1) / 2 - dot.height / 2
            dot.visible = hz["on"]
            dot.update()

    def _move_hz(x, y):
        # Tiers gauche / droit : on penche la ligne par ce bout (l'autre
        # reste fixe) ; centre : on la déplace entière.
        fx, fy = _to_image_frac_raw(x, y)
        b = state["params"]["grain"]["brume"]
        c, t = b.get("horizon", 0) or 50, b.get("horizon_tilt", 0)
        fy *= 100
        if fx < 1 / 3:
            right = c + t / 2
            c, t = (fy + right) / 2, right - fy
        elif fx > 2 / 3:
            left = c - t / 2
            c, t = (left + fy) / 2, fy - left
        else:
            c = fy
        b["horizon"] = round(min(100, max(1, c)), 1)
        b["horizon_tilt"] = round(max(-100, min(100, t)), 1)
        _place_hz()
        live_preview_tick()

    def _toggle_hz():
        if state["proxy"] is None:
            return
        hz["on"] = not hz["on"]
        btn = state["hz_btn"]
        btn.style.color = ORANGE if hz["on"] else WHITE
        btn.style.side = ft.BorderSide(1, ORANGE if hz["on"] else GREY)
        btn.update()
        preview_tap.mouse_cursor = (ft.MouseCursor.PRECISE if hz["on"]
                                    else None)
        preview_viewer.pan_enabled = not hz["on"]
        preview_tap.update()
        preview_viewer.update()
        _place_hz()

    def _to_image_frac_raw(x, y):
        proxy = state["proxy"]
        w, h = image_display.width, image_display.height
        scale = min(w / proxy.width, h / proxy.height)
        fx = (x - (w - proxy.width * scale) / 2) / (proxy.width * scale)
        fy = (y - (h - proxy.height * scale) / 2) / (proxy.height * scale)
        return fx, fy

    def _place_marker():
        r = state["params"]["grain"]["rayons"]
        proxy = state["proxy"]
        if proxy is None:
            return
        w, h = image_display.width, image_display.height
        scale = min(w / proxy.width, h / proxy.height)
        ox = (w - proxy.width * scale) / 2
        oy = (h - proxy.height * scale) / 2
        sun_marker.left = ox + r["x"] / 100 * proxy.width * scale - 14
        sun_marker.top = oy + r["y"] / 100 * proxy.height * scale - 14
        sun_marker.visible = sun["on"]
        sun_marker.update()

    def _move_sun(x, y):
        fx, fy = _to_image_frac_raw(x, y)
        r = state["params"]["grain"]["rayons"]
        r["x"] = round(min(150, max(-50, fx * 100)))
        r["y"] = round(min(150, max(-50, fy * 100)))
        r["enabled"] = True
        _place_marker()
        live_preview_tick()

    def _toggle_sun():
        if state["proxy"] is None:
            return
        sun["on"] = not sun["on"]
        btn = state["sun_btn"]
        btn.style.color = ORANGE if sun["on"] else WHITE
        btn.style.side = ft.BorderSide(1, ORANGE if sun["on"] else GREY)
        btn.update()
        preview_tap.mouse_cursor = (ft.MouseCursor.PRECISE if sun["on"]
                                    else None)
        preview_viewer.pan_enabled = not sun["on"]
        preview_tap.update()
        preview_viewer.update()
        _place_marker()
        if not sun["on"]:
            _sync_controls_from_params()

    def _on_preview_pan_down(e):
        if hz["on"]:
            _move_hz(e.local_position.x, e.local_position.y)
            return
        if brush["on"]:
            _brush_down(e)
            return
        if sun["on"]:
            _move_sun(e.local_position.x, e.local_position.y)
            return
        if state.get("tab") == "masks":
            _mask_pan_down(e)
            return
        if _armed():
            pick["start"] = (e.local_position.x, e.local_position.y)

    def _on_preview_pan_update(e):
        if hz["on"]:
            _move_hz(e.local_position.x, e.local_position.y)
            return
        if brush["on"]:
            _brush_move(e)
            return
        if sun["on"]:
            _move_sun(e.local_position.x, e.local_position.y)
            return
        if state.get("tab") == "masks":
            _mask_pan_update(e)
            return
        if not _armed() or not pick.get("start"):
            return
        (x0, y0), x1, y1 = (pick["start"], e.local_position.x,
                            e.local_position.y)
        sel_rect.left, sel_rect.top = min(x0, x1), min(y0, y1)
        sel_rect.width, sel_rect.height = abs(x1 - x0), abs(y1 - y0)
        sel_rect.visible = True
        sel_rect.update()

    def _on_preview_pan_end(e):
        if brush["on"]:
            _brush_up()
            return
        if sun["on"]:
            _sync_controls_from_params()
            return
        if state.get("tab") == "masks":
            _mask_pan_end(e)
            return
        if not _armed() or not sel_rect.visible:
            return
        x0, y0 = _to_image_frac(sel_rect.left, sel_rect.top)
        x1, y1 = _to_image_frac(sel_rect.left + sel_rect.width,
                                sel_rect.top + sel_rect.height)
        sel_rect.visible = False
        sel_rect.update()
        pick["start"] = None
        if pick["mode"] == "hsl":
            return
        _apply_wb(image_ops.auto_white_balance(
            state["proxy"], pick["mode"], (x0, y0, x1, y1)))

    def _on_preview_tap(e):
        # Simple clic : petit carré (~3 % du grand côté) autour du point.
        if hz["on"]:
            _move_hz(e.local_position.x, e.local_position.y)
            return
        if brush["on"]:
            _brush_up()  # clic sans glisser : une touche ronde
            return
        if sun["on"]:
            _move_sun(e.local_position.x, e.local_position.y)
            _sync_controls_from_params()
            return
        if not _armed():
            return
        fx, fy = _to_image_frac(e.local_position.x, e.local_position.y)
        if pick["mode"] == "hsl":
            proxy = state["proxy"].convert("RGB")
            x = min(proxy.width - 1, int(fx * proxy.width))
            y = min(proxy.height - 1, int(fy * proxy.height))
            _select_band(image_ops.nearest_hsl_band(proxy.getpixel((x, y))))
            return
        r = 0.015
        _apply_wb(image_ops.auto_white_balance(
            state["proxy"], pick["mode"], (fx - r, fy - r, fx + r, fy + r)))

    preview_tap = ft.GestureDetector(
        content=ft.Stack([image_display, original_display, depth_display,
                          sel_rect, mask_canvas, brush_canvas, sun_marker,
                          hz_line, *hz_dots]),
        on_hover=_brush_hover, on_exit=_brush_exit, hover_interval=30,
        on_secondary_tap_down=lambda e: brush["on"] and _brush_pick(
            e.local_position.x, e.local_position.y),
        on_tap_up=_on_preview_tap, on_pan_down=_on_preview_pan_down,
        on_pan_update=_on_preview_pan_update,
        on_pan_end=_on_preview_pan_end)
    preview_viewer = ft.InteractiveViewer(
        content=ft.Container(preview_tap, alignment=ft.Alignment.CENTER),
        min_scale=1.0, max_scale=6.0,
        pan_enabled=True, scale_enabled=True, constrained=True,
        width=state["preview_w"], height=state["preview_h"],
        clip_behavior=ft.ClipBehavior.HARD_EDGE)
    # Voile de chargement (le même que la synchro Notion de l'Agenda) posé
    # sur l'original pendant le calcul des réglages d'une photo.
    load_veil = ui_helpers.busy_veil("Application des réglages…", BLUE)
    veil_text = load_veil.content.controls[1]

    def _depth_veil():
        if state.get("batch"):
            return

        async def _show():
            veil_text.value = "Création de la carte de profondeur…"
            ui_helpers.set_busy_veil(load_veil, True)
            load_veil.update()
        try:
            page.run_task(_show)
        except RuntimeError:
            pass
    image_ops.on_depth = _depth_veil
    preview_container = ft.Container(
        content=ft.Stack([preview_viewer, load_veil]),
        width=state["preview_w"] + 16, height=state["preview_h"] + 16,
        bgcolor=DARK, border_radius=8, padding=8,
        alignment=ft.Alignment.CENTER)
    histogram_image = ft.Image(src=_BLANK_SRC, gapless_playback=True,
                               fit=ft.BoxFit.FILL, border_radius=6,
                               width=state["hist_w"], height=_HISTOGRAM_HEIGHT)
    counter_text = ft.Text("", size=CONSTANTS.TEXT_SM, color=WHITE)

    _ROW_SPACING = CONSTANTS.SPACE_LG
    _RAIL_W = 52
    _FILMSTRIP_H = 96
    # Colonne droite commune à tous les onglets (retour user) : même
    # largeur, même fond, « Valider » épinglé en bas.
    _PANEL_W = 380
    _BAR_H = 44

    def _proxy_max_px():
        """Résolution cible du proxy d'aperçu, calée sur la taille réelle du
        widget plutôt que sur une constante fixe (cf. image_ops)."""
        return image_ops.preview_max_px(
            max(state["preview_w"], state["preview_h"]),
            CONSTANTS.RETOUCHE_LOT_PREVIEW_MAX_PIXELS,
            CONSTANTS.RETOUCHE_LOT_PREVIEW_CEILING)

    def _rebuild_proxy():
        """Reconstruit le proxy depuis l'original si la cible a changé.

        Renvoie True si le proxy a été remplacé (l'appelant enchaîne alors
        sur live_preview_tick()).
        """
        img = state["source_image"]
        if img is None:
            return False
        target = _proxy_max_px()
        current = state.get("proxy_max_px")
        # Les micro-variations sont ignorées : page.on_resize se déclenche en
        # continu pendant le glissement d'un bord de fenêtre, et
        # ré-échantillonner l'original (plusieurs dizaines de mégapixels) à
        # chaque événement coûte bien plus cher que la boucle d'aperçu.
        if current and abs(target - current) <= 0.1 * current:
            return False
        ratio = min(target / img.width, target / img.height, 1.0)
        # Aperçu seulement : un détourage RGBA cassait l'encodage JPEG.
        img = img.convert("RGB") if img.mode != "RGB" else img
        if ratio < 1.0:
            state["proxy"] = img.resize(
                (max(1, round(img.width * ratio)),
                 max(1, round(img.height * ratio))),
                Image.Resampling.BICUBIC)
        else:
            state["proxy"] = img.copy()
        state["proxy_max_px"] = target
        _fit_stage()
        buf = io.BytesIO()
        image_ops.to_display_profile(state["proxy"]).save(
            buf, format="JPEG", quality=92)
        original_display.src = ("data:image/jpeg;base64,"
                                + base64.b64encode(buf.getvalue()).decode())
        return True

    def _fit_stage():
        """Image, original et poignées au format exact de la photo,
        centrés par Flutter : aucune marge à deviner côté Python (sur
        Mac, la marge calculée ne collait pas → masques décalés)."""
        w, h = state["preview_w"], state["preview_h"]
        proxy = state["proxy"]
        if proxy is not None:
            k = min(w / proxy.width, h / proxy.height)
            w, h = proxy.width * k, proxy.height * k
        for c in (image_display, original_display, depth_display,
                  mask_canvas, brush_canvas):
            c.width, c.height = w, h

    def _apply_preview_size(e=None):
        """Colonne outils (gauche) = 40 % de la largeur de fenêtre en
        pixels fixes ; la colonne aperçu (droite) prend tout le reste (pas
        une fraction devinée : largeur de fenêtre moins colonne outils
        moins l'espacement du Row, page.padding étant à 0)."""
        page_w = int(getattr(e, "width", None) or page.width or 1400)
        page_h = int(getattr(e, "height", None) or page.height or 900)
        # Disposition LightCraft : la photo prend toute la place à gauche,
        # colonne de réglages à largeur fixe à droite, rail d'icônes au bord.
        right_w = _PANEL_W
        controls_container.width = right_w
        left_w = max(420, page_w - right_w - _RAIL_W - 2 * _ROW_SPACING)
        h = max(300, page_h - _FILMSTRIP_H - _BAR_H - 4 * CONSTANTS.SPACE_MD)
        w = left_w - CONSTANTS.SPACE_LG
        state["preview_w"], state["preview_h"] = w, h
        preview_viewer.width, preview_viewer.height = w, h
        _fit_stage()
        preview_container.width, preview_container.height = left_w, h + 16
        state["hist_w"] = right_w - 2 * CONSTANTS.SPACE_MD
        histogram_image.width = state["hist_w"]
        controls_container.update()
        preview_container.update()
        histogram_image.update()
        # L'aperçu a changé de taille : le proxy doit suivre, sinon on
        # continue d'afficher une image rendue pour l'ancienne fenêtre.
        _rebuild_proxy()
        live_preview_tick()

    page.on_resize = _apply_preview_size

    def _live_preview_loop():
        failures = 0
        while True:
            with state["live_lock"]:
                request_seen = state["live_req"]
            proxy = state["proxy"]
            name = file_names[state["index"]]
            date_label = state["date_label"]
            stem = Path(name).stem
            if proxy is None or state["source_image"] is None:
                # Photo pas encore chargée : rien à rendre, le chargement
                # redemandera un aperçu.
                with state["live_lock"]:
                    state["live_running"] = False
                return
            try:
                # Copie : curseurs et poignées de masque écrivent dans ces
                # dicts pendant le rendu (« dictionary changed size »).
                params_copy = copy.deepcopy(state["params"])
                t0 = time.perf_counter()
                # Glissement en cours : aperçu à 300 px de large (on voit
                # où vont les volutes), la pleine qualité revient au
                # relâchement.
                src_img, cache_name = proxy, "base_cache"
                if state.get("dragging"):
                    half = state.get("half")
                    if not half or half[0] is not proxy:
                        k = min(1.0, 300 / proxy.width)
                        half = (proxy, proxy.resize(
                            (max(1, round(proxy.width * k)),
                             max(1, round(proxy.height * k))),
                            Image.Resampling.BILINEAR))
                        state["half"] = half
                    src_img, cache_name = half[1], "half_cache"
                result = run_pipeline(
                    src_img, params_copy, date_label=date_label,
                    filename_stem=stem,
                    ref_size=state["source_image"].size,
                    cache=state.setdefault(cache_name, {}))
                took = time.perf_counter() - t0
                if took > 2:
                    print(f"[aperçu] rendu lent : {took:.1f} s "
                          f"({proxy.width}x{proxy.height})")
                buf = io.BytesIO()
                image_ops.to_display_profile(result).save(
                    buf, format="JPEG", quality=92)
                src = ("data:image/jpeg;base64,"
                      + base64.b64encode(buf.getvalue()).decode())
                hist_img = render_histogram(result, state["hist_w"])
                hbuf = io.BytesIO()
                hist_img.save(hbuf, format="PNG")
                hist_src = ("data:image/png;base64,"
                           + base64.b64encode(hbuf.getvalue()).decode())
            except Exception as exc:
                src = None
                hist_src = None
                # Rendu raté sur un état en cours de modification : on
                # réessaie, sinon l'aperçu resterait figé sur l'image
                # précédente (réglage de masque « disparu », retour user).
                failures += 1
                print(f"[aperçu] rendu échoué ({failures}) : {exc!r}")
                if failures <= 3:
                    time.sleep(0.05)
                    continue
                print(f"Aperçu impossible : {exc!r}", file=sys.stderr)

                async def _unveil():
                    if state.get("batch"):
                        return
                    ui_helpers.set_busy_veil(load_veil, False)
                    load_veil.update()
                page.run_task(_unveil)

            if src:
                failures = 0

                async def _apply(src=src, hist_src=hist_src, proxy=proxy,
                                 req=request_seen):
                    if proxy is not state["proxy"]:
                        return  # rendu d'une photo précédente
                    image_display.src = src
                    image_display.update()
                    state["rendered_req"] = req
                    # Le voile ne tombe qu'avec le rendu des derniers
                    # réglages : un rendu intermédiaire (ancienne valeur)
                    # le faisait tomber alors que le calcul continuait.
                    if (load_veil.opacity and not state.get("batch")
                            and req >= state["live_req"]):
                        ui_helpers.set_busy_veil(load_veil, False)
                        load_veil.update()
                    _refresh_filmstrip()
                    if hist_src:
                        histogram_image.src = hist_src
                        histogram_image.update()
                page.run_task(_apply)

            with state["live_lock"]:
                if state["live_req"] == request_seen:
                    state["live_running"] = False
                    return
            time.sleep(0.03)

    def _veil_if_slow(req):
        """Voile si le rendu de `req` n'est pas affiché après 300 ms —
        évite le clignotement sur les rendus rapides ; jamais pendant le
        glisser d'un curseur (l'image doit rester lisible)."""
        if (state.get("rendered_req", 0) >= req or state.get("dragging")
                or state.get("batch")):
            return

        async def _show():
            if state.get("rendered_req", 0) < req:
                veil_text.value = "Application des réglages…"
                ui_helpers.set_busy_veil(load_veil, True)
                load_veil.update()
        try:
            page.run_task(_show)
        except RuntimeError:
            pass

    def live_preview_tick():
        for hook in state.setdefault("tick_hooks", []):
            hook()
        with state["live_lock"]:
            state["live_req"] += 1
            # Plus de voile sur un réglage (retour user : il cachait la
            # modification en cours) — seulement au chargement d'une photo.
            if state["live_running"]:
                return
            state["live_running"] = True
        threading.Thread(target=_live_preview_loop, daemon=True).start()

    def _store_photo():
        """Range les réglages de la photo affichée dans overrides."""
        if state["cur"] is not None:
            state["overrides"][state["cur"]] = copy.deepcopy(
                state["params"])

    def _leave_photo():
        _store_photo()
        state["cur"] = None

    def _enter_photo(name):
        if state["base"] is None:
            state["base"] = copy.deepcopy(state["params"])
        _update_in_place(state["params"], copy.deepcopy(
            state["overrides"].get(name) or state["base"]))
        state["cur"] = name

    def _photo_params(name):
        if name == state["cur"]:
            return state["params"]
        return state["overrides"].get(name) or state["base"]

    def _is_edited(name):
        # Déjà enregistrée par un lot en partie raté : seules les autres
        # sont à refaire, sauf si on l'a retouchée depuis.
        if (name not in state["staged"] and name in state["batch_ok"]
                and state["batch_ok"][name] == _photo_params(name)):
            return False
        return name in state["staged"] or (
            state["base"] is not None
            and _photo_params(name) != state["base"])

    def _apply_to(names, after=None):
        """Déploie les réglages de la photo affichée sur `names`.

        Confirmation si ça écrase des retouches propres à d'autres photos
        (retour audit : « Appliquer à toutes » effaçait tout en silence).
        """
        def _go():
            for n in names:
                if n != state["cur"]:
                    # Chaque photo garde sa carte de profondeur retouchée.
                    own = copy.deepcopy(
                        _photo_params(n).get("depth_fix", []))
                    state["overrides"][n] = dict(
                        copy.deepcopy(state["params"]), depth_fix=own)
            _refresh_filmstrip()
            if after:
                after()
        lost = [n for n in names if n != state["cur"] and _is_edited(n)
                and _photo_params(n) != state["params"]]
        if not lost:
            return _go()
        ui_helpers.confirm_dialog(
            page, f"Remplacer {len(lost)} retouche"
                  f"{'s' if len(lost) > 1 else ''} ?",
            _go, {"white": WHITE}, confirm_label="Remplacer",
            confirm_color=RED)

    def _apply_to_checked(e):
        def _clear():
            state["checked"].clear()
            for c in thumb_checks:
                c.value = False
            apply_sel_btn.disabled = True
            page.update()
        _apply_to(list(state["checked"]), _clear)

    def _apply_to_all(e):
        _apply_to(file_names)

    def _on_check(name, value):
        (state["checked"].add if value else state["checked"].discard)(name)
        if value:
            state["anchor"] = file_names.index(name)
        apply_sel_btn.disabled = not state["checked"]
        apply_sel_btn.update()

    def _trim_memory():
        """Rend au système la mémoire des photos quittées (audit : +5 Mo
        par photo sous Linux, glibc garde ses arènes)."""
        gc.collect()
        try:
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except (OSError, AttributeError):
            pass  # ponytail: macOS/Windows rendent déjà la mémoire

    def load_representative(idx):
        # Voile si décodage + premier rendu dépassent 300 ms (le rendu
        # demandé en fin de fonction sera le n° live_req + 1).
        threading.Timer(0.3, _veil_if_slow,
                        (state["live_req"] + 1,)).start()
        idx = max(0, min(idx, len(file_names) - 1))
        name = file_names[idx]
        path = folder_path / name
        try:
            raw = Image.open(path)
            state["date_label"] = image_ops.get_date_taken(raw)
            img = state["staged"].get(name) or image_ops.open_srgb(path)
        except Exception as exc:
            counter_text.value = f"Erreur : {exc}"
            page.update()
            return
        _leave_photo()
        state["index"] = idx
        _enter_photo(name)
        state["source_image"] = img
        state["proxy_max_px"] = None  # force la reconstruction ci-dessous
        _rebuild_proxy()
        # Original tout de suite, en attendant le rendu.
        image_display.src = original_display.src
        preview_viewer.update()
        counter_text.value = f"{idx + 1} / {len(file_names)} — {name}"
        w, h = img.size
        photo_info.content.value = (
            f"{w} × {h} px · {w * h / 1e6:.1f} Mpx · "
            f"{os.path.getsize(path) / 1e6:.1f} Mo").replace(".", ",")
        photo_info.visible = True
        _refresh_filmstrip()
        # Miniature courante toujours visible (retour audit).
        _trim_memory()
        pitch = _FILMSTRIP_H - 4 + CONSTANTS.SPACE_SM
        page.run_task(filmstrip.scroll_to,
                      offset=max(0, idx * pitch - 3 * pitch), duration=200)
        _sync_controls_from_params()
        live_preview_tick()

    def _prev(e):
        load_representative(state["index"] - 1)

    def _next(e):
        load_representative(state["index"] + 1)

    # ── Bande de miniatures (filmstrip, à la LightCraft) ──────────────
    # Remplace les flèches ‹ › : un clic choisit la photo de l'aperçu.
    # Pastille = photo avec ses propres réglages.
    thumb_cells = []
    thumb_checks = []
    thumb_wraps = []
    for _i, _name in enumerate(file_names):
        _img = ft.Image(src=_BLANK_SRC, fit=ft.BoxFit.COVER,
                        width=_FILMSTRIP_H - 12, height=_FILMSTRIP_H - 12,
                        border_radius=4, gapless_playback=True)
        _badge = ft.Container(
            content=ft.Icon(ft.Icons.EDIT, size=12, color=DARK),
            bgcolor=BLUE, border_radius=10, padding=3,
            right=3, top=3, visible=False)
        _check = ft.Checkbox(
            value=False, left=0, top=0, active_color=BLUE,
            check_color=DARK, fill_color={
                ft.ControlState.SELECTED: BLUE,
                ft.ControlState.DEFAULT: ft.Colors.with_opacity(0.5, DARK)},
            on_change=lambda e, n=_name: _on_check(n, e.control.value))
        _cell = ft.Container(
            content=ft.Stack([_img, _badge, _check]), padding=2, border_radius=6,
            border=ft.Border.all(2, ft.Colors.TRANSPARENT),
            tooltip=_name,
            on_click=lambda e, i=_i: _on_thumb(i))
        thumb_checks.append(_check)
        thumb_cells.append((_cell, _img, _badge))
        thumb_wraps.append(ft.GestureDetector(
            _cell, on_secondary_tap_up=lambda e, i=_i: _check_range(i)))
    filmstrip = ft.Row(thumb_wraps,
                       scroll=ft.ScrollMode.AUTO, spacing=CONSTANTS.SPACE_SM,
                       height=_FILMSTRIP_H)

    def _check_range(i):
        """Clic droit (comme Hub) : coche toute la série depuis la
        dernière photo cliquée ou cochée."""
        a = state.get("anchor", state["index"])
        for j in range(min(a, i), max(a, i) + 1):
            thumb_checks[j].value = True
            state["checked"].add(file_names[j])
        state["anchor"] = i
        apply_sel_btn.disabled = False
        page.update()

    def _on_thumb(i):
        state["anchor"] = i
        if state.get("tab") in ("ia", "redresser", "recadrage"):
            _stage_ia()
            # Onglets IA/Redresser : la miniature y charge la photo,
            # l'aperçu des réglages sera rechargé au retour.
            _leave_photo()
            state["index"] = i
            _refresh_filmstrip()
            if state["tab"] == "redresser":
                _show_redresser(i)
            elif state["tab"] == "recadrage":
                _show_crop(i)
            elif ia_page.show_file:
                ia_page.show_file(file_names[i])
        else:
            load_representative(i)

    def _refresh_filmstrip():
        for i, (cell, _im, badge) in enumerate(thumb_cells):
            cell.border = ft.Border.all(
                2, BLUE if i == state["index"] else ft.Colors.TRANSPARENT)
            badge.visible = _is_edited(file_names[i])
        filmstrip.update()
        if not state.get("batch"):
            batch_button.content = _batch_label()
            batch_button.update()

    def _load_thumbs():
        for (cell, img_ctrl, _b), name in zip(thumb_cells, file_names):
            try:
                with Image.open(folder_path / name) as im:
                    im.draft("RGB", (200, 200))
                    im = ImageOps.exif_transpose(im).convert("RGB")
                    im.thumbnail((200, 200))
                    buf = io.BytesIO()
                    im.save(buf, format="JPEG", quality=80)
            except Exception:
                continue
            img_ctrl.src = buf.getvalue()

            async def _show(c=img_ctrl):
                c.update()
            page.run_task(_show)


    def _show_original(show):
        def handler(e):
            original_display.visible = show
            compare_icon.color = BLUE if show else WHITE
            original_display.update()
            compare_icon.update()
        return handler

    compare_icon = ft.Icon(ft.Icons.COMPARE, color=WHITE,
                           size=CONSTANTS.ICON_SM)
    # Sur l'aperçu, en bas à gauche : même place que dans l'onglet IA
    # (retour user).
    compare_btn = ft.GestureDetector(
        content=ft.Container(
            compare_icon, padding=CONSTANTS.SPACE_SM, border_radius=8,
            bgcolor=ft.Colors.with_opacity(0.6, DARK),
            tooltip="Avant / Après"),
        mouse_cursor=ft.MouseCursor.CLICK,
        on_tap_down=_show_original(True), on_tap_up=_show_original(False),
        on_tap_cancel=_show_original(False),
        left=CONSTANTS.SPACE_SM, bottom=CONSTANTS.SPACE_SM)
    preview_container.content.controls.insert(1, compare_btn)
    # Infos de la photo à côté d'Avant / Après (retour user : la
    # résolution n'était visible que dans l'onglet IA).
    photo_info = ft.Container(
        ft.Text("", size=CONSTANTS.TEXT_SM, color=WHITE),
        padding=ft.Padding.symmetric(horizontal=CONSTANTS.SPACE_SM,
                                     vertical=6),
        border_radius=8, bgcolor=ft.Colors.with_opacity(0.6, DARK),
        left=CONSTANTS.SPACE_SM + 44, bottom=CONSTANTS.SPACE_SM,
        visible=False)
    preview_container.content.controls.insert(2, photo_info)

    apply_sel_btn = ft.TextButton(
        "Appliquer à la sélection", icon=ft.Icons.CHECKLIST,
        disabled=True, on_click=_apply_to_checked)
    apply_all_btn = ft.TextButton(
        "Appliquer à toutes", icon=ft.Icons.DONE_ALL,
        on_click=_apply_to_all)

    bottom_bar = ft.Row([
        apply_sel_btn,
        apply_all_btn,
        ft.Container(expand=True),
        counter_text,
    ], height=_BAR_H, spacing=CONSTANTS.SPACE_XS,
       vertical_alignment=ft.CrossAxisAlignment.CENTER)

    preview_column = ft.Column(
        [preview_container, filmstrip, bottom_bar],
        spacing=CONSTANTS.SPACE_SM, expand=True)

    # ── Saisie précise d'une valeur de curseur (retour user : taper un
    # chiffre plutôt que tâtonner à la souris/au doigt) — un seul dialogue
    # partagé par tous les sliders plutôt qu'un pavé par ligne (30+
    # curseurs). Réutilise le pavé numérique tactile de ui_helpers (même
    # composant que Recadrage manuel.pyw).
    _value_dialog_apply = {"fn": None, "refocus_field": None}
    # Fermer le dialogue redonne le focus au TextField qui l'a ouvert (ex.
    # champs Grain/Bloom) — son on_focus se redéclenche alors aussitôt et
    # rouvre le pavé, qui semble ne jamais se fermer (retour user). On
    # ignore ce premier refocus "fantôme" juste après validation.
    _suppress_field_focus = {"id": None}

    def _apply_value_dialog(e=None):
        try:
            v = float((value_field.value or "").replace(",", "."))
        except ValueError:
            return
        value_dialog.open = False
        page.update()
        fn = _value_dialog_apply["fn"]
        refocus_field = _value_dialog_apply["refocus_field"]
        if refocus_field is not None:
            _suppress_field_focus["id"] = id(refocus_field)
        if fn is not None:
            fn(v)

    value_field = ft.TextField(
        value="0", autofocus=True, text_align=ft.TextAlign.CENTER,
        bgcolor=DARK, color=WHITE, width=140,
        border=CONSTANTS.input_border(GREY),
        keyboard_type=ft.KeyboardType.NUMBER,
        on_submit=_apply_value_dialog)
    value_keypad = ui_helpers.numeric_keypad(
        page, value_field,
        {"dark": DARK, "red": RED, "grey": GREY, "green": GREEN,
         "white": WHITE},
        on_confirm=_apply_value_dialog, allow_decimal=True)
    value_dialog = ft.AlertDialog(
        title=ft.Text("Valeur", size=CONSTANTS.TEXT_SM, color=WHITE),
        content=ft.Column([value_field, value_keypad], tight=True,
                          spacing=CONSTANTS.SPACE_SM,
                          horizontal_alignment=ft.CrossAxisAlignment.CENTER))
    page.overlay.append(value_dialog)

    def _open_value_dialog(current, on_apply, refocus_field=None):
        # Entiers affichés sans décimale (sliders) ; certains champs
        # Grain (ratios, tailles) sont de vrais flottants — pas de
        # round() qui tronquerait leur valeur à l'ouverture.
        value_field.value = (str(int(current)) if float(current).is_integer()
                             else str(current))
        _value_dialog_apply["fn"] = on_apply
        _value_dialog_apply["refocus_field"] = refocus_field
        value_dialog.open = True
        page.update()

    # ── Panneaux repliables (un seul ouvert à la fois) ─────────────────
    sections = {}
    _dct_to_section = {}

    def _apply_section_visual(name, is_open):
        """État visuel d'une section : chevron (▸/▾, seulement lié à
        l'ouverture) et couleur de l'en-tête — teinte de section
        seulement quand elle est activée (interrupteur), jamais sur
        simple valeur modifiée avec le switch éteint (retour user :
        plus clair visuellement de ne suivre que l'activation). Un seul
        point de vérité, appelé au toggle, à l'activation du switch et à
        chaque changement de curseur/champ."""
        sec = sections[name]
        col = sec["color"]
        sec["body"].visible = is_open
        sec["chevron"].icon = (ft.Icons.EXPAND_MORE if is_open
                               else ft.Icons.CHEVRON_RIGHT)
        highlight = sec["switch"].value
        accent = col if highlight else LIGHT_GREY
        sec["chevron"].color = accent
        sec["head_icon"].color = accent
        sec["title"].color = accent
        sec["header"].bgcolor = (ft.Colors.with_opacity(0.15, col)
                                 if highlight else GREY)

    def _refresh_header(name):
        """Recalcule l'en-tête d'une section après qu'un de ses curseurs
        a changé d'état (modifié / au défaut) — utilisé par _slider_row,
        indépendamment de l'ouverture/fermeture (_toggle_section)."""
        sec = sections.get(name)
        if sec is None:
            return
        _apply_section_visual(name, sec["body"].visible)
        sec["header"].update()

    def _maybe_activate_section(dct):
        """Active automatiquement l'interrupteur d'une section dès qu'une
        de ses valeurs (curseur ou champ) s'écarte de son défaut (retour
        user : sinon le réglage ne se voit pas tant qu'on ne pense pas à
        cocher l'interrupteur à part)."""
        names = [n for n, sec in sections.items() if sec["param"] is dct]
        for name in names or [_dct_to_section.get(id(dct))]:
            section = sections.get(name)
            if section is not None and not section["switch"].value:
                dct["enabled"] = True
                section["switch"].value = True
                section["switch"].update()
                _refresh_header(name)

    def _toggle_section(name):
        def handler(e):
            opening = not sections[name]["body"].visible
            for other_name in sections:
                _apply_section_visual(
                    other_name, other_name == name and opening)
            page.update()
        return handler

    def _recolor_sliders(control, color):
        """Curseurs à la couleur de leur section une fois modifiés (blanc
        au repos partout — retour user). Parcours récursif : _slider_row
        imbrique le Slider dans Column > Row > GestureDetector, et les
        sections Grain/Copyright n'en ont aucun."""
        child = getattr(control, "content", None)
        if child is not None:
            _recolor_sliders(child, color)
        for sub in getattr(control, "controls", None) or []:
            _recolor_sliders(sub, color)
        setter = getattr(control, "set_accent", None)
        if callable(setter):
            setter(color)

    def _make_section(name, color, icon, param, body_controls):
        # Sert à retrouver le switch d'une section depuis son dict de
        # paramètres (id() : `param` est parfois un sous-dict de "grain",
        # que _section_name ne sait pas retrouver dans state["params"]).
        _dct_to_section[id(param)] = name
        # Zébrage : une ligne sur deux sur fond GREY (une nuance plus
        # sombre que le fond BG du corps) — juste des rails de lecture
        # pour suivre un curseur des yeux jusqu'à sa valeur (retour user).
        striped = []
        for i, ctrl in enumerate(body_controls):
            _recolor_sliders(ctrl, color)
            striped.append(ft.Container(
                content=ctrl,
                border_radius=4,
                padding=ft.Padding(CONSTANTS.SPACE_SM, CONSTANTS.SPACE_XS,
                                   CONSTANTS.SPACE_SM, CONSTANTS.SPACE_XS)))

        switch = ft.Switch(value=param["enabled"], active_color=color)

        def _on_switch(e):
            param["enabled"] = switch.value
            # Lumière et Couleur partagent le même dict de paramètres :
            # leurs interrupteurs restent synchronisés.
            for other, sec in sections.items():
                if sec["param"] is param:
                    sec["switch"].value = switch.value
                    sec["switch"].update()
                    _refresh_header(other)
            live_preview_tick()
        switch.on_change = _on_switch
        reset_registry["switches"].append((switch, param))

        chevron = ft.Icon(ft.Icons.CHEVRON_RIGHT, color=LIGHT_GREY,
                          size=CONSTANTS.ICON_SM)
        head_icon = ft.Icon(icon, color=LIGHT_GREY, size=CONSTANTS.ICON_SM)
        title = ft.Text(name, color=LIGHT_GREY, weight=ft.FontWeight.W_600,
                        size=CONSTANTS.TEXT_SM)

        header = ft.Container(
            content=ft.Row([
                ft.Container(
                    content=ft.Row([chevron, head_icon, title],
                                   spacing=CONSTANTS.SPACE_SM),
                    on_click=_toggle_section(name), expand=True,
                    padding=ft.Padding(CONSTANTS.SPACE_XS, CONSTANTS.SPACE_SM,
                                      CONSTANTS.SPACE_XS, CONSTANTS.SPACE_SM),
                ),
                switch,
            ], alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
            bgcolor=GREY, border_radius=6,
            padding=ft.Padding(CONSTANTS.SPACE_SM, 0, CONSTANTS.SPACE_SM, 0),
        )
        body = ft.Container(
            content=ft.Column(striped, spacing=CONSTANTS.SPACE_XS),
            visible=False,
            padding=ft.Padding(CONSTANTS.SPACE_LG, CONSTANTS.SPACE_MD,
                              CONSTANTS.SPACE_LG, CONSTANTS.SPACE_MD),
            bgcolor=BG, border_radius=6)
        sections[name] = {"body": body, "switch": switch, "color": color,
                          "param": param,
                          "chevron": chevron, "head_icon": head_icon,
                          "title": title, "header": header}
        # Filet d'accent vertical (couleur de section) le long de
        # l'en-tête ET du corps : repère de famille en scannant le
        # panneau (retour user).
        return ft.Container(
            content=ft.Column([header, body], spacing=CONSTANTS.SPACE_XS),
            border=ft.Border(left=ft.BorderSide(3, color)),
            padding=ft.Padding(CONSTANTS.SPACE_SM, 0, 0, 0))

    def _section_name(dct):
        """Nom de la section (« couleur », « virage »...) portant `dct`
        dans state["params"] — sert à retrouver où ranger une exception
        photo par photo dans state["overrides"], qui a la même forme."""
        for name_, val in state["params"].items():
            if val is dct:
                return name_
        return None

    def _effective_value(dct, key, default):
        # state["params"] contient déjà les réglages de la photo affichée.
        return default

    TRACK = ft.Colors.with_opacity(0.22, WHITE)

    def _slider_row(label, dct, key, minv, maxv, *,
                    gradient=None, step=1, reset=None):
        """Slider cranté par pas entiers par défaut (un pas = une unité
        affichée) plutôt que des valeurs flottantes continues (retour
        user) — `step` pour un pas plus fin (flottants).
        Double-clic/double-tap : revient à 0 (ou au minimum si 0 est hors
        plage, ex. rayons de netteté qui commencent à 1). Auto-enregistré
        dans `reset_registry` pour le bouton Réinitialiser. Pas de
        boutons ↺/−/+ à côté du curseur (retour user : inutiles, le
        double-tap suffit et ils alourdissaient chaque ligne).

        `column.data` porte une fonction de rafraîchissement : elle relit
        la valeur effective de la photo affichée et remet curseur,
        libellé et icône ↺ d'accord — sans rien écrire (une navigation ne
        doit pas créer d'exception). Utilisée par Réinitialiser, Charger
        des réglages, les préréglages de virage et la navigation photo,
        qui écrivent dans les paramètres sans passer par l'UI.
        """
        value = dct[key]
        decimals = max(0, -Decimal(str(step)).as_tuple().exponent)

        def _snap(v):
            return round(round(v / step) * step, decimals)

        def _fmt(v):
            return f"{v:.{decimals}f}"
        reset_value = max(0, minv) if reset is None else reset
        # Libellé à gauche (tronqué si trop long), valeur à droite sur la
        # MÊME ligne (retour user : une ligne dédiée à "Label : valeur"
        # gâchait de la hauteur sur 10 curseurs). La valeur passe en blanc
        # dès qu'elle s'écarte du défaut — repère de "ce que j'ai touché"
        # en balayant la colonne.
        label_text = ft.Text(label, size=CONSTANTS.TEXT_SM,
                             color=LIGHT_GREY,
                             expand=True, max_lines=1,
                             overflow=ft.TextOverflow.ELLIPSIS,
                             tooltip=label)
        # Valeur affichée : blanche au repos, dans la couleur de la
        # section (renseignée par _recolor_sliders) et en gras dès
        # qu'elle bouge — repère fort de « ce que j'ai touché », propre à
        # chaque section (retour user).
        accent = {"c": WHITE}
        is_default = _snap(value) == reset_value
        value_text = ft.Text(_fmt(_snap(value)), size=CONSTANTS.TEXT_SM,
                             weight=ft.FontWeight.W_500,
                             color=(WHITE if is_default else accent["c"]))

        def _display(snapped):
            value_text.value = _fmt(snapped)
            active = snapped != reset_value
            value_text.color = accent["c"] if active else WHITE
            if not gradient:
                slider.active_color = accent["c"] if active else TRACK
            value_text.update()
            slider.update()

        def _write(new_value, *, move_slider=True):
            """Point de passage unique : curseur, − / +, ↺ et chargement de
            réglages écrivent tous ici. En mode revue photo par photo,
            écrit une exception pour la photo affichée plutôt que le
            réglage du lot."""
            snapped = _snap(max(minv, min(maxv, new_value)))
            if snapped != reset_value:
                _maybe_activate_section(dct)
            dct[key] = snapped
            _display(snapped)
            if move_slider:
                slider.value = snapped
                slider.update()

        def _handle(e):
            # Le curseur est déjà à la bonne position : le repousser
            # pendant le glissement le ferait sauter sous le doigt.
            _write(e.control.value, move_slider=False)
            live_preview_tick()
            # Fin de glisser parfois non signalée (Windows) : 0,5 s sans
            # mouvement vaut un relâché, le voile peut alors s'afficher.
            stamp = state["slide_stamp"] = time.monotonic()

            def _idle():
                if state.get("slide_stamp") == stamp:
                    state["dragging"] = False
                    _veil_if_slow(state["live_req"])
            threading.Timer(0.5, _idle).start()

        def _drag_start(e):
            state["dragging"] = True

        def _drag_end(e):
            # Relâché : dernier rendu, voilé s'il tarde.
            state["dragging"] = False
            live_preview_tick()
            threading.Timer(0.3, _veil_if_slow,
                            (state["live_req"],)).start()

        def _open_editor(e):
            def _apply(v):
                _write(v)
                live_preview_tick()
            _open_value_dialog(float(value_text.value), _apply)

        # ponytail: pas de `divisions` — Flutter dessine alors des
        # graduations que le thème ne masque pas ; _write arrondit déjà.
        # Valeur hors plage (ancien préréglage) : rendue telle quelle,
        # curseur posé en butée.
        slider = ft.Slider(min=minv, max=maxv,
                           value=min(maxv, max(minv, value)), expand=True,
                          on_change=_handle,
                          on_change_start=_drag_start,
                          on_change_end=_drag_end,
                          active_color=(TRACK if is_default else accent["c"]),
                          inactive_color=TRACK,
                          padding=ft.Padding.symmetric(horizontal=8))

        def _reset(e):
            _write(reset_value)
            live_preview_tick()

        track = slider
        if gradient:
            # Rail en dégradé façon LightCraft : bande peinte sous un
            # curseur aux pistes transparentes, mêmes marges latérales.
            slider.active_color = ft.Colors.TRANSPARENT
            slider.inactive_color = ft.Colors.TRANSPARENT
            slider.thumb_color = WHITE

            track = ft.Stack([
                ft.Container(
                    height=4, border_radius=2,
                    margin=ft.Margin.symmetric(horizontal=8),
                    gradient=ft.LinearGradient(colors=gradient)),
                slider,
            ], alignment=ft.Alignment.CENTER, expand=True)
        slider_area = ft.GestureDetector(content=track,
                                        on_double_tap=_reset, expand=True)

        def _refresh():
            """Resynchronise depuis la valeur effective de la photo
            affichée, sans rien écrire ni relancer l'aperçu : l'appelant
            groupe ses modifications puis déclenche un seul
            live_preview_tick()."""
            value = _effective_value(dct, key, dct[key])
            _display(value)
            slider.value = min(maxv, max(minv, value))
            slider.update()

        column = ft.Column([
            ft.Row([label_text,
                   ft.GestureDetector(content=value_text,
                                      on_tap=_open_editor)],
                  spacing=CONSTANTS.SPACE_SM),
            slider_area,
        ], spacing=0)
        column.data = _refresh

        def _set_accent(c):
            accent["c"] = c
            if _snap(slider.value) != reset_value:
                value_text.color = c
                if not gradient:
                    slider.active_color = c
        column.set_accent = _set_accent
        reset_registry["sliders"].append((column, label, dct, key))
        return column

    # Couleurs de section en rotation arc-en-ciel du haut vers le bas
    # (retour user) : RED, ORANGE, YELLOW, YELLOW_GREEN, GREEN, MINT,
    # BLUE_LIGHT, BLUE, BLUE_DARK, VIOLET, PINK, puis WHITE (Copyright,
    # hors spectre — pas un réglage d'image).
    # ── Débruiter ───────────────────────────────────────────────────
    dn = state["params"]["denoise"]
    section_denoise = _make_section(
        "Débruiter", RED, ft.Icons.BLUR_ON, dn, [
        _slider_row("Force luminance", dn, "h", 0, 25),
        _slider_row("Force couleur", dn, "h_color", 0, 25),
    ])

    # ── Réglages couleur ────────────────────────────────────────────
    co = state["params"]["couleur"]
    def _subtitle(text):
        # Sous-titre discret dans une section (Lumière / Couleur, à la
        # LightCraft) plutôt qu'une section de plus.
        return ft.Text(text.upper(), size=CONSTANTS.TEXT_SM - 2,
                       color=LIGHT_GREY, weight=ft.FontWeight.W_600)

    # ── Mélangeur de couleurs : pastilles + 3 curseurs de la bande
    # choisie (vue sur co["hsl"][bande]).
    mix = {"band": "orange"}
    MIX_COLORS = {"rouge": "#E0453A", "orange": "#F08A24",
                  "jaune": "#F2D22E", "vert": "#3AC06A",
                  "cyan": "#2EC8D8", "bleu": "#3A6CE0",
                  "violet": "#8A4FE0", "magenta": "#D83AB0",
                  "autres": "#9A9A9A", "plage": "#FFFFFF"}

    class _BandView(dict):
        def __getitem__(self, k):
            if k == "enabled":
                return co["enabled"]
            if k in ("from", "to"):
                return _band("plage")[k]
            return _band(mix["band"])[k]

        def __setitem__(self, k, v):
            if k == "enabled":
                co["enabled"] = v
                return
            _band("plage" if k in ("from", "to") else mix["band"])[k] = v
            _paint_chips()
            if k in ("from", "to"):
                _paint_rails()

    def _band(b):
        # Anciens réglages sans « plage » : ajoutée à la volée.
        return co["hsl"].setdefault(b, {"h": 0, "s": 0, "l": 0, "from": 0,
                                        "to": 120} if b == "plage"
                                    else {"h": 0, "s": 0, "l": 0})

    band_view = _BandView()
    _dct_to_section[id(band_view)] = "Lumière et couleur"
    chips = {}

    def _paint_chips():
        for b, chip in chips.items():
            touched = any(_band(b).get(c) for c in "hsl")
            chip.border = ft.Border.all(
                3 if b == mix["band"] else 1,
                WHITE if b == mix["band"] else GREY)
            chip.content.visible = touched
            try:
                chip.update()
            except Exception:
                pass  # pas encore affichée

    def _hex_hsv(h, sat=0.85, val=0.9):
        r, g, b_ = colorsys.hsv_to_rgb((h % 360) / 360, sat, val)
        return "#%02X%02X%02X" % (int(r * 255), int(g * 255), int(b_ * 255))

    def _band_gradients(b):
        """Rails des 3 curseurs à la couleur de la bande : teinte de
        −30° à +30° autour d'elle, saturation gris → couleur,
        luminosité sombre → claire."""
        if b == "plage":
            a, z = _band(b)["from"], _band(b)["to"]
            span = (z - a) % 360 or 360
            hues = [_hex_hsv(a + span * i / 4) for i in range(5)]
            return [CONSTANTS.RETOUCHE_LOT_GRADIENT_HUE,
                    ["#808080"] + hues, ["#202020", "#F0F0F0"]]
        if b == "autres":
            return [CONSTANTS.RETOUCHE_LOT_GRADIENT_HUE,
                    CONSTANTS.RETOUCHE_LOT_GRADIENT_SAT,
                    ["#202020", "#F0F0F0"]]
        c = image_ops.HSL_BANDS[b]
        return [[_hex_hsv(c - 30), _hex_hsv(c), _hex_hsv(c + 30)],
                ["#808080", _hex_hsv(c)],
                [_hex_hsv(c, 0.9, 0.25), _hex_hsv(c, 0.35, 1.0)]]

    def _paint_rails():
        for row, grad in zip(band_rows, _band_gradients(mix["band"])):
            rail = row.controls[1].content.controls[0]
            rail.gradient = ft.LinearGradient(colors=grad)
            try:
                rail.update()
            except Exception:
                pass  # pas encore affichée

    def _select_band(b):
        mix["band"] = b
        for row in range_rows:
            row.visible = b == "plage"
        _paint_chips()
        _paint_rails()
        for row in band_rows + range_rows:
            row.data()
        try:
            mixer_col.update()
        except Exception:
            pass  # pas encore affichée

    def _chip(b):
        dot = ft.Container(width=8, height=8, border_radius=4,
                           bgcolor="#10141A", visible=False)
        rainbow = ft.SweepGradient(colors=[_hex_hsv(h) for h in
                                           range(0, 361, 60)])
        chips[b] = ft.Container(
            content=dot, width=28, height=28, border_radius=14,
            bgcolor=None if b == "plage" else MIX_COLORS[b],
            gradient=rainbow if b == "plage" else None,
            alignment=ft.Alignment.CENTER,
            tooltip=b.capitalize(), on_click=lambda e: _select_band(b))
        return chips[b]

    def _on_mix_pick(e):
        if state["proxy"] is None:
            return
        pick["mode"] = None if pick["mode"] == "hsl" else "hsl"
        pipette_btn.icon_color = BLUE if pick["mode"] == "hsl" else WHITE
        preview_tap.mouse_cursor = (ft.MouseCursor.PRECISE
                                    if pick["mode"] else None)
        preview_viewer.pan_enabled = pick["mode"] is None
        pipette_btn.update()
        preview_tap.update()
        preview_viewer.update()

    pipette_btn = ft.IconButton(ft.Icons.COLORIZE, icon_color=WHITE,
                                tooltip="Pipette", on_click=_on_mix_pick)
    band_rows = [
        _slider_row("Teinte", band_view, "h", -100, 100,
                   gradient=CONSTANTS.RETOUCHE_LOT_GRADIENT_HUE),
        _slider_row("Saturation", band_view, "s", -100, 100,
                   gradient=CONSTANTS.RETOUCHE_LOT_GRADIENT_SAT),
        _slider_row("Luminosité", band_view, "l", -100, 100,
                   gradient=["#202020", "#F0F0F0"]),
    ]
    range_rows = [
        _slider_row("De", band_view, "from", 0, 360,
                    gradient=[_hex_hsv(h) for h in range(0, 361, 60)]),
        _slider_row("À", band_view, "to", 0, 360,
                    gradient=[_hex_hsv(h) for h in range(0, 361, 60)])]
    for row in range_rows:
        row.visible = False
    mixer_col = ft.Column([
        ft.Row([_chip(b) for b in MIX_COLORS] + [pipette_btn],
               spacing=6, wrap=True),
    ] + range_rows + band_rows, spacing=CONSTANTS.SPACE_XS)
    mixer_col.data = _paint_chips
    _paint_rails()
    reset_registry["sliders"].append((mixer_col, "mix", co, "hsl"))
    _paint_chips()

    # Un seul tiroir (retour user : réglages liés, ouverts ensemble).
    section_couleur = _make_section(
        "Lumière et couleur", ORANGE, ft.Icons.TUNE, co, [
        _subtitle("Lumière"),
        _slider_row("Exposition", co, "exposure", -100, 100),
        _slider_row("Contraste", co, "contrast", -100, 100),
        _slider_row("Hautes lumières", co, "highlights", -100, 100),
        _slider_row("Ombres", co, "shadows", -100, 100),
        _slider_row("Blancs", co, "whites", -100, 100),
        _slider_row("Noirs", co, "blacks", -100, 100),
        _subtitle("Couleur"),
        _slider_row("Corriger la dominante (photos anciennes)",
                   co, "auto_cast", 0, 125),
        _slider_row("Saturation", co, "saturation", -100, 100,
                   gradient=CONSTANTS.RETOUCHE_LOT_GRADIENT_SAT),
        _slider_row("Vibrance", co, "vibrance", -100, 100,
                   gradient=CONSTANTS.RETOUCHE_LOT_GRADIENT_VIB),
        _slider_row("Balance des blancs", co, "white_balance", -100, 100,
                   gradient=CONSTANTS.RETOUCHE_LOT_GRADIENT_WB),
        _slider_row("Teinte", co, "hue", -100, 100,
                   gradient=CONSTANTS.RETOUCHE_LOT_GRADIENT_HUE),
        _subtitle("Mélangeur"),
        mixer_col,
    ])

    # ── Virage ──────────────────────────────────────────────────────
    vi = state["params"]["virage"]
    virage_hue_row = _slider_row("Teinte", vi, "hue", 0, 360)
    virage_sat_row = _slider_row("Saturation", vi, "sat", 0, 100)
    virage_light_row = _slider_row("Luminosité", vi, "light", 0, 100)

    def _reseed_virage_controls():
        """Le préréglage a écrit dans `vi` : chaque ligne se resynchronise
        elle-même (curseur, libellé, état du ↺)."""
        virage_hue_row.data()
        virage_sat_row.data()
        virage_light_row.data()

    def _on_virage_preset(e):
        preset_name = virage_preset_dd.value
        preset = CONSTANTS.VIRAGE_PRESETS[preset_name]
        vi["preset"] = preset_name
        vi["mode"] = preset["mode"]
        vi["hue"] = preset["hue"]
        vi["sat"] = preset["sat"]
        vi["light"] = preset.get("light", 50)
        virage_mode_dd.value = "Auto (préréglage)"
        _reseed_virage_controls()
        page.update()
        live_preview_tick()

    virage_preset_dd = ft.Dropdown(
        label="Préréglage", value=vi["preset"],
        options=[ft.dropdown.Option(name)
                for name in CONSTANTS.VIRAGE_PRESETS],
        bgcolor=DARK, border=CONSTANTS.input_border(GREY), color=WHITE,
        on_select=_on_virage_preset)

    _mode_labels = {"colorize": "Coloriser", "multiply": "Multiplier"}

    def _on_virage_mode(e):
        choice = virage_mode_dd.value
        if choice == "Auto (préréglage)":
            vi["mode"] = CONSTANTS.VIRAGE_PRESETS[vi["preset"]]["mode"]
        elif choice == "Coloriser":
            vi["mode"] = "colorize"
        else:
            vi["mode"] = "multiply"
        live_preview_tick()

    virage_mode_dd = ft.Dropdown(
        label="Mode", value="Auto (préréglage)",
        options=[ft.dropdown.Option("Auto (préréglage)"),
                ft.dropdown.Option("Coloriser"),
                ft.dropdown.Option("Multiplier")],
        bgcolor=DARK, border=CONSTANTS.input_border(GREY), color=WHITE,
        on_select=_on_virage_mode)

    section_virage = _make_section(
        "Virage", YELLOW, ft.Icons.COLORIZE, vi, [
            virage_preset_dd, virage_mode_dd, virage_hue_row,
            virage_sat_row, virage_light_row,
        ])

    # ── LUT (Data/LUTs/*.cube) ──────────────────────────────────────
    lu = state["params"]["lut"]
    _cube_luts = image_ops.list_cube_luts()  # scan à la volée à l'ouverture

    def _on_lut_select(e):
        lu["name"] = lut_dd.value or ""
        live_preview_tick()

    lut_dd = ft.Dropdown(
        label="Fichier LUT", value=lu["name"] or None,
        options=[ft.dropdown.Option(name) for name in _cube_luts],
        bgcolor=DARK, border=CONSTANTS.input_border(GREY), color=WHITE,
        hint_text=("Aucun .cube dans Data/LUTs" if not _cube_luts
                  else None),
        on_select=_on_lut_select)
    lut_intensity_row = _slider_row("Intensité", lu, "intensity", 0, 100)

    section_lut = _make_section("LUT", YELLOW_GREEN, ft.Icons.GRADIENT, lu, [
        lut_dd, lut_intensity_row,
    ])

    # ── Netteté ─────────────────────────────────────────────────────
    ne = state["params"]["nettete"]
    section_nettete = _make_section(
        "Netteté", GREEN, ft.Icons.DEBLUR, ne, [
        _slider_row("Rayon — passe 1", ne, "radius1", 1, 8),
        _slider_row("Intensité — passe 1 (%)", ne, "percent1", 0, 150),
        _slider_row("Rayon — passe 2", ne, "radius2", 1, 8),
        _slider_row("Intensité — passe 2 (%)", ne, "percent2", 0, 150),
    ])

    # ── Grain pellicule — remontées en sections de premier niveau (retour
    # user : à l'origine 6 apps séparées, un seul accordéon maître les
    # enterrait plutôt que de les rendre directement accessibles) ───────
    ga = state["params"]["grain"]

    # ── Sélecteur de profondeur (réutilisable) ──────────────────────
    def _depth_picker(dct, width=330, key=None, after=None):
        """Vignette de la carte de profondeur (proche clair, loin
        sombre) : toucher ou glisser choisit la distance. Sans `key` :
        la tranche `near`..`far` (0-100) se recentre sur le point touché
        en gardant sa largeur. Avec `key` : seuil 0-1 (la brume du fond
        commence à cette distance). La zone retenue est teintée."""
        blank = io.BytesIO()
        Image.new("RGB", (3, 2), (35, 35, 35)).save(blank, format="PNG")
        img = ft.Image(src="data:image/png;base64,"
                       + base64.b64encode(blank.getvalue()).decode(),
                       width=width,
                       height=width * 2 // 3, fit=ft.BoxFit.FILL,
                       gapless_playback=True, border_radius=6)
        pk = {"d": None, "busy": False}

        def _draw():
            d = pk["d"]
            h, w = d.shape
            if key == "zone" and not pk.get("skip"):
                # Brume : vraies volutes (patchs roses), calculées en
                # tâche de fond ; la zone seule en attendant.
                _cover()
            if key == "zone" and pk.get("cov") is not None \
                    and pk["cov"].shape == d.shape:
                a = pk["cov"][..., None]
            elif key in ("focus", "zone"):  # zone d'action
                wk = "dof" if key == "focus" else "zone_w"
                a = (np.abs(d - dct[key]) <= dct[wk] / 200 + 0.02
                     ).astype(np.float32)[..., None]
            elif key:
                a = np.clip(d / max(0.05, dct[key]), 0, 1)[..., None]
            else:
                a = image_ops.mask_array(
                    {"type": "depth", "near": dct.get("near", 0),
                     "far": dct.get("far", 40),
                     "feather": dct.get("feather", 50)},
                    w, h, d)[..., None]
            grey = ((1 - d) * 190 + 35)[..., None].repeat(3, 2)
            rgb = grey * (1 - 0.65 * a) + a * 0.65 * np.array(
                [190, 90, 255], np.float32)
            buf = io.BytesIO()
            Image.fromarray(rgb.astype(np.uint8)).save(buf, format="PNG")
            img.src = buf.getvalue()

            async def _show():
                try:
                    img.update()
                except Exception:
                    pass  # pas encore affichée
            page.run_task(_show)

        def _cover():
            pk["want"] = pk.get("want", 0) + 1
            if pk.get("cbusy"):
                return
            pk["cbusy"] = True

            def run():
                try:
                    while True:
                        want, dd = pk["want"], pk["d"]
                        # Estimation à mi-taille (≈ 4× plus rapide).
                        d = cv2.resize(dd, (dd.shape[1] // 2,
                                            dd.shape[0] // 2))
                        h, w = d.shape
                        th = state["proxy"].convert("RGB").resize((w, h))
                        sig = inspect.signature(
                            image_ops.add_haze).parameters
                        kw = {k: v for k, v in dct.items() if k in sig}
                        kw.update(depth=0.0, fond=1.0, visible=0.0,
                                  ground=0.0, far=d,
                                  amount=float(dct.get("amount", 0.4))
                                  * 0.4)
                        o = np.asarray(image_ops.add_haze(th, **kw),
                                       np.float32)
                        b = np.asarray(th, np.float32)
                        cov = np.abs(o - b).mean(axis=2) / 60
                        cov *= image_ops.brume_mask(
                            d, {**dct, "height": 100, "holes": 0, "sx": 0,
                                "sy": 0, "zone_soft": 20}, th)
                        pk["cov"] = cv2.resize(
                            np.clip(cov, 0, 1).astype(np.float32),
                            dd.shape[::-1])
                        if pk["want"] == want:
                            break
                    pk["cbusy"] = False
                    _draw_only()
                except Exception:
                    import traceback
                    traceback.print_exc()
                    pk["cbusy"] = False
            threading.Thread(target=run, daemon=True).start()

        def _draw_only():
            pk["skip"] = True
            try:
                _draw()
            finally:
                pk["skip"] = False

        def refresh():
            proxy = state["proxy"]
            if proxy is None or not box.visible:
                return
            fix = state["params"].get("depth_fix")
            if pk["d"] is not None and pk.get("src") == (
                    id(proxy), repr(fix)):
                _draw()
                return
            if pk["busy"]:
                return
            pk["busy"] = True

            def work():
                try:
                    _work()
                except Exception:
                    import traceback
                    traceback.print_exc()
                    pk["busy"] = False

            def _work():
                d = image_ops.source_depth(proxy, fix)
                h = max(1, round(width * d.shape[0] / d.shape[1]))
                pk["d"] = cv2.resize(d.astype(np.float32), (width, h),
                                     interpolation=cv2.INTER_AREA)
                pk["src"] = (id(proxy), repr(fix))
                img.height = h
                pk["busy"] = False
                _draw()
            threading.Thread(target=work, daemon=True).start()

        def _pick(e):
            d = pk["d"]
            if d is None:
                return
            h, w = d.shape
            x = int(np.clip(e.local_position.x, 0, w - 1))
            y = int(np.clip(e.local_position.y * h / (img.height or h),
                            0, h - 1))
            if key:
                dct[key] = round(float(np.clip(d[y, x], 0.05, 1)), 2)
                if key == "zone" and dct.get("zone_w", 100) >= 100:
                    dct["zone_w"] = 30  # 1er toucher : zone autour
            else:
                span = dct.get("far", 40) - dct.get("near", 0)
                c = float(d[y, x]) * 100
                near = int(np.clip(c - span / 2, 0, 100 - span))
                dct["near"], dct["far"] = near, near + span
            if after:
                after()
            _draw()
            live_preview_tick()

        box = ft.GestureDetector(
            content=img, on_tap_down=_pick, on_pan_start=_pick,
            on_pan_update=_pick, mouse_cursor=ft.MouseCursor.PRECISE)
        box.data = refresh
        state.setdefault("tick_hooks", []).append(
            lambda: box.visible and dct.get("enabled", True)
            and refresh())
        return box

    grain_rows = {}
    key_rows = {}    # section → {clé: ligne de curseur}
    mode_hooks = {}  # section → rappel au changement Écran/Volume

    def _brush_block(color):
        """Pinceau de profondeur sous « Voir la profondeur » : même état
        partagé par toutes les sections (brush)."""
        on_sw = ft.Switch(label="Corriger la profondeur",
                          active_color=color,
                          on_change=lambda e: _brush_set(e.control.value))
        tools = [ft.IconButton(ic, tooltip=tip, icon_size=CONSTANTS.ICON_SM,
                               on_click=lambda e, i=i: (
                                   brush.update(tool=i), _brush_sync()))
                 for i, (ic, tip) in enumerate((
                     (ft.Icons.BRUSH, "Pinceau"),
                     (ft.Icons.CLEANING_SERVICES, "Gomme"),
                     (ft.Icons.COLORIZE, "Pipette")))]
        undo = ft.IconButton(ft.Icons.UNDO, tooltip="Annuler le trait",
                             icon_color=WHITE, icon_size=CONSTANTS.ICON_SM,
                             on_click=_brush_undo)
        clear = ft.IconButton(ft.Icons.DELETE_SWEEP, tooltip="Tout effacer",
                              icon_color=RED, icon_size=CONSTANTS.ICON_SM,
                              on_click=_brush_clear)
        swatch = ft.Container(width=18, height=18, border_radius=9,
                              border=ft.Border.all(2, WHITE))

        def _size(e):
            brush["size"] = round(e.control.value, 1)
            _brush_draw()

        def _value(e):
            brush["value"] = round(e.control.value, 2)
            swatch.bgcolor = _brush_hex(brush["value"])
            swatch.update()

        size_sl = ft.Slider(min=0.2, max=8, value=brush["size"], expand=True,
                            active_color=color, inactive_color=TRACK,
                            on_change=_size)
        value_sl = ft.Slider(min=0, max=1, value=brush["value"], expand=True,
                             active_color=color, inactive_color=TRACK,
                             on_change=_value)
        edge_sw = ft.Switch(label="Suivre les contours", value=brush["edge"],
                            active_color=color,
                            on_change=lambda e: brush.update(
                                edge=e.control.value))

        def _lbl(t):
            return ft.Text(t, size=CONSTANTS.TEXT_SM, color=LIGHT_GREY,
                           width=64)
        body = ft.Column([
            ft.Row([*tools, ft.Container(expand=True), undo, clear],
                   spacing=0),
            ft.Row([_lbl("Taille"), size_sl], spacing=0),
            ft.Row([_lbl("Distance"), swatch, value_sl], spacing=4),
            edge_sw], spacing=2, visible=False)

        def refresh():
            src_seg.selected_index = int(bool(
                state["params"].get("depth_nb3")))
            on_sw.value = brush["on"]
            body.visible = brush["on"]
            for i, b in enumerate(tools):
                sel = i == brush["tool"]
                b.icon_color = DARK if sel else WHITE
                b.bgcolor = color if sel else None
            size_sl.value, value_sl.value = brush["size"], brush["value"]
            swatch.bgcolor = _brush_hex(brush["value"])
            edge_sw.value = brush["edge"]
            n = len(state["params"].get("depth_fix") or [])
            undo.disabled = clear.disabled = not n
            with contextlib.suppress(RuntimeError, AssertionError):
                col.update()
        src_seg = ft.CupertinoSlidingSegmentedButton(
            selected_index=int(bool(state["params"].get("depth_nb3"))),
            thumb_color=color, expand=True,
            controls=[ft.Text(t, size=12, color=WHITE)
                      for t in ("Carte locale", "Nano Banana 3")])

        def _src_change(e):
            nb3 = e.control.selected_index == 1
            state["params"]["depth_nb3"] = nb3
            image_ops.depth_nb3 = nb3
            _seg_ink(e.control)
            e.control.update()
            if nb3:
                _nb3_run("depth", live_preview_tick)
            else:
                live_preview_tick()
        src_seg.on_change = _src_change
        _seg_ink(src_seg)
        col = ft.Column([ft.Row([src_seg]), on_sw, body], spacing=2)
        brush_ui.append(refresh)
        refresh()
        return col

    def _grain_section(label, color, icon, sub, field_specs, extra=(),
                       head=()):
        # Curseurs plutôt que champs texte (retour user) ; double-tap
        # ramène au défaut d'origine du paramètre.
        # Une chaîne dans field_specs = séparateur titré.
        rows = [ft.Text(f, size=12, weight=ft.FontWeight.BOLD,
                        color=color) if isinstance(f, str)
                else _slider_row(f[1], sub, f[0], f[2], f[3], step=f[4],
                                 reset=sub[f[0]])
                for f in field_specs]
        key_rows[label] = {f[0]: rw for f, rw in zip(field_specs, rows)
                           if not isinstance(f, str)}
        for key, slabel in (("parallel", "Parallèles"),
                            ("show_depth", "Voir la profondeur")):
            if key not in sub:
                continue
            if key == "show_depth":
                # La mini-carte de profondeur reste visible : plus de
                # bouton, seulement le pinceau.
                rows.append(_brush_block(color))
                continue
            sw = ft.Switch(label=slabel, value=sub[key],
                           active_color=color)

            def _flip(e, sub=sub, sw=sw, key=key):
                if key == "show_depth":
                    # Superposition, sans re-rendu (reste False dans
                    # les réglages).
                    _show_depth(sw.value)
                    return
                sub[key] = sw.value
                live_preview_tick()
            sw.on_change = _flip
            reset_registry.setdefault("toggles", []).append(
                (sw, sub, key))
            key_rows[label][key] = sw
            rows.append(sw)
        if "precise" in sub:
            # Qualité : réglages rapides en basse résolution, puis
            # passage en Qualité une fois le cadrage des nuages trouvé.
            lv = ft.CupertinoSlidingSegmentedButton(
                selected_index=min(1, int(sub["precise"])),
                thumb_color=color,
                controls=[ft.Text(t, size=12, color=WHITE)
                          for t in ("Rapide", "Qualité")])

            def _level(e, sub=sub):
                sub["precise"] = 2 * e.control.selected_index
                _seg_ink(e.control)
                e.control.update()
                live_preview_tick()
                threading.Timer(0.3, _veil_if_slow,
                                (state["live_req"],)).start()
            lv.on_change = _level
            _seg_ink(lv)
            reset_registry.setdefault("levels", []).append((lv, sub))
            rows.insert(0, ft.Row([lv], expand=True))
            lv.expand = True
        # Brume : Atmosphère seul (Volume retiré, retour user).
        if "volume" in sub and "zone" not in sub:
            vm = ft.CupertinoSlidingSegmentedButton(
                selected_index=max(0, int(sub["volume"]) - 1),
                thumb_color=color, expand=True,
                controls=[ft.Text(t, size=12, color=WHITE)
                          for t in ("Écran", "Volume")])

            def _mode(e, sub=sub):
                # e.data : index déjà à jour (selected_index peut
                # garder l'ancien choix pendant l'événement).
                try:
                    idx = int(e.data)
                except (TypeError, ValueError):
                    idx = e.control.selected_index
                e.control.selected_index = idx
                sub["volume"] = idx + 1
                mode_hooks.get(label, lambda: None)()
                _seg_ink(e.control)
                e.control.update()
                live_preview_tick()
                threading.Timer(0.3, _veil_if_slow,
                                (state["live_req"],)).start()
            vm.on_change = _mode
            _seg_ink(vm)
            reset_registry.setdefault("modes", []).append((vm, sub))
            rows.insert(1, ft.Row([vm], expand=True))
        grain_rows[label] = rows
        rows = [*head, *rows, *extra]
        return _make_section(label, color, icon, sub, rows)

    _grain_specs = [
        ("amount", "Intensité", 0, 0.1, 0.001),
        ("size", "Taille", 0, 0.5, 0.01),
        ("color_ratio", "Part couleur", 0, 1, 0.01),
        ("shadow_boost", "Concentration mi-tons", 0, 5, 0.1),
        ("chroma_shift", "Décalage inter-canal", 0, 1, 0.01)]
    section_ca = _grain_section(
        "Aberrations chromatiques", MINT, ft.Icons.BLUR_LINEAR, ga["ca"], [
            ("strength", "Intensité", 0, 0.2, 0.005),
            ("axial_ratio", "Ratio axial", 0, 1, 0.01)])
    section_desat = _grain_section(
        "Désaturation des extrêmes", BLUE_LIGHT, ft.Icons.CONTRAST,
        ga["desat"], [
            ("shadow_threshold", "Seuil ombres", 0, 1, 0.01),
            ("shadow_intensity", "Intensité ombres", 0, 1, 0.01),
            ("highlight_threshold", "Seuil HL", 0, 1, 0.01),
            ("highlight_intensity", "Intensité HL", 0, 1, 0.01),
            ("midtone_boost", "Boost mi-tons", 0, 0.5, 0.01)])
    section_halation = _grain_section(
        "Halation", BLUE, ft.Icons.FLARE, ga["halation"], [
            ("threshold", "Seuil", 0, 1, 0.01),
            ("radius", "Rayon", 0, 20, 0.5),
            ("intensity", "Intensité", 0, 1, 0.01),
            ("red_shift", "Décalage rouge", 0, 1, 0.01)])
    section_bloom = _grain_section(
        "Bloom (Soft Light)", BLUE_DARK, ft.Icons.WB_SUNNY, ga["bloom"], [
            ("radius", "Rayon", 0, 50, 1),
            ("intensity", "Intensité", 0, 1, 0.01)])
    section_structure = _grain_section(
        "Structure", MINT, ft.Icons.DETAILS, ga["structure"], [
            ("amount", "Intensité", -100, 100, 1),
            ("radius", "Rayon", 0.2, 5, 0.1)])
    section_mystique = _grain_section(
        "Mystique", VIOLET, ft.Icons.AUTO_AWESOME, ga["mystique"], [
            ("amount", "Intensité", 0, 1, 0.01),
            ("softness", "Douceur", 1, 30, 0.5),
            ("shadows", "Ombres", 0, 1, 0.01)])
    section_dramatic = _grain_section(
        "Dramatic", ORANGE, ft.Icons.THUNDERSTORM, ga["dramatic"], [
            ("amount", "Intensité", 0, 100, 1),
            ("contrast", "Contraste local", 0, 100, 1),
            ("brightness", "Luminosité", -100, 100, 1),
            ("saturation", "Saturation", -100, 100, 1)])

    def _brume_refresh():
        for r in grain_rows.get("Brume", []):
            if callable(getattr(r, "data", None)):
                r.data()
        live_preview_tick()

    # Préréglages à la Luminar : point de départ, curseurs ensuite.
    BRUME_LOOKS = {
        # Adaptés à Atmosphère : nappe basse, voile lointain, épais.
        "Au sol": dict(amount=0.32, height=10, zone_w=100, distort=0.5,
                       ramp=0.25),
        "Voile": dict(amount=0.32, height=70, zone_w=100, distort=0.8,
                      ramp=0.25),
        "Dense": dict(amount=0.8, height=60, zone_w=100, distort=0.9,
                      ramp=0.4),
    }

    def _brume_look(name):
        def handler(e):
            ga["brume"].update(BRUME_LOOKS[name], enabled=True)
            _brume_refresh()
        return handler

    brume_head = [
        ft.Row([ft.OutlinedButton(
            n, on_click=_brume_look(n), expand=True,
            style=ft.ButtonStyle(color=WHITE,
                                 side=ft.BorderSide(1, BLUE_LIGHT)))
            for n in BRUME_LOOKS]),
        _depth_picker(ga["brume"], key="zone", after=_brume_refresh)]
    hz_btn = ft.OutlinedButton(
        "Placer l'horizon", icon=ft.Icons.HORIZONTAL_RULE,
        on_click=lambda e: _toggle_hz(),
        style=ft.ButtonStyle(color=WHITE, side=ft.BorderSide(1, GREY)))
    state["hz_btn"] = hz_btn
    brume_head.append(ft.Row([hz_btn, ft.IconButton(
        ft.Icons.RESTART_ALT, icon_color=WHITE,
        on_click=lambda e: (state["params"]["grain"]["brume"].update(
            horizon=0, horizon_tilt=0), _place_hz(),
                            live_preview_tick()))]))
    section_brume = _grain_section(
        "Brume", BLUE_LIGHT, ft.Icons.FOGGY, ga["brume"], [
            ("amount", "Intensité", 0, 1, 0.01),
            ("height", "Hauteur", 0, 100, 1),
            ("zone_w", "Profondeur", 0, 100, 1),
            ("distort", "Densité", 0, 1.5, 0.01),
            ("ramp", "Progression", 0, 1, 0.01),
            ("warmth", "Chaleur", -1, 1, 0.01),
            ("grain", "Détail", 0, 1, 0.01),
            ("seed", "Variante", 0, 20, 1)], head=brume_head)
    sun_btn = ft.OutlinedButton(
        "Placer le soleil", icon=ft.Icons.WB_SUNNY_OUTLINED,
        on_click=lambda e: _toggle_sun(), expand=True,
        style=ft.ButtonStyle(color=WHITE, side=ft.BorderSide(1, GREY)))
    state["sun_btn"] = sun_btn
    def _sun_compass(dct, size=170):
        """Boussole vue du dessus : caméra au centre, regard vers le
        haut. Angle = Orientation, distance au centre = hauteur
        (bord = horizon, centre = zénith)."""
        R = size / 2
        dot = ft.Container(width=18, height=18, bgcolor=ORANGE,
                           border_radius=9)
        frame = ft.Container(width=size, height=size, content=dot)

        def _place():
            a = math.radians(dct.get("azimuth", 0))
            rr = 1 - dct.get("elevation", 20) / 90
            frame.alignment = ft.Alignment(
                math.sin(a) * rr * (R - 9) / R,
                -math.cos(a) * rr * (R - 9) / R)

        def _move(e):
            p = e.local_position
            dx, dy = p.x - R, p.y - R
            rr = min(1.0, math.hypot(dx, dy) / R)
            dct["azimuth"] = round(math.degrees(math.atan2(dx, -dy)))
            dct["elevation"] = int(np.clip(round(90 * (1 - rr)), 0, 89))
            _place()
            frame.update()
            live_preview_tick()

        def _start(e):
            state["dragging"] = True
            _move(e)

        def _end(e):
            state["dragging"] = False
            live_preview_tick()
        _place()
        dial = ft.Stack([
            ft.Container(width=size, height=size, border_radius=R,
                         bgcolor="#1c2230",
                         border=ft.Border.all(1, ORANGE)),
            ft.Container(width=size, height=size,
                         alignment=ft.Alignment(0, 0),
                         content=ft.Container(
                             width=R, height=R, border_radius=R / 2,
                             border=ft.Border.all(1, "#3a4458"))),
            ft.Container(width=size, height=size,
                         alignment=ft.Alignment(0, 0),
                         content=ft.Icon(ft.Icons.PHOTO_CAMERA,
                                         color=WHITE, size=20)),
            ft.Container(width=size, height=size,
                         alignment=ft.Alignment(0, -0.3),
                         content=ft.Icon(ft.Icons.ARROW_UPWARD,
                                         color="#8a94a8", size=16)),
            frame], width=size, height=size)
        return ft.Row([ft.GestureDetector(
            on_tap_down=_move, on_pan_start=_start, on_pan_update=_move,
            on_pan_end=_end, content=dial)],
            alignment=ft.MainAxisAlignment.CENTER, data=_place)

    sun_compass = _sun_compass(ga["rayons"])
    section_rayons = _grain_section(
        "Rayons de soleil", PINK, ft.Icons.WB_TWILIGHT, ga["rayons"], [
            ("intensity", "Intensité", 0, 1, 0.01),
            ("warmth", "Chaleur", 0, 1, 0.01),
            "Soleil",
            ("x", "Position X", -50, 150, 1),
            ("y", "Position Y", -50, 150, 1),
            ("sun_size", "Taille du soleil", 0, 20, 0.5),
            "Rayons",
            ("rays", "Faisceaux", 0, 1, 0.01),
            ("count", "Nombre de rayons", 3, 120, 1),
            ("ray_width", "Largeur des rayons", 0.2, 3, 0.05),
            ("length", "Longueur", 0, 100, 1),
            "Photo",
            ("influence", "Influence de la photo", 0, 1, 0.01),
            ("threshold", "Seuil", 0, 1, 0.01),
            ("depth", "Profondeur", 0, 3, 0.01),
            ("shadows", "Ombres projetées", 0, 1, 0.01)],
        head=[ft.Row([sun_btn]), sun_compass])

    def _rays_mode_vis():
        vol = int(ga["rayons"].get("volume", 1)) >= 2
        kr = key_rows.get("Rayons de soleil", {})
        for k in ("x", "y", "parallel"):
            if k in kr:
                kr[k].visible = not vol
        sun_compass.visible = vol
        sun_compass.data()  # preset / photo chargés : replacer le point
        sun_btn.visible = not vol
        with contextlib.suppress(Exception):
            sun_compass.page.update()
    mode_hooks["Rayons de soleil"] = _rays_mode_vis
    _rays_mode_vis()
    def _bokeh_refresh():
        for r in grain_rows.get("Flou de profondeur", []):
            if callable(getattr(r, "data", None)):
                r.data()
        live_preview_tick()

    ga["bokeh"].setdefault("soft", 40)  # anciens préréglages
    section_bokeh = _grain_section(
        "Flou de profondeur", BLUE, ft.Icons.CAMERA, ga["bokeh"], [
            ("amount", "Flou", 0, 100, 1),
            ("dof", "Taille de la zone", 0, 100, 1),
            ("soft", "Contour", 0, 100, 1),
            ("highlights", "Bokeh", 0, 100, 1)],
        head=[_depth_picker(ga["bokeh"], key="focus",
                            after=_bokeh_refresh), _brush_block(BLUE)])
    section_vignette = _grain_section(
        "Vignette", BLUE_DARK, ft.Icons.VIGNETTE, ga["vignette"], [
            ("amount", "Intensité", -100, 100, 1),
            ("size", "Taille", 0, 100, 1),
            ("feather", "Douceur", 0, 100, 1),
            ("roundness", "Rondeur", 0, 100, 1)])
    section_grain1 = _grain_section(
        "Grain — Couche 1", VIOLET, ft.Icons.GRAIN, ga["grain1"],
        _grain_specs)
    section_grain2 = _grain_section(
        "Grain — Couche 2", PINK, ft.Icons.GRAIN, ga["grain2"],
        _grain_specs)

    # ── Copyright ───────────────────────────────────────────────────
    cp = state["params"]["copyright"]
    copyright_custom_field = ft.TextField(
        label="Texte personnalisé", value=cp["custom_text"], expand=True,
        bgcolor=DARK, border=CONSTANTS.input_border(GREY), color=WHITE,
        visible=(cp["mode"] == "custom"))

    def _on_copyright_text(e):
        cp["custom_text"] = copyright_custom_field.value
        live_preview_tick()
    copyright_custom_field.on_blur = _on_copyright_text
    copyright_custom_field.on_submit = _on_copyright_text

    def _on_copyright_mode(e):
        mode_map = {"Date": "date", "Nom de fichier": "filename",
                   "Personnalisé": "custom"}
        cp["mode"] = mode_map[copyright_mode_dd.value]
        copyright_custom_field.visible = (cp["mode"] == "custom")
        page.update()
        live_preview_tick()

    copyright_mode_dd = ft.Dropdown(
        label="Mode", value="Date",
        options=[ft.dropdown.Option("Date"),
                ft.dropdown.Option("Nom de fichier"),
                ft.dropdown.Option("Personnalisé")],
        bgcolor=DARK, border=CONSTANTS.input_border(GREY), color=WHITE,
        on_select=_on_copyright_mode)

    section_copyright = _make_section(
        "Copyright", WHITE, ft.Icons.COPYRIGHT, cp, [
            copyright_mode_dd, copyright_custom_field,
        ])

    # ── Batch final ─────────────────────────────────────────────────
    progress_bar = ft.ProgressBar(width=300, visible=False, color=BLUE)
    progress_text = ft.Text("", size=CONSTANTS.TEXT_SM, color=WHITE)

    # Armé par _stop_batch, testé en tête de boucle par batch_worker : le
    # lot tourne sur un thread daemon et la seule sortie était jusqu'ici de
    # quitter l'application (retour user).
    # ponytail: granularité = une image ; l'arrêt prend effet après l'image
    # en cours (quelques secondes sur un gros fichier + débruitage). Pour un
    # arrêt immédiat il faudrait rendre run_pipeline interruptible étape par
    # étape — inutile tant que le temps par image reste raisonnable.
    batch_stop = threading.Event()

    def _veil_until_render():
        """Voile sur l'aperçu actuel jusqu'au prochain rendu (chargement
        d'un préréglage ou de réglages) ; _apply du rendu le retire."""
        veil_text.value = "Application des réglages…"
        ui_helpers.set_busy_veil(load_veil, True)
        load_veil.update()
        live_preview_tick()

    def _batch_label():
        n = sum(_is_edited(n) for n in file_names)
        return f"Valider {n} image{'s' if n > 1 else ''}"

    def _set_batch_running(running):
        """Le bouton du lot devient son propre bouton d'arrêt.

        Un seul contrôle, au même endroit, toujours à portée du pouce :
        rien de nouveau à chercher à l'écran une fois le lot lancé.
        """
        # Voile de chargement sur l'aperçu pendant tout le lot.
        state["batch"] = running
        veil_text.value = ("Traitement en cours…" if running
                           else "Application des réglages…")
        ui_helpers.set_busy_veil(load_veil, running)
        if running:
            batch_button.content = "Arrêter"
            batch_button.icon = ft.Icons.STOP
            batch_button.bgcolor = RED
            batch_button.on_click = _stop_batch
        else:
            batch_button.content = _batch_label()
            batch_button.icon = ft.Icons.PLAY_ARROW
            batch_button.bgcolor = GREEN
            batch_button.on_click = _open_batch_dialog
        batch_button.disabled = False

    def _stop_batch(e):
        """Demande l'arrêt ; le bouton se désactive le temps que l'image en
        cours se termine, puis batch_worker rend la main."""
        batch_stop.set()
        batch_button.disabled = True
        progress_text.value = "Arrêt en cours…"
        page.update()

    def _update_progress(done, total):
        progress_bar.value = done / total
        progress_text.value = f"{done} / {total}"
        veil_text.value = f"Traitement {done} / {total}…"

    def _process_one(name, out_dir):
        """Traite et enregistre une image ; lève en cas de problème."""
        # Hors du dossier source : rien n'y est touché, ni copié.
        away = out_dir != folder_path
        originaux_folder = folder_path / "ORIGINAUX"
        src_path = folder_path / name
        with Image.open(src_path) as raw:
            date_label = image_ops.get_date_taken(raw)
            src_dpi = raw.info.get("dpi")
            src_exif = raw.getexif()
        img = state["staged"].get(name) or image_ops.open_srgb(src_path)
        # Préfixes de recadrage retirés : une seule copie par original.
        stem = _FMT_PREFIX.sub("", Path(name).stem)
        if not away and not (originaux_folder.is_dir() and any(
                Path(f).stem == stem
                for f in os.listdir(originaux_folder))):
            originaux_folder.mkdir(exist_ok=True)
            shutil.copy2(src_path, originaux_folder / name)
        file_params = state["overrides"][name]
        result = run_pipeline(img, file_params,
                              date_label=date_label, filename_stem=stem)
        fmt = state.get("crop_fmt", {}).get(name)
        if fmt:
            stem = f"{fmt}_{stem}"
        elif stem != Path(name).stem:
            stem = Path(name).stem  # pas recadré : nom inchangé
        # Fond transparent (détourage) : le pipeline sort du RGB, on
        # remet l'alpha d'origine et on enregistre en PNG.
        alpha = img.mode == "RGBA" and result.size == img.size
        if alpha:
            result = result.convert("RGB")
            result.putalpha(img.getchannel("A"))
        ext = "png" if alpha else "jpg"
        out_path = out_dir / f"{stem}.{ext}"
        n = 2
        while away and out_path.exists():  # ne rien écraser ailleurs
            out_path = out_dir / f"{stem} ({n}).{ext}"
            n += 1
        # Métadonnées gardées ; recadrage en mode résolution = 300 DPI
        # pour que Photoshop retrouve la taille d'impression.
        dpi = (300, 300) if fmt and not fmt.startswith("Ratio_") \
            else (src_dpi or (300, 300))
        src_exif[0x0112] = 1  # orientation déjà appliquée
        # Photoshop lit la résolution EXIF avant celle du JFIF.
        src_exif[0x011A], src_exif[0x011B] = dpi
        src_exif[0x0128] = 2  # pouces
        if alpha:
            result.save(str(out_path), format="PNG", dpi=dpi,
                        exif=src_exif.tobytes(),
                        icc_profile=image_ops._SRGB_ICC)
        else:
            result.save(str(out_path), format="JPEG",
                        subsampling=0, quality=100, dpi=dpi,
                        exif=src_exif.tobytes(),
                        icc_profile=image_ops._SRGB_ICC)
        # L'original est déjà en sécurité dans ORIGINAUX/ : on retire
        # la source d'extension différente pour ne garder qu'une seule
        # version (la dernière validée) dans le dossier courant.
        if (not away and src_path != out_path
                and src_path.exists()):
            for attempt in range(5):
                try:
                    src_path.unlink()
                    break
                except OSError:
                    if attempt == 4:
                        raise
                    time.sleep(0.3 * (attempt + 1))
        # Seulement une fois tout réussi : un nouvel essai repart du
        # même résultat IA et du même format.
        state["staged"].pop(name, None)
        state.get("crop_fmt", {}).pop(name, None)
        state["batch_ok"][name] = copy.deepcopy(file_params)

    def _show_failed(failed, done, total):
        """Lot en partie ou totalement raté : rien n'est perdu, on peut
        corriger le dossier et réessayer, ou enregistrer ailleurs."""
        folder = state["out_dir"]

        def _retry(e=None):
            fail_dlg.open = False
            _confirm_batch(None)

        async def _elsewhere(e):
            picked = await ft.FilePicker().get_directory_path(
                dialog_title="Enregistrer dans")
            if picked:
                state["out_dir"] = Path(picked)
                _retry()

        def _open_folder(e):
            if sys.platform == "win32":
                os.startfile(folder)
            else:
                subprocess.Popen(["open" if sys.platform == "darwin"
                                  else "xdg-open", str(folder)])

        def _close(e):
            fail_dlg.open = False
            page.update()

        lines = [ft.Text(f"{name} : {why}", size=CONSTANTS.TEXT_SM,
                         color=WHITE) for name, why in failed[:8]]
        if len(failed) > 8:
            lines.append(ft.Text(f"+ {len(failed) - 8}",
                                 size=CONSTANTS.TEXT_SM, color=WHITE))
        fail_dlg = ft.AlertDialog(
            modal=True,
            icon=ft.Icon(ft.Icons.ERROR, color=RED, size=36),
            title=ft.Text(f"{done} / {total} enregistrées",
                          size=CONSTANTS.TEXT_LG, color=RED),
            content=ft.Column([
                *lines,
                ft.Text(str(folder), size=CONSTANTS.TEXT_SM, color=ORANGE,
                        selectable=True)],
                tight=True, spacing=6),
            actions=[
                ft.TextButton("Fermer", on_click=_close),
                ft.TextButton("Ouvrir le dossier", on_click=_open_folder),
                ft.TextButton("Réessayer", on_click=_retry),
                ft.FilledButton("Enregistrer ailleurs", bgcolor=GREEN,
                                color=DARK, on_click=_elsewhere)])
        ui_helpers.show_dialog(page, fail_dlg)

    def batch_worker(params_snapshot):
        # Enregistre en place, dans le dossier source — plus de sous-dossier
        # RETOUCHE. Le tout premier original de chaque fichier est préservé
        # dans ORIGINAUX/ (jamais écrasé par un lot ultérieur) ; le fichier
        # dans le dossier courant, lui, reflète toujours la dernière version
        # validée (retour user).
        out_dir = state["out_dir"]
        todo = [n for n in file_names if _is_edited(n)]
        total = len(todo)
        done = 0
        failed = []  # (nom, raison)
        # Réglages utilisés pour ce lot — rechargeables via "Charger des
        # réglages…" pour reprendre et ajuster un lot précédent. Première
        # écriture : un dossier protégé se voit ici, avant tout calcul.
        try:
            with open(out_dir / "retouche_params.json", "w",
                      encoding="utf-8") as f:
                # Réglages photo par photo : "Charger des réglages…" les
                # redistribue sur chaque image.
                json.dump(dict(params_snapshot, _photos={
                    n: _photo_params(n) for n in todo}), f, indent=2,
                    ensure_ascii=False)
        except Exception as exc:
            traceback.print_exc()
            failed.append((out_dir.name or str(out_dir), _why(exc)))
            todo = []
        for i, name in enumerate(todo):
            if batch_stop.is_set():
                break
            print(f"Image {i + 1} sur {total}")
            try:
                _process_one(name, out_dir)
                done += 1
            except Exception as exc:
                traceback.print_exc()
                failed.append((name, _why(exc)))

            async def _tick(done=i + 1, total=total):
                _update_progress(done, total)
                progress_bar.update()
                progress_text.update()
                veil_text.update()
            page.run_task(_tick)

        stopped = batch_stop.is_set()
        if failed:
            print(f"{done} image(s) sur {total} enregistrée(s)")
        elif stopped:
            print(f"Traitement interrompu — {done} image(s) sur {total} "
                  f"traitées, enregistrées dans {out_dir}")
        else:
            print("Terminé !")
            print(f"NAVIGATE_TO:{out_dir}")

        async def _done(stopped=stopped, done=done, total=total):
            if failed:
                progress_text.value = f"{done} / {total}"
                _set_batch_running(False)
                _refresh_filmstrip()
                _show_failed(failed, done, total)
                return
            # Interruption : on reste dans l'app (les réglages sont encore
            # là, on peut relancer) ; fin normale : on ferme comme avant.
            if stopped:
                progress_text.value = (
                    f"Interrompu — {done} / {total} traitées, enregistrées "
                    f"sur place.")
                _set_batch_running(False)
                page.update()
                return
            progress_text.value = "Terminé !"
            progress_text.update()
            await asyncio.sleep(1)
            try:
                await page.window.destroy()
            except Exception:
                pass
        page.run_task(_done)

    def _confirm_batch(e):
        dlg.open = False
        # Voile de chargement visible quel que soit l'onglet (retour
        # user) : retour sur l'aperçu principal, qui le porte.
        if state.get("tab") in embedded_tabs:
            _show_pane("settings")
        page.update()
        _store_photo()
        for n in file_names:
            if _is_edited(n):
                state["overrides"][n] = copy.deepcopy(_photo_params(n))
        params_snapshot = copy.deepcopy(state["params"])
        n_todo = sum(_is_edited(n) for n in file_names)
        batch_stop.clear()
        _set_batch_running(True)
        progress_bar.visible = True
        progress_bar.value = 0
        progress_text.value = f"0 / {n_todo}"
        veil_text.value = f"Traitement 0 / {n_todo}…"
        page.update()
        threading.Thread(target=batch_worker, args=(params_snapshot,),
                         daemon=True).start()

    def _cancel_batch(e):
        dlg.open = False
        page.update()

    # Pipeline de retouche géré en RVB sRGB (cf. image_ops.open_srgb) : une
    # image source CMJN (ex. FOGRA29, usage B2B) en ressort en RVB, profil
    # colorimétrique perdu — on prévient AVANT le lancement plutôt qu'après
    # coup (retour user, cas réel avec un client B2B).
    dlg_text = ft.Text("", size=CONSTANTS.TEXT_SM, color=WHITE)
    _dlg_content = [dlg_text]
    _cmyk_count = 0
    for _name in file_names:
        try:
            with Image.open(folder_path / _name) as _im:
                if _im.mode == "CMYK":
                    _cmyk_count += 1
        except Exception:
            pass
    if _cmyk_count:
        _dlg_content.append(ft.Text(
            f"⚠ {_cmyk_count} image(s) en CMJN seront converties en RVB "
            "sRGB (profil colorimétrique non conservé).",
            size=CONSTANTS.TEXT_SM, color=ORANGE))

    dlg = ft.AlertDialog(
        title=ft.Text("Lancer le traitement complet ?",
                     size=CONSTANTS.TEXT_SM, color=WHITE),
        content=ft.Column(_dlg_content, tight=True, spacing=6),
        actions=[ft.TextButton("Annuler", on_click=_cancel_batch),
                ft.TextButton("Lancer", on_click=_confirm_batch)],
    )

    def _open_batch_dialog(e):
        _stage_ia()
        n = sum(_is_edited(n) for n in file_names)
        if not n:
            return
        dlg_text.value = (f"{n} image(s) retouchée(s) seront enregistrées "
                          "sur place (originaux conservés dans ORIGINAUX/).")
        # Ajouté une seule fois : un 2e append du même dialogue
        # désynchronise l'overlay (RangeError « 0..1: 2 », retour user).
        if dlg not in page.overlay:
            page.overlay.append(dlg)
        dlg.open = True
        page.update()

    batch_button = ft.FilledButton(
        "Valider 0 image",
        icon=ft.Icons.PLAY_ARROW, bgcolor=GREEN, color=DARK,
        height=CONSTANTS.TOUCH_TARGET,  # action principale : cible au doigt
        expand=True, on_click=_open_batch_dialog,
        style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(
            radius=CONSTANTS.BUTTON_RADIUS)))

    batch_row = ft.Row([batch_button])

    # « Enregistrer comme réglages par défaut » a été retiré : les
    # préréglages nommés couvrent cet usage sans réécrire CONSTANTS.py.

    # ── Resynchronisation de l'UI depuis state["params"] ────────────────
    def _sync_controls_from_params():
        """Reflète state["params"] (déjà à jour) sur tous les contrôles —
        partagé par Réinitialiser et Charger des réglages."""
        for lv, dct in reset_registry.get("levels", []):
            lv.selected_index = min(1, int(dct["precise"]))
            _seg_ink(lv)
            lv.update()
        for vm, dct in reset_registry.get("modes", []):
            vm.selected_index = max(0, int(dct["volume"]) - 1)
            _seg_ink(vm)
            vm.update()
        for hook in mode_hooks.values():
            hook()
        for sw, dct, key in reset_registry.get("toggles", []):
            sw.value = dct[key]
            sw.update()
        for switch, dct in reset_registry["switches"]:
            switch.value = dct["enabled"]
            switch.update()
            # Lumière et Couleur partagent le même dict : les deux.
            for name, sec in sections.items():
                if sec["param"] is dct:
                    _refresh_header(name)
            _refresh_header(_dct_to_section.get(id(dct)))
        for column, label, dct, key in reset_registry["sliders"]:
            column.data()  # cf. _slider_row : rafraîchit depuis dct[key]
        for field, dct, key in reset_registry["fields"]:
            field.value = str(dct[key])
            field.update()
            field.data()

        if state.get("tab") == "masks":
            _masks_resync()
        virage_preset_dd.value = vi["preset"]
        # "Auto" si le mode courant correspond à celui du préréglage (cas
        # le plus fréquent après un chargement), sinon le mode explicite
        # (retour user : un fichier chargé avec un mode dévié du
        # préréglage ne doit pas être affiché comme "Auto").
        preset_mode = CONSTANTS.VIRAGE_PRESETS.get(vi["preset"], {}).get("mode")
        virage_mode_dd.value = (
            "Auto (préréglage)" if vi["mode"] == preset_mode
            else _mode_labels.get(vi["mode"], "Auto (préréglage)"))
        virage_preset_dd.update()
        virage_mode_dd.update()

        lut_dd.value = lu["name"] or None
        lut_dd.update()

        copyright_mode_dd.value = {
            "date": "Date", "filename": "Nom de fichier",
            "custom": "Personnalisé"}[cp["mode"]]
        copyright_custom_field.value = cp["custom_text"]
        copyright_custom_field.visible = (cp["mode"] == "custom")
        copyright_mode_dd.update()
        copyright_custom_field.update()

        page.update()

    # ── Charger des réglages depuis un fichier retouche_params.json ────
    # (déposé par chaque lot, cf. batch_worker) — pour reprendre et
    # ajuster les réglages d'un lot précédent.
    load_params_status = ft.Text("", size=CONSTANTS.TEXT_SM, color=GREEN)

    async def _open_load_params_picker(e):
        files = await ft.FilePicker().pick_files(
            dialog_title="Charger des réglages retouche",
            initial_directory=str(folder_path),
            file_type=ft.FilePickerFileType.CUSTOM,
            allowed_extensions=["json"], allow_multiple=False)
        if not files or not files[0].path:
            return
        try:
            with open(files[0].path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            photos = loaded.pop("_photos", {})
            loaded.setdefault("masques", [])
            loaded.pop("depth_fix", None)
            if photos and state["base"] is None:
                state["base"] = copy.deepcopy(state["params"])
            for n, prm in photos.items():
                if n in file_names:
                    prm.setdefault("masques", [])
                    state["overrides"][n] = prm
            _update_in_place(state["params"], copy.deepcopy(
                photos.get(state["cur"]) or loaded))
            if photos:
                _refresh_filmstrip()
        except Exception as exc:
            load_params_status.value = f"Erreur : {exc}"
            load_params_status.color = RED
            load_params_status.update()
            return
        _sync_controls_from_params()
        load_params_status.value = f"Réglages chargés depuis {files[0].name}."
        load_params_status.color = GREEN
        load_params_status.update()
        _veil_until_render()

    load_params_button = ft.FilledButton(
        "Charger des réglages…", icon=ft.Icons.FOLDER_OPEN_OUTLINED,
        on_click=_open_load_params_picker, bgcolor=GREY, color=WHITE,
        height=CONSTANTS.TOUCH_TARGET, expand=True,
        style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(
            radius=CONSTANTS.BUTTON_RADIUS)))

    # ── Préréglages nommés ─────────────────────────────────────────────
    # Seule voie pour retrouver des réglages : un choix dans une liste, un
    # tap. Le retouche_params.json déposé par chaque lot a le même format,
    # donc reprendre les réglages d'un lot précédent = déposer son fichier
    # dans PRESETS_DIR.
    preset_status = ft.Text("", size=CONSTANTS.TEXT_SM, color=GREEN)

    selected_preset = {"name": None}
    preset_list = ft.ListView(expand=True, spacing=2)

    def _render_presets():
        preset_list.controls = [
            ft.Container(
                content=ft.Text(n, size=CONSTANTS.TEXT_SM, color=WHITE,
                                max_lines=1,
                                overflow=ft.TextOverflow.ELLIPSIS),
                bgcolor=(GREY if n == selected_preset["name"] else None),
                border_radius=6, ink=True,
                padding=ft.Padding(CONSTANTS.SPACE_MD, CONSTANTS.SPACE_SM,
                                   CONSTANTS.SPACE_MD, CONSTANTS.SPACE_SM),
                on_click=lambda e, n=n: _on_preset_select(n))
            for n in list_presets()]

    def _on_preset_select(name):
        selected_preset["name"] = name
        _render_presets()
        preset_list.update()
        try:
            loaded = load_preset(name)
            loaded.pop("_photos", None)
            loaded.pop("depth_fix", None)
            loaded.setdefault("masques", [])
            _update_in_place(state["params"], loaded)
        except Exception as exc:
            preset_status.value = f"Erreur : {exc}"
            preset_status.color = RED
            preset_status.update()
            return
        _sync_controls_from_params()
        preset_status.value = f"Préréglage « {name} » appliqué."
        preset_status.color = GREEN
        preset_status.update()
        _veil_until_render()

    _render_presets()

    preset_name_field = ft.TextField(
        label="Nom du préréglage", autofocus=True,
        bgcolor=DARK, border=CONSTANTS.input_border(VIOLET), color=WHITE,
        text_size=CONSTANTS.TEXT_SM)

    def _confirm_save_preset(e):
        try:
            saved = save_preset(preset_name_field.value, state["params"])
        except Exception as exc:
            preset_status.value = f"Erreur : {exc}"
            preset_status.color = RED
            preset_save_dlg.open = False
            page.update()
            return
        preset_save_dlg.open = False
        selected_preset["name"] = saved
        _render_presets()
        preset_status.value = f"Préréglage « {saved} » enregistré."
        preset_status.color = GREEN
        page.update()

    def _cancel_save_preset(e):
        preset_save_dlg.open = False
        page.update()

    preset_save_dlg = ft.AlertDialog(
        title=ft.Text("Enregistrer les réglages actuels",
                     size=CONSTANTS.TEXT_SM, color=WHITE),
        content=preset_name_field,
        actions=[ft.TextButton("Annuler", on_click=_cancel_save_preset),
                ft.TextButton("Enregistrer", on_click=_confirm_save_preset)],
    )

    def _open_save_preset_dialog(e):
        # Prérempli avec la sélection courante : réenregistrer un
        # préréglage après retouche est le cas le plus fréquent, et ça
        # évite de retaper un nom au clavier.
        preset_name_field.value = selected_preset["name"] or ""
        if preset_save_dlg not in page.overlay:
            page.overlay.append(preset_save_dlg)
        preset_save_dlg.open = True
        page.update()

    def _rect_btn(label, icon, color, handler):
        return ft.FilledButton(
            label, icon=icon, on_click=handler, bgcolor=color, color=DARK,
            height=CONSTANTS.TOUCH_TARGET, expand=True,
            style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(
                radius=CONSTANTS.BUTTON_RADIUS)))

    save_preset_button = _rect_btn(
        "Enregistrer le préréglage", ft.Icons.SAVE_OUTLINED, VIOLET,
        _open_save_preset_dialog)

    # ── Boutons rapides (Auto / N&B / Réinitialiser, à la LightCraft) ──
    def _on_auto(e):
        if state["proxy"] is None:
            return
        co.update(image_ops.auto_tone(state["proxy"]))
        co["enabled"] = True
        _sync_controls_from_params()
        live_preview_tick()

    def _on_bw(e):
        co["saturation"] = 0 if co["saturation"] <= -100 else -100
        co["enabled"] = True
        _sync_controls_from_params()
        live_preview_tick()

    def _apply_wb(found):
        if found is None:
            return
        co["white_balance"], co["hue"] = found
        co["enabled"] = True
        _sync_controls_from_params()
        live_preview_tick()

    def _on_auto_wb(mode):
        """1er clic : réglage auto + pipette armée (bouton en bleu, curseur
        en croix) ; un tap sur l'aperçu affine depuis la zone cliquée.
        Re-clic sur le bouton : pipette désarmée."""
        def handler(e):
            if state["proxy"] is None:
                return
            pick["mode"] = None if pick["mode"] == mode else mode
            for m, btn in wb_buttons.items():
                armed = pick["mode"] == m
                btn.style.color = BLUE if armed else WHITE
                btn.style.side = ft.BorderSide(1, BLUE if armed else GREY)
                btn.update()
            preview_tap.mouse_cursor = (ft.MouseCursor.PRECISE
                                        if pick["mode"] else None)
            # Pipette armée : le glisser trace la zone au lieu de
            # déplacer l'aperçu zoomé.
            preview_viewer.pan_enabled = pick["mode"] is None
            preview_tap.update()
            preview_viewer.update()
            if pick["mode"]:
                _apply_wb(image_ops.auto_white_balance(state["proxy"], mode))
        return handler

    def _on_reset(e):
        fresh = default_params()
        # Retouches de la carte gardées : « Tout effacer » du pinceau.
        fresh["depth_fix"] = state["params"].get("depth_fix", [])
        _update_in_place(state["params"], fresh)
        _sync_controls_from_params()
        live_preview_tick()

    def _quick_btn(label, handler):
        return ft.OutlinedButton(
            label, on_click=handler, height=32,
            style=ft.ButtonStyle(
                color=WHITE, side=ft.BorderSide(1, GREY),
                padding=ft.Padding(CONSTANTS.SPACE_MD, 0,
                                   CONSTANTS.SPACE_MD, 0)))

    wb_buttons = {"white": _quick_btn("Blanc", _on_auto_wb("white")),
                  "skin": _quick_btn("Peau", _on_auto_wb("skin"))}

    quick_row = ft.Row([
        _quick_btn("Auto", _on_auto), _quick_btn("N&B", _on_bw),
        wb_buttons["white"], wb_buttons["skin"],
        ft.Container(expand=True), _quick_btn("Réinitialiser", _on_reset),
    ], spacing=CONSTANTS.SPACE_SM)

    # ── Groupes repliables (sous-menus imbriqués, en-tête discret) ──────
    def _group(title, members):
        head = ft.Text(title.upper(), size=CONSTANTS.TEXT_SM - 2,
                       color=LIGHT_GREY, weight=ft.FontWeight.W_600)
        return ft.Column(
            [ft.Container(head, padding=ft.Padding(
                0, CONSTANTS.SPACE_MD, 0, CONSTANTS.SPACE_XS))] + members,
            spacing=CONSTANTS.SPACE_SM)

    settings_pane = ft.Column([
        _group("Base", [section_couleur]),
        _group("Couleur créative", [section_virage, section_lut]),
        _group("Détails", [section_nettete, section_structure,
                           section_denoise]),
        _group("Ambiance",
               [section_dramatic, section_mystique, section_brume,
                section_rayons,
                section_bokeh, section_vignette]),
        _group("Effets pellicule",
               [section_grain1, section_grain2, section_halation,
                section_bloom, section_ca, section_desat]),
        _group("Sortie", [section_copyright]),
    ], spacing=CONSTANTS.SPACE_XS, scroll=ft.ScrollMode.AUTO, expand=True)

    presets_pane = ft.Column([
        ft.Text("Préréglages", size=CONSTANTS.TEXT_SM, color=WHITE,
                weight=ft.FontWeight.W_600),
        preset_list, preset_status, load_params_status,
        ft.Row([save_preset_button]),
        ft.Row([load_params_button]),
    ], spacing=CONSTANTS.SPACE_MD, expand=True, visible=False)

    # ── Masques locaux (radial / linéaire) ───────────────────────────
    # Le masque sélectionné EST `mask_edit` (même objet dans la liste) :
    # curseurs et poignées écrivent directement dedans ; changer de
    # sélection y recopie le masque choisi et rend une copie au précédent.
    mask_edit = {**image_ops.new_mask("radial"), "near": 0, "far": 40}
    # Réglages hors du masque : même principe, mask_edit["out"].
    mask_out = mask_edit["out"]
    mask_ui = {"sel": None, "drag": None, "side": "in"}

    def _masks():
        return state["params"].setdefault("masques", [])

    def _frac_to_disp(fx, fy):
        proxy = state["proxy"]
        w, h = image_display.width, image_display.height
        scale = min(w / proxy.width, h / proxy.height)
        return (fx * proxy.width * scale + (w - proxy.width * scale) / 2,
                fy * proxy.height * scale + (h - proxy.height * scale) / 2)

    def _disp_to_frac(x, y):
        proxy = state["proxy"]
        w, h = image_display.width, image_display.height
        scale = min(w / proxy.width, h / proxy.height)
        return ((x - (w - proxy.width * scale) / 2) / (proxy.width * scale),
                (y - (h - proxy.height * scale) / 2) / (proxy.height * scale))

    def _mask_handles(m):
        """Poignées (nom, x, y) en pixels d'affichage."""
        if m["type"] in ("depth", "ia"):
            return []  # réglé aux curseurs / à la demande écrite
        if m["type"] == "radial":
            return [("c", *_frac_to_disp(m["cx"], m["cy"])),
                    ("rx", *_frac_to_disp(m["cx"] + m["rx"], m["cy"])),
                    ("ry", *_frac_to_disp(m["cx"], m["cy"] + m["ry"]))]
        p0 = _frac_to_disp(m["x0"], m["y0"])
        p1 = _frac_to_disp(m["x1"], m["y1"])
        return [("p0", *p0), ("p1", *p1),
                ("mid", (p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2)]

    def _draw_masks():
        shapes = []
        if state["proxy"] is not None:
            for i, m in enumerate(_masks()):
                hs = _mask_handles(m)
                if not hs:
                    continue
                if i != mask_ui["sel"]:
                    shapes.append(cv.Circle(hs[0][1], hs[0][2], 6, paint=ft.Paint(
                        color=WHITE, style=ft.PaintingStyle.STROKE,
                        stroke_width=2)))
                    continue
                line = ft.Paint(color=WHITE, style=ft.PaintingStyle.STROKE,
                                stroke_width=1.5)
                if m["type"] == "radial":
                    (_n, cx, cy), (_a, ex, _b), (_c, _d, ey) = hs
                    rx, ry = abs(ex - cx), abs(ey - cy)
                    shapes.append(cv.Oval(cx - rx, cy - ry, 2 * rx, 2 * ry,
                                          paint=line))
                    k = 1 - max(m["feather"], 1) / 100
                    shapes.append(cv.Oval(cx - rx * k, cy - ry * k,
                                          2 * rx * k, 2 * ry * k,
                                          paint=ft.Paint(
                                              color=ft.Colors.with_opacity(
                                                  0.5, WHITE),
                                              style=ft.PaintingStyle.STROKE,
                                              stroke_width=1)))
                else:
                    (_n, x0, y0), (_m, x1, y1), _mid = hs
                    dx, dy = x1 - x0, y1 - y0
                    n = (dx * dx + dy * dy) ** 0.5 or 1
                    px, py = -dy / n * 2000, dx / n * 2000
                    for x, y in ((x0, y0), (x1, y1)):
                        shapes.append(cv.Line(x - px, y - py, x + px, y + py,
                                              paint=line))
                    shapes.append(cv.Line(x0, y0, x1, y1, paint=ft.Paint(
                        color=ft.Colors.with_opacity(0.5, WHITE),
                        stroke_width=1)))
                for name, x, y in hs:
                    shapes.append(cv.Circle(x, y, 7, paint=ft.Paint(
                        color=VIOLET if name in ("c", "mid") else WHITE)))
        mask_canvas.shapes = shapes
        mask_canvas.update()

    def _mask_pan_down(e):
        if state["proxy"] is None:
            return
        x, y = e.local_position.x, e.local_position.y
        best = None
        for i, m in enumerate(_masks()):
            for name, hx, hy in _mask_handles(m):
                d = ((hx - x) ** 2 + (hy - y) ** 2) ** 0.5
                if d < 24 and (best is None or d < best[0]):
                    best = (d, i, name)
        if best is None:
            mask_ui["drag"] = None
            return
        _select_mask(best[1])
        mask_ui["drag"] = (best[2], _disp_to_frac(x, y),
                           {k: mask_edit.get(k) for k in
                            ("cx", "cy", "x0", "y0", "x1", "y1")})
        state["dragging"] = True

    def _mask_pan_update(e):
        if not mask_ui["drag"]:
            return
        name, (sx, sy), start = mask_ui["drag"]
        fx, fy = _disp_to_frac(e.local_position.x, e.local_position.y)
        dx, dy = fx - sx, fy - sy
        m = mask_edit
        if name == "c":
            m["cx"], m["cy"] = start["cx"] + dx, start["cy"] + dy
        elif name == "rx":
            m["rx"] = max(0.01, abs(fx - m["cx"]))
        elif name == "ry":
            m["ry"] = max(0.01, abs(fy - m["cy"]))
        elif name == "p0":
            m["x0"], m["y0"] = fx, fy
        elif name == "p1":
            m["x1"], m["y1"] = fx, fy
        else:
            for k in ("x0", "x1"):
                m[k] = start[k] + dx
            for k in ("y0", "y1"):
                m[k] = start[k] + dy
        _draw_masks()
        live_preview_tick()

    def _mask_pan_end(e):
        if mask_ui["drag"]:
            mask_ui["drag"] = None
            state["dragging"] = False
            live_preview_tick()

    def _select_mask(i):
        masks = _masks()
        old = mask_ui["sel"]
        if old is not None and old < len(masks) and masks[old] is mask_edit:
            masks[old] = copy.deepcopy(mask_edit)
        mask_ui["sel"] = i
        if i is not None:
            mask_edit.clear()
            mask_edit.update({"near": 0, "far": 40},
                             **copy.deepcopy(masks[i]))
            masks[i] = mask_edit
            out = mask_edit.get("out") or {}  # absent des anciens réglages
            mask_out.clear()
            mask_out.update({k: 0 for k in image_ops.MASK_ADJ_KEYS}, **out)
            mask_edit["out"] = mask_out
            invert_switch.value = mask_edit["invert"]
            for side in mask_sides.values():
                side["stops"].value = bool(
                    side["dct"].get("exposure_stops"))
            feather_row.visible = mask_edit["type"] in ("radial", "depth")
            ia_feather_row.visible = mask_edit["type"] == "ia"
            for row in depth_rows:
                row.visible = mask_edit["type"] == "depth"
            ia_row.visible = mask_edit["type"] == "ia"
            ia_field.value = mask_edit.get("prompt", "")
            linked = bool(mask_edit.get("link")) and i > 0
            link_switch.value = linked
            link_switch.visible = i > 0
            invert_switch.visible = not linked
            side_row.visible = not linked
            _show_side()
            for col in mask_rows:
                col.data()
        mask_editor.visible = i is not None
        _render_mask_list()
        page.update()
        _draw_masks()

    def _add_mask(kind):
        def handler(e):
            if state["proxy"] is None:
                return
            _masks().append(image_ops.new_mask(kind))
            _select_mask(len(_masks()) - 1)
            live_preview_tick()
        return handler

    def _toggle_mask(i):
        def handler(e):
            m = _masks()[i]
            m["enabled"] = not m.get("enabled", True)
            _render_mask_list()
            mask_list.update()
            live_preview_tick()
        return handler

    def _delete_mask(i):
        def handler(e):
            masks = _masks()
            if mask_ui["sel"] == i:
                mask_ui["sel"] = None
            masks.pop(i)
            sel = mask_ui["sel"]
            if sel is not None and sel > i:
                mask_ui["sel"] = sel - 1
            _select_mask(mask_ui["sel"])
            live_preview_tick()
        return handler

    def _render_mask_list():
        rows = []
        counts = {"radial": 0, "linear": 0, "depth": 0, "ia": 0}
        names = {"radial": "Radial ", "linear": "Linéaire ",
                 "depth": "Profondeur ", "ia": "IA "}
        icons = {"radial": ft.Icons.RADIO_BUTTON_UNCHECKED,
                 "linear": ft.Icons.GRADIENT, "depth": ft.Icons.LANDSCAPE,
                 "ia": ft.Icons.AUTO_AWESOME}
        for i, m in enumerate(_masks()):
            counts[m["type"]] += 1
            label = (m.get("prompt") if m["type"] == "ia" and m.get("prompt")
                     else names[m["type"]] + str(counts[m["type"]]))
            on = m.get("enabled", True)
            rows.append(ft.Container(
                content=ft.Row([
                    ft.Icon(icons[m["type"]], size=CONSTANTS.ICON_SM,
                            color=WHITE if on else LIGHT_GREY),
                    ft.Text(label, expand=True, size=CONSTANTS.TEXT_SM,
                            color=WHITE if on else LIGHT_GREY),
                    ft.IconButton(
                        ft.Icons.VISIBILITY if on
                        else ft.Icons.VISIBILITY_OFF,
                        icon_size=CONSTANTS.ICON_SM, icon_color=LIGHT_GREY,
                        on_click=_toggle_mask(i)),
                    ft.IconButton(ft.Icons.DELETE_OUTLINE,
                                  icon_size=CONSTANTS.ICON_SM,
                                  icon_color=LIGHT_GREY,
                                  on_click=_delete_mask(i)),
                ], spacing=CONSTANTS.SPACE_XS),
                bgcolor=GREY if i == mask_ui["sel"] else None,
                border_radius=6,
                padding=ft.Padding(CONSTANTS.SPACE_SM
                                   + (CONSTANTS.SPACE_LG if i and m.get("link")
                                      else 0), 0, 0, 0),
                on_click=lambda e, i=i: _select_mask(i)))
        mask_list.controls = rows

    def _masks_resync():
        """Paramètres remplacés (préréglage, photo, Réinitialiser) : la
        sélection pointe vers un ancien masque → resélection."""
        masks = _masks()
        sel = mask_ui["sel"]
        if sel is not None and (sel >= len(masks)
                                or masks[sel] is not mask_edit):
            mask_ui["sel"] = None
            _select_mask(sel if sel < len(masks) else None)
        else:
            _render_mask_list()
            mask_list.update()
            _draw_masks()

    def _on_link(e):
        mask_edit["link"] = link_switch.value
        _select_mask(mask_ui["sel"])
        live_preview_tick()

    def _on_invert(e):
        mask_edit["invert"] = invert_switch.value
        live_preview_tick()

    def _nb3_run(what, done):
        """Carte NB3 (payante) en tâche de fond, sous le voile ; rien
        si elle est déjà en cache."""
        src = state.get("source_image")
        if src is None or image_ops.nb3_cached(src, what) is not None:
            done()
            return
        veil_text.value = "Nano Banana 3…"
        ui_helpers.set_busy_veil(load_veil, True)
        ia_bar.visible, ia_ok.disabled = True, True
        page.update()

        def _work():
            try:
                image_ops.nb3_compute(src, what)
            except Exception as exc:
                print(f"[NB3] {exc!r}", file=sys.stderr)
            ui_helpers.set_busy_veil(load_veil, False)
            ia_bar.visible, ia_ok.disabled = False, False
            page.update()
            done()
        threading.Thread(target=_work, daemon=True).start()

    def _on_ia_prompt(e):
        mask_edit["prompt"] = (ia_field.value or "").strip()
        _render_mask_list()
        mask_list.update()
        if mask_edit["prompt"]:
            _nb3_run(mask_edit["prompt"], live_preview_tick)

    # Validation explicite (retour user) : plus d'appel payant au blur.
    ia_field = ft.TextField(hint_text="la robe, le ciel, les cheveux…",
                            dense=True, expand=True,
                            on_submit=_on_ia_prompt)
    ia_ok = ft.Button("Valider", icon=ft.Icons.CHECK, bgcolor=VIOLET,
                      color=DARK, on_click=_on_ia_prompt)
    ia_bar = ft.ProgressBar(color=VIOLET, bgcolor=GREY, visible=False)
    ia_row = ft.Column([ft.Row([ia_field, ia_ok]), ia_bar],
                       spacing=CONSTANTS.SPACE_XS, visible=False)
    mask_list = ft.Column(spacing=CONSTANTS.SPACE_XS)
    invert_switch = ft.Switch(label="Inverser", active_color=VIOLET,
                              on_change=_on_invert)
    link_switch = ft.Switch(label="Lier au précédent", active_color=VIOLET,
                            on_change=_on_link)
    feather_row = _slider_row("Contour", mask_edit, "feather", 1, 100,
                              reset=50)
    depth_rows = [_depth_picker(
        mask_edit, after=lambda: [r.data() for r in depth_rows[1:]]),
                  _slider_row("Proche", mask_edit, "near", 0, 100, reset=0),
                  _slider_row("Loin", mask_edit, "far", 0, 100, reset=40)]
    # Sélection IA : déjà nette, contour à 1 par défaut (retour user).
    ia_feather_row = _slider_row("Contour", mask_edit, "feather", 1, 100,
                                 reset=1)
    mask_rows = [feather_row, ia_feather_row] + depth_rows
    _recolor_sliders(feather_row, VIOLET)
    _recolor_sliders(ia_feather_row, VIOLET)
    for row in depth_rows[1:]:
        _recolor_sliders(row, VIOLET)
    depth_rows[0].visible = False

    def _mask_zone(title, color, controls):
        return ft.Container(
            content=ft.Column(
                [ft.Text(title.upper(), size=CONSTANTS.TEXT_SM - 2,
                         color=color, weight=ft.FontWeight.W_600)]
                + controls, spacing=CONSTANTS.SPACE_XS),
            border=ft.Border(left=ft.BorderSide(3, color)),
            padding=ft.Padding(CONSTANTS.SPACE_SM, CONSTANTS.SPACE_XS, 0,
                               CONSTANTS.SPACE_XS))

    def _mask_side(dct):
        """Curseurs Lumière + Couleur d'un côté du masque."""
        def _on_stops(e):
            dct["exposure_stops"] = stops.value
            live_preview_tick()

        stops = ft.Switch(label="Exposition IL", active_color=ORANGE,
                          on_change=_on_stops)
        light_rows = [_slider_row(lbl, dct, key, -100, 100)
                      for lbl, key in (("Exposition", "exposure"),
                                       ("Contraste", "contrast"),
                                       ("Hautes lumières", "highlights"),
                                       ("Ombres", "shadows"),
                                       ("Blancs", "whites"),
                                       ("Noirs", "blacks"))]
        color_rows = [
            _slider_row("Saturation", dct, "saturation", -100, 100,
                        gradient=CONSTANTS.RETOUCHE_LOT_GRADIENT_SAT),
            _slider_row("Vibrance", dct, "vibrance", -100, 100,
                        gradient=CONSTANTS.RETOUCHE_LOT_GRADIENT_VIB),
            _slider_row("Balance des blancs", dct, "white_balance", -100, 100,
                        gradient=CONSTANTS.RETOUCHE_LOT_GRADIENT_WB),
            _slider_row("Teinte", dct, "hue", -100, 100,
                        gradient=CONSTANTS.RETOUCHE_LOT_GRADIENT_HUE)]
        mask_rows.extend(light_rows + color_rows)
        for col in light_rows:
            _recolor_sliders(col, ORANGE)
        for col in color_rows:
            _recolor_sliders(col, GREEN)
        return {"dct": dct, "stops": stops, "zones": ft.Column([
            _mask_zone("Lumière", ORANGE, [stops] + light_rows),
            _mask_zone("Couleur", GREEN, color_rows),
        ], spacing=CONSTANTS.SPACE_MD)}

    mask_sides = {"in": _mask_side(mask_edit), "out": _mask_side(mask_out)}

    def _show_side(side=None):
        mask_ui["side"] = side or mask_ui["side"]
        for key, btn in side_btns.items():
            on = key == mask_ui["side"]
            btn.bgcolor = VIOLET if on else GREY
            btn.color = btn.icon_color = DARK if on else WHITE
            mask_sides[key]["zones"].visible = on and side_row.visible
        if side:
            page.update()

    side_btns = {
        "in": _rect_btn("Intérieur", None, VIOLET,
                        lambda e: _show_side("in")),
        "out": _rect_btn("Extérieur", None, VIOLET,
                         lambda e: _show_side("out"))}
    side_row = ft.Row(list(side_btns.values()))
    mask_editor = ft.Column([
        _mask_zone("Masque", VIOLET,
                   [ia_row, link_switch, invert_switch, *depth_rows,
                    feather_row, ia_feather_row]),
        side_row,
        *[side["zones"] for side in mask_sides.values()],
    ], spacing=CONSTANTS.SPACE_MD, visible=False)

    masks_pane = ft.Column([
        ft.Row([
            _rect_btn("Radial", ft.Icons.RADIO_BUTTON_UNCHECKED, VIOLET,
                      _add_mask("radial")),
            _rect_btn("Linéaire", ft.Icons.GRADIENT, BLUE,
                      _add_mask("linear")),
        ]),
        # Deux par deux : à quatre, les libellés étaient coupés.
        ft.Row([
            _rect_btn("Profondeur", ft.Icons.LANDSCAPE, GREEN,
                      _add_mask("depth")),
            _rect_btn("IA", ft.Icons.AUTO_AWESOME, PINK,
                      _add_mask("ia")),
        ]),
        mask_list,
        mask_editor,
    ], spacing=CONSTANTS.SPACE_MD, expand=True, visible=False,
        scroll=ft.ScrollMode.AUTO)

    # ── Rail d'icônes : interfaces spécialisées de la colonne droite ──
    panes = {"settings": settings_pane, "masks": masks_pane,
             "presets": presets_pane}
    rail_buttons = {}

    def _show_pane(key):
        was_embedded = state.get("tab") in embedded_tabs
        if brush["on"] and key != "settings":
            _brush_set(False)
        _stage_ia()
        if key == "ia":
            _open_ia_tab()
        elif key == "redresser":
            _show_redresser(state["index"])
        elif key == "recadrage":
            _open_crop_tab()
        else:
            for k, pane in panes.items():
                pane.visible = k == key
        mask_canvas.visible = key == "masks"
        preview_viewer.pan_enabled = key != "masks"
        # Une seule bande de miniatures, déplacée vers l'onglet affiché.
        for slot in embedded_strips.values():
            slot.content = None
        if filmstrip in preview_column.controls:
            preview_column.controls.remove(filmstrip)
        # Même « Valider » dans tous les onglets (retour user) : déplacé
        # avec la bande de miniatures.
        batch_row.controls = []
        for slot in embedded_footers.values():
            slot.content = None
        if key in embedded_tabs:
            embedded_strips[key].content = filmstrip
            embedded_footers[key].content = ft.Column(
                [ft.Divider(height=1, color=GREY), ft.Row([batch_button])],
                spacing=CONSTANTS.SPACE_MD)
        else:
            preview_column.controls.insert(1, filmstrip)
            batch_row.controls = [batch_button]
        retouche_view.visible = key not in embedded_tabs
        for k, tab in embedded_tabs.items():
            tab.visible = k == key
        state["tab"] = key
        for k, btn in rail_buttons.items():
            btn.icon_color = BLUE if k == key else LIGHT_GREY
        page.update()
        if key == "masks":
            _masks_resync()
        if was_embedded and key not in embedded_tabs:
            # Retour depuis l'IA ou Redresser : la photo a pu changer.
            load_representative(state["index"])

    for _key, _icon, _tip in (
            ("settings", ft.Icons.TUNE, "Réglages"),
            ("presets", ft.Icons.BOOKMARKS_OUTLINED, "Préréglages"),
            ("masks", ft.Icons.GRADIENT, "Masques"),
            ("redresser", ft.Icons.STRAIGHTEN, "Redresser"),
            ("recadrage", ft.Icons.CROP, "Recadrage"),
            ("ia", ft.Icons.AUTO_AWESOME, "IA")):
        rail_buttons[_key] = ft.IconButton(
            _icon, tooltip=_tip, icon_size=CONSTANTS.ICON_SM,
            icon_color=BLUE if _key == "settings" else LIGHT_GREY,
            on_click=lambda e, k=_key: _show_pane(k))
    rail = ft.Container(
        content=ft.Column([
            rail_buttons["settings"], rail_buttons["masks"],
            rail_buttons["redresser"], rail_buttons["recadrage"],
            rail_buttons["ia"], rail_buttons["presets"],
        ], spacing=CONSTANTS.SPACE_SM,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER),
        width=_RAIL_W, bgcolor=DARK,
        padding=ft.Padding(0, CONSTANTS.SPACE_MD, 0, 0),
        border=ft.Border(left=ft.BorderSide(1, GREY)))

    # Colonne droite : histogramme en haut, boutons rapides, panneau du
    # rail ; progression et lancement du lot fixes en bas.
    controls_container = ft.Container(
        content=ft.Column([
            histogram_image,
            quick_row,
            ft.Column([settings_pane, masks_pane, presets_pane],
                      expand=True),
            ft.Row([progress_bar, progress_text],
                   spacing=CONSTANTS.SPACE_MD),
            # Pied identique dans tous les onglets : séparateur + Valider.
            ft.Divider(height=1, color=GREY),
            batch_row,
        ], spacing=CONSTANTS.SPACE_MD, expand=True),
        padding=CONSTANTS.SPACE_MD, bgcolor=DARK)

    def _on_key(e):
        if state.get("tab") == "recadrage":
            if crop_page.on_keyboard_event:
                crop_page.on_keyboard_event(e)
            return
        if state.get("tab") == "redresser":
            if (e.ctrl or e.meta) and e.key == "Z":
                redresser_tab._undo(e)
            return
        if state.get("tab") == "ia":
            handler = ia_page.on_keyboard_event
            if handler:
                handler(e)
            return
        if e.key == "Arrow Left":
            _prev(e)
        elif e.key == "Arrow Right":
            _next(e)
        elif e.key == "Home":
            load_representative(0)
        elif e.key == "End":
            load_representative(len(file_names) - 1)
    page.on_keyboard_event = _on_key

    retouche_view = ft.Row([
        ft.Container(content=preview_column, expand=True,
                     padding=ft.Padding(CONSTANTS.SPACE_MD,
                                        CONSTANTS.SPACE_MD, 0,
                                        CONSTANTS.SPACE_SM)),
        controls_container,
    ], expand=True, spacing=_ROW_SPACING,
       vertical_alignment=ft.CrossAxisAlignment.STRETCH)
    ia_view = ft.Container(expand=True)
    ia_strip = ft.Container(padding=ft.Padding(CONSTANTS.SPACE_MD, 0, 0,
                                               CONSTANTS.SPACE_SM))
    def _side():
        return ft.Container(width=_PANEL_W, padding=CONSTANTS.SPACE_MD,
                            bgcolor=DARK)

    def _embedded_tab(view, strip, side):
        """Onglet intégré : outil + miniatures à gauche, colonne droite
        commune pleine hauteur (comme Réglages)."""
        return ft.Row([ft.Column([view, strip], expand=True,
                                 spacing=CONSTANTS.SPACE_SM), side],
                      expand=True, visible=False, spacing=_ROW_SPACING,
                      vertical_alignment=ft.CrossAxisAlignment.STRETCH)

    ia_side = _side()
    ia_tab = _embedded_tab(ia_view, ia_strip, ia_side)
    ia_page = _TabPage(page, ia_view, width_offset=_RAIL_W,
                       height_offset=_FILMSTRIP_H + 2 * CONSTANTS.SPACE_SM)

    def _on_staged(name, img):
        """IA / Redresser : nouveau résultat en attente de « Valider »."""
        # RGBA gardé : détourage transparent (enregistré en PNG).
        state["staged"][name] = (img if img.mode == "RGBA"
                                 else img.convert("RGB"))
        if name != file_names[state["index"]] or state["tab"] != "ia":
            state["ia_stale"] = True
        _refresh_filmstrip()

    def _stage_ia():
        if ia_page.stage_current:
            ia_page.stage_current()
        if state.get("tab") == "redresser":
            # Plus de bouton « Appliquer » (retour user) : appliqué d'office.
            img = redresser_tab.pending()
            if img is not None:
                name = os.path.basename(redresser_tab.path)
                _on_staged(name, img)
                # Identité du résultat : au retour, Redresser reprend ses
                # lignes au lieu de repartir de ce résultat.
                redresser_tab.cache[redresser_tab.path]["out"] = (
                    state["staged"][name])
        app = getattr(crop_page, "app", None)
        if app and state.get("tab") == "recadrage":
            img = app.embedded_crop()
            if img is False:  # revenu à Taille réelle : on défait
                name = os.path.basename(app.image_paths[0])
                state.get("crop_fmt", {}).pop(name, None)
                if getattr(crop_page, "base", None) is None:
                    state["staged"].pop(name, None)
                else:
                    state["staged"][name] = crop_page.base
                state["ia_stale"] = True
                _refresh_filmstrip()
                if crop_page.shown and crop_page.shown[0] == name:
                    crop_page.shown = (name, id(state["staged"].get(name)))
            elif img is not None:
                name = os.path.basename(app.image_paths[0])
                state.setdefault("crop_fmt", {})[name] = app.embedded_format
                _on_staged(name, img)
                # Ce résultat vient du recadrage lui-même : au retour, on
                # garde le cadrage en cours au lieu de repartir de lui.
                if crop_page.shown and crop_page.shown[0] == name:
                    crop_page.shown = (name, id(state["staged"].get(name)))

    def _show_redresser(i):
        name = file_names[i]
        page.run_task(redresser_tab.show, str(folder_path / name),
                      state["staged"].get(name))

    ia_page.staged = state["staged"]
    ia_page.on_staged = _on_staged

    import redresser
    redresser_tab = redresser.RedresserTab(page, _on_staged)
    red_strip = ft.Container(padding=ft.Padding(CONSTANTS.SPACE_MD, 0, 0,
                                                CONSTANTS.SPACE_SM))
    red_side = redresser_tab.view.controls.pop()  # sa colonne droite
    red_tab = _embedded_tab(redresser_tab.view, red_strip, red_side)
    # Recadrage : Recadrage manuel.pyw tel quel (sa propre navigation,
    # ses exports) ; pas de bande de miniatures.
    crop_view = ft.Container(expand=True)
    crop_strip = ft.Container(padding=ft.Padding(CONSTANTS.SPACE_MD, 0, 0,
                                                 CONSTANTS.SPACE_SM))
    crop_side = _side()
    crop_tab = _embedded_tab(crop_view, crop_strip, crop_side)
    crop_page = _TabPage(page, crop_view, width_offset=_RAIL_W,
                         height_offset=_FILMSTRIP_H + 2 * CONSTANTS.SPACE_SM)
    crop_page.panel_w = ia_page.panel_w = _PANEL_W
    crop_page.footer = ft.Container()
    crop_page.shown = None
    crop_page.side, ia_page.side = crop_side, ia_side
    ia_page.footer = ft.Container()

    def _show_crop(i):
        app = getattr(crop_page, "app", None)
        if app:
            name = file_names[i]
            path = str(folder_path / name)
            staged = state["staged"].get(name)
            # Même photo, même image : on garde format, position, zoom…
            # en revenant d'un autre onglet (retour user).
            key = (name, id(staged))
            if crop_page.shown == key:
                return
            crop_page.shown = key
            crop_page.base = staged  # image d'entrée, pour défaire
            if staged is not None:
                # Repartir du résultat IA / Redresser en attente : copie
                # (TIFF, sans perte) sous le même nom dans un dossier temp.
                import tempfile
                tmp = os.path.join(tempfile.gettempdir(), "retouche_crop")
                os.makedirs(tmp, exist_ok=True)
                path = os.path.join(tmp, name)
                staged.save(path, format="TIFF")
            app.embedded_show(path, str(folder_path))

    def _open_crop_tab():
        if crop_page.built:
            _show_crop(state["index"])
            return
        crop_page.built = True
        path = str(Path(__file__).with_name("Recadrage manuel.pyw"))
        loader = importlib.machinery.SourceFileLoader("recadrage_manuel",
                                                      path)
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)

        async def _boot():
            crop_page.app = module.main(crop_page)
            _show_crop(state["index"])
        page.run_task(_boot)

    embedded_tabs = {"ia": ia_tab, "redresser": red_tab,
                     "recadrage": crop_tab}
    embedded_strips = {"ia": ia_strip, "redresser": red_strip,
                       "recadrage": crop_strip}
    redresser_tab.panel.width = _PANEL_W
    embedded_footers = {"ia": ia_page.footer,
                        "redresser": redresser_tab.footer,
                        "recadrage": crop_page.footer}

    def _resize_redresser(e=None):
        pw = int(getattr(e, "width", None) or page.width or 1400)
        ph = int(getattr(e, "height", None) or page.height or 900)
        redresser_tab.resize(
            pw - _RAIL_W - _PANEL_W - 3 * _ROW_SPACING
            - CONSTANTS.SPACE_LG - CONSTANTS.SPACE_MD,
            ph - _FILMSTRIP_H - 4 * CONSTANTS.SPACE_SM - CONSTANTS.SPACE_MD)

    def _ia_file_shown(name):
        if name in file_names and file_names.index(name) != state["index"]:
            state["index"] = file_names.index(name)
            _refresh_filmstrip()
    ia_page.on_file_shown = _ia_file_shown

    def _open_ia_tab():
        name = file_names[state["index"]]
        if not ia_page.built:
            ia_page.built = True
            ia_page.start_file = name
            import retouche_ia  # lourd : importé à la 1re ouverture
            page.run_task(retouche_ia.main, ia_page)
        elif ia_page.show_file:
            ia_page.show_file(name, force=state.pop("ia_stale", False))

    _retouche_resize = page.on_resize

    def _on_resize(e):
        _retouche_resize(e)
        if ia_page.built and ia_page.on_resized:
            ia_page.on_resized(ia_page.resize_event(e))
        _resize_redresser(e)
        if crop_page.built and crop_page.on_resize:
            crop_page.on_resize(crop_page.resize_event(e))
    page.on_resize = _on_resize

    page.add(
        ft.Row([retouche_view, ia_tab, red_tab, crop_tab, rail], expand=True,
               spacing=_ROW_SPACING,
               vertical_alignment=ft.CrossAxisAlignment.STRETCH)
    )

    async def _startup():
        # page.window.maximized est appliqué de façon asynchrone par
        # Flutter : lire page.width tout de suite après renvoie encore la
        # taille de fenêtre par défaut (~800px), ce qui sous-dimensionnait
        # l'aperçu (retour user). On attend que la largeur bouge (comme
        # retouche_ia.py) avant le premier calcul.
        pre_w = page.window.width or 0
        page.window.maximized = True
        page.update()
        for _ in range(40):
            await asyncio.sleep(0.1)
            if (page.window.width or 0) != pre_w:
                break
        await asyncio.sleep(0.2)
        _apply_preview_size()
        _resize_redresser()
        load_representative(0)
        threading.Thread(target=_load_thumbs, daemon=True).start()
        if os.environ.get("START_TAB") in rail_buttons:
            _show_pane(os.environ["START_TAB"])
        # Dossier protégé : prévenir avant de retoucher, pas à la fin.
        try:
            # Pas tempfile : sous Windows il réessaie sans fin si refusé.
            probe = folder_path / f".essai_{os.getpid()}"
            probe.touch()
            probe.unlink()
        except OSError as exc:
            await toasts.show(f"[ERREUR] Dossier {_why(exc)}", RED)

    page.run_task(_startup)

    # Fermeture avec des retouches non validées : confirmation.
    def _on_window_event(e):
        if e.type != ft.WindowEventType.CLOSE:
            return
        _stage_ia()
        _store_photo()
        if state.get("batch") or not any(map(_is_edited, file_names)):
            page.run_task(page.window.destroy)
            return
        ui_helpers.confirm_dialog(
            page, "Quitter sans valider ?",
            lambda: page.run_task(page.window.destroy),
            {"white": WHITE}, confirm_label="Quitter", confirm_color=RED,
            message="Les retouches en attente seront perdues.")

    page.window.prevent_close = True
    page.window.on_event = _on_window_event


#############################################################
#                ONGLET IA (retouche_ia.py)                  #
#############################################################
class _WindowProxy:
    """Fenêtre vue par l'onglet IA : lectures transmises, réglages
    (maximisation, barre de titre…) et fermeture ignorés — la fenêtre
    appartient à Retouche photo."""

    def __init__(self, window):
        object.__setattr__(self, "_window", window)

    def __getattr__(self, name):
        return getattr(self._window, name)

    def __setattr__(self, name, value):
        pass

    async def close(self):
        pass

    async def destroy(self):
        pass


class _TabPage:
    """Page vue par un outil intégré en onglet : page.add() remplit le
    conteneur de l'onglet, thème/titre/gestionnaires sont gardés ici
    (l'hôte relaie clavier et redimensionnement), le reste est transmis
    à la vraie page."""

    def __init__(self, page, container, width_offset=0, height_offset=0):
        d = self.__dict__
        d.update(_page=page, _container=container, embedded=True,
                 built=False, start_file=None, show_file=None,
                 on_keyboard_event=None, on_resized=None, on_resize=None,
                 _width_offset=width_offset,
                 _height_offset=height_offset, on_file_shown=None,
                 staged={}, on_staged=None, stage_current=None,
                 window=_WindowProxy(page.window))

    def __getattr__(self, name):
        return getattr(self._page, name)

    def __setattr__(self, name, value):
        self.__dict__[name] = value

    def add(self, *controls):
        self._container.content = (controls[0] if len(controls) == 1
                                   else ft.Column(list(controls),
                                                  expand=True))
        self._page.update()

    @property
    def width(self):
        return (self._page.width or 0) - self._width_offset

    @property
    def height(self):
        return (self._page.height or 0) - self._height_offset

    def resize_event(self, e):
        return types.SimpleNamespace(
            width=(getattr(e, "width", None) or self._page.width or 0)
            - self._width_offset,
            height=(getattr(e, "height", None) or self._page.height or 0)
            - self._height_offset)


if __name__ == "__main__":
    if sys.platform == "win32":
        # Bruit asyncio Windows à la fermeture (repris de l'ex-Augmentation
        # IA).
        from asyncio.proactor_events import _ProactorBasePipeTransport
        _orig_ccl = _ProactorBasePipeTransport._call_connection_lost

        def _patched_ccl(self, exc):
            try:
                _orig_ccl(self, exc)
            except (ConnectionResetError, OSError):
                pass

        _ProactorBasePipeTransport._call_connection_lost = _patched_ccl
    ft.run(main)
