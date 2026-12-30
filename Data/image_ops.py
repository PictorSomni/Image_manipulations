# -*- coding: utf-8 -*-
"""
image_ops.py — Traitement d'image pur (recadrage, couleur, planches).

Aucune dépendance à Flet ni à un état de session : chaque fonction reçoit
ses paramètres explicitement et retourne une nouvelle `PIL.Image.Image`.
Module partagé par `Hub.pyw` (tiroirs de la visionneuse), par
`Data/Recadrage manuel.pyw`, et par `Data/Retouche photo.pyw` (débruitage,
virage, copyright, netteté, grain pellicule — les anciens scripts autonomes
correspondants ont été retirés, remplacés par cet outil unique) — qui
l'importent au lieu de dupliquer leur propre logique de traitement.

Toutes les fonctions ci-dessous sont des extractions fidèles de
`Data/Recadrage manuel.pyw` (classe `PhotoCropper`) : mêmes formules, mêmes
noms, `self.xxx` remplacés par des paramètres explicites.
"""


import colorsys
import functools
import hashlib
import io
import math
import os
import importlib.util
import threading
import time
import sys
import weakref
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
from PIL import (Image, ImageCms, ImageDraw, ImageEnhance, ImageFilter,
                  ImageFont, ImageOps)
from PIL.ExifTags import TAGS

# Scans et panoramas de plus de ~179 Mpx (ex. 17000×11000, retour user)
# levaient DecompressionBombError : fichiers locaux de confiance.
Image.MAX_IMAGE_PIXELS = None

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import CONSTANTS

DPI = CONSTANTS.DPI

# Profil sRGB pré-construit (réutilisé pour chaque export).
_SRGB_PROFILE = ImageCms.createProfile("sRGB")
_SRGB_ICC = ImageCms.ImageCmsProfile(_SRGB_PROFILE).tobytes()


def mm_to_pixels(mm, dpi=DPI):
    """Convertit une dimension en millimètres en nombre de pixels entiers."""
    return int(mm / 25.4 * dpi)


# Transformations ICC -> sRGB mises en cache : buildTransform est coûteux
# (parsing du profil + LUT LittleCMS) et le même profil source revient pour
# toutes les photos d'une même série (ex. Display P3 sur tout un reportage
# iPhone). Clé = (hash du profil, mode de l'image source).
_srgb_transform_cache: dict = {}


def convert_to_srgb(source_image: Image.Image,
                     icc_profile: bytes | None) -> Image.Image:
    """Convertit une image PIL vers l'espace colorimétrique sRGB.

    Intent RELATIVE_COLORIMETRIC + compensation du point noir : c'est ce
    qu'appliquent Aperçu (macOS) et Photos (Windows) — l'aperçu doit
    coïncider avec eux, PERCEPTUAL donnait un rendu légèrement différent
    sur les profils à LUT (ex. FOGRA39). Les JPEG CMJN (profil imprimerie
    embarqué) sont convertis via leur profil AVANT tout convert("RGB") :
    la conversion naïve de PIL sursaturait fortement ces fichiers.
    """
    if not icc_profile:
        # Sans profil embarqué : sRGB par convention, sauf CMJN où PIL
        # fait une conversion naïve (mieux que rien, aucun profil dispo).
        if source_image.mode == "CMYK":
            return source_image.convert("RGB")
        return source_image
    try:
        cache_key = (hash(icc_profile), source_image.mode)
        transform = _srgb_transform_cache.get(cache_key)
        if transform is None:
            src_profile = ImageCms.ImageCmsProfile(io.BytesIO(icc_profile))
            description = ""
            try:
                description = ImageCms.getProfileDescription(src_profile)
            except Exception:
                pass
            if ("srgb" in description.lower()
                    and source_image.mode in ("RGB", "RGBA")):
                # Déjà en sRGB : aucune conversion nécessaire. False (et pas
                # None) en cache : mémorise le « rien à faire ».
                _srgb_transform_cache[cache_key] = False
                return source_image
            src_mode = ("CMYK" if source_image.mode == "CMYK"
                        else "RGB")
            transform = ImageCms.buildTransform(
                src_profile, _SRGB_PROFILE, src_mode, "RGB",
                renderingIntent=ImageCms.Intent.RELATIVE_COLORIMETRIC,
                flags=ImageCms.Flags.BLACKPOINTCOMPENSATION,
            )
            _srgb_transform_cache[cache_key] = transform
        if transform is False:
            return source_image
        if source_image.mode == "CMYK":
            return ImageCms.applyTransform(source_image, transform)
        return ImageCms.applyTransform(
            source_image.convert("RGB"), transform)
    except Exception:
        if source_image.mode == "CMYK":
            return source_image.convert("RGB")
        return source_image


RAW_EXTENSIONS = (".DNG", ".CR2", ".CR3", ".NEF", ".ARW", ".RAF",
                  ".ORF", ".RW2", ".PEF", ".SRW")
_pil_open = Image.open


@functools.lru_cache(maxsize=2)
def _decode_raw(path, _mtime):
    import rawpy
    with rawpy.imread(path) as r:
        # Sans auto-bright : sinon une photo de brume (claire) est
        # étirée jusqu'au blanc, brûlée.
        rgb = r.postprocess(use_camera_wb=True, no_auto_bright=True,
                            output_bps=8)
    return Image.fromarray(rgb)


def _open_any(fp, *args, **kwargs):
    """Image.open qui comprend aussi les RAW (via rawpy)."""
    if isinstance(fp, (str, Path)) and \
            Path(fp).suffix.upper() in RAW_EXTENSIONS:
        path = str(fp)
        return _decode_raw(path, os.path.getmtime(path)).copy()
    return _pil_open(fp, *args, **kwargs)


Image.open = _open_any


def open_srgb(path) -> Image.Image:
    """Ouvre une image, corrige l'orientation EXIF puis convertit en RGB
    sRGB managé via son profil ICC embarqué (ex. profil scanner non-sRGB) —
    sinon un ``.convert("RGB")`` nu réinterprète les valeurs brutes comme si
    elles étaient déjà sRGB, ce qui assombrit/dénature le rendu à
    l'impression (retour user sur Virage.py).

    La rotation EXIF est appliquée AVANT la conversion ICC : cette dernière
    (ImageCms.applyTransform) reconstruit une nouvelle image sans le dict
    ``.info``/exif d'origine, donc un ``exif_transpose`` fait après coup ne
    verrait plus l'orientation. Un ``exif_transpose`` redondant en aval
    (scripts qui l'appelaient déjà) reste sans danger : plus de tag = no-op.

    À utiliser en entrée de tout script qui peut tourner sur un scan/photo
    brut ; combiner avec ``_SRGB_ICC`` en ``icc_profile=`` à l'enregistrement
    pour que le fichier de sortie reste correctement tagué."""
    with Image.open(path) as raw_image:
        source_image = ImageOps.exif_transpose(raw_image)
        out = convert_to_srgb(
            source_image, source_image.info.get("icc_profile")
        ).convert("RGB")
        # Focale équivalent 24x36 (Brume : perspective du brouillard).
        try:
            f35 = raw_image.getexif().get_ifd(0x8769).get(0xA405)
            if f35:
                out.info["f35"] = float(f35)
        except Exception:
            pass
        return out


# ================================================================ #
#          COMPENSATION D'AFFICHAGE (écran large gamut)            #
# ================================================================ #
# Flutter (donc Flet) n'applique AUCUNE gestion des couleurs : les pixels
# sRGB de nos aperçus partent bruts vers l'écran. Sur un moniteur large
# gamut (ex. EIZO ColorEdge ~Adobe RGB, dalles P3 des MacBook), ils sont
# étirés sur tout le gamut du panneau -> aperçus nettement plus saturés
# que dans Aperçu/Photos, qui convertissent eux-mêmes vers le profil de
# l'écran (retour user). On compense donc côté Python : les pixels des
# APERÇUS (jamais des fichiers exportés) sont réencodés de sRGB vers le
# profil de l'écran juste avant l'affichage — affichés bruts par Flutter,
# ils redonnent la couleur voulue. Sur un écran sRGB, la transformation
# est une quasi-identité et est simplement désactivée.
#
# Désactivable via la variable d'environnement DISPLAY_COLOR_COMPENSATION=0
# (ou un chemin de profil imposé via DISPLAY_ICC_PROFILE).

_display_transform_cache: dict = {"built": False, "transform": None}


def _windows_display_profile_path():
    """Profil ICC associé à l'écran sous Windows, associations par
    utilisateur comprises — GetICMProfileW (et donc
    ImageCms.get_display_profile) les ignore et retombe sur sRGB."""
    import winreg

    color_dir = os.path.join(
        os.environ.get("SystemRoot", r"C:\Windows"),
        "System32", "spool", "drivers", "color")

    def _profiles_from(root):
        found = []
        base = (r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"
                r"\ICM\ProfileAssociations\Display")
        try:
            with winreg.OpenKey(root, base) as display_key:
                for i in range(winreg.QueryInfoKey(display_key)[0]):
                    device_class = winreg.EnumKey(display_key, i)
                    with winreg.OpenKey(display_key, device_class) as cls_key:
                        for j in range(winreg.QueryInfoKey(cls_key)[0]):
                            monitor = winreg.EnumKey(cls_key, j)
                            with winreg.OpenKey(cls_key, monitor) as mon_key:
                                try:
                                    value, _t = winreg.QueryValueEx(
                                        mon_key, "ICMProfile")
                                except OSError:
                                    continue
                                names = (value if isinstance(value, list)
                                         else [value])
                                # REG_MULTI_SZ : le profil par défaut est
                                # le DERNIER de la liste.
                                for name in reversed(names):
                                    if name:
                                        found.append(name)
                                        break
        except OSError:
            pass
        return found

    candidates = (_profiles_from(winreg.HKEY_CURRENT_USER)
                  or _profiles_from(winreg.HKEY_LOCAL_MACHINE))
    for name in candidates:
        path = name if os.path.isabs(name) else os.path.join(color_dir, name)
        if os.path.isfile(path):
            return path
    return None


def _macos_display_profile_path():
    """Profil de l'écran généré par ColorSync (un .icc par écran connecté,
    régénéré par macOS) — le plus récemment modifié correspond à l'écran
    branché en dernier."""
    displays_dir = os.path.expanduser("~/Library/ColorSync/Profiles/Displays")
    try:
        profiles = [os.path.join(displays_dir, f)
                    for f in os.listdir(displays_dir)
                    if f.lower().endswith((".icc", ".icm"))]
        if profiles:
            return max(profiles, key=os.path.getmtime)
    except OSError:
        pass
    return None


def get_display_transform():
    """Transformation ImageCms sRGB -> profil de l'écran, ou None si
    inutile (écran sRGB, profil introuvable, compensation désactivée).
    Construite une seule fois par session."""
    if _display_transform_cache["built"]:
        return _display_transform_cache["transform"]
    _display_transform_cache["built"] = True
    _display_transform_cache["transform"] = None
    if os.environ.get("DISPLAY_COLOR_COMPENSATION", "1") == "0":
        return None
    try:
        profile_path = os.environ.get("DISPLAY_ICC_PROFILE") or None
        if profile_path is None:
            import platform as _platform
            system = _platform.system()
            if system == "Windows":
                profile_path = _windows_display_profile_path()
            elif system == "Darwin":
                profile_path = _macos_display_profile_path()
        if not profile_path or not os.path.isfile(profile_path):
            return None
        display_profile = ImageCms.ImageCmsProfile(profile_path)
        try:
            description = ImageCms.getProfileDescription(display_profile)
        except Exception:
            description = ""
        if "srgb" in description.lower():
            return None   # écran sRGB : rien à compenser
        _display_transform_cache["transform"] = ImageCms.buildTransform(
            _SRGB_PROFILE, display_profile, "RGB", "RGB",
            renderingIntent=ImageCms.Intent.RELATIVE_COLORIMETRIC,
            flags=ImageCms.Flags.BLACKPOINTCOMPENSATION,
        )
    except Exception:
        _display_transform_cache["transform"] = None
    return _display_transform_cache["transform"]


def compensate_for_display(image: Image.Image) -> Image.Image:
    """Réencode une image sRGB dans l'espace du moniteur pour l'AFFICHAGE
    (aperçus Flet uniquement — ne jamais appliquer à un fichier exporté)."""
    transform = get_display_transform()
    if transform is None:
        return image
    try:
        return ImageCms.applyTransform(image.convert("RGB"), transform)
    except Exception:
        return image


def compensate_jpeg_bytes(jpeg_bytes: bytes, quality: int = 90) -> bytes:
    """Applique `compensate_for_display` à des bytes JPEG déjà encodés
    (miniatures en cache, visionneuse). Retourne les bytes d'origine si
    aucune compensation n'est nécessaire."""
    if get_display_transform() is None:
        return jpeg_bytes
    try:
        with Image.open(io.BytesIO(jpeg_bytes)) as img:
            corrected = compensate_for_display(img)
            buffer = io.BytesIO()
            corrected.save(buffer, format="JPEG", quality=quality)
            return buffer.getvalue()
    except Exception:
        return jpeg_bytes


def erosion_radius(size_min: int, pct: float) -> int:
    """Rayon signé (px) d'un réglage d'érosion en % du petit côté :
    positif = rétrécir, négatif = élargir, 0 = rien."""
    if not pct:
        return 0
    r = max(1, round(size_min * abs(pct) / 100))
    return r if pct > 0 else -r


def erode_alpha(source_image: Image.Image, radius: int) -> Image.Image:
    """Érode le canal alpha d'une image RGBA d'environ ``radius`` pixels ;
    un rayon négatif l'élargit (dilatation)."""
    if source_image.mode != "RGBA" or not radius:
        return source_image
    r, g, b, alpha_channel = source_image.split()
    k = 2 * abs(radius) + 1
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    arr = np.asarray(alpha_channel)
    arr = (cv2.erode(arr, kernel) if radius > 0
           else cv2.dilate(arr, kernel))
    alpha_channel = Image.fromarray(arr, mode="L")
    return Image.merge("RGBA", (r, g, b, alpha_channel))


def feather_alpha(source_image: Image.Image, radius: int) -> Image.Image:
    """Adoucit (flou gaussien) le canal alpha d'une image RGBA d'environ
    ``radius`` pixels — lisse un contour en escalier (ex. flood fill à
    résolution réduite) sans changer la taille de la zone détourée,
    contrairement à `erode_alpha` qui la rétrécit."""
    if source_image.mode != "RGBA" or radius <= 0:
        return source_image
    r, g, b, alpha_channel = source_image.split()
    alpha_channel = alpha_channel.filter(ImageFilter.GaussianBlur(radius))
    return Image.merge("RGBA", (r, g, b, alpha_channel))


def refine_alpha(source_image: Image.Image, erosion_pct: float = 0.0,
                 feather_pct: float = 0.0) -> Image.Image:
    """Érosion signée puis adoucissement du canal alpha d'une image RGBA,
    les deux réglages en % du petit côté de l'image (``erosion_pct``
    négatif = élargir le masque). Renvoie l'image telle quelle si aucun
    réglage n'est actif."""
    if source_image.mode != "RGBA":
        return source_image
    size_min = min(source_image.size)
    if erosion_pct:
        source_image = erode_alpha(source_image,
                                   erosion_radius(size_min, erosion_pct))
    if feather_pct > 0:
        source_image = feather_alpha(
            source_image, max(1, round(size_min * feather_pct / 100)))
    return source_image


# ================================================================ #
#                    GÉOMÉTRIE DU RECADRAGE                        #
# ================================================================ #

@dataclass
class CropView:
    """État géométrique minimal nécessaire au calcul d'un recadrage.

    Reprend les attributs utilisés par `PhotoCropper` (Recadrage manuel.pyw)
    pour `_get_transformed_bounds`/`_clamp_offsets`/`_compute_crop_with_canvas` :
    canevas écran, échelle de base (couverture), pan utilisateur, zoom,
    rotation fine et dimensions de l'image source.
    """
    canvas_w: float
    canvas_h: float
    base_scale: float
    offset_x: float
    offset_y: float
    scale: float
    rotation: float           # degrés
    original_width: int
    original_height: int
    display_w: float          # ~ original_width * base_scale (cf. load_image)
    display_h: float          # ~ original_height * base_scale


def get_transformed_bounds(view: CropView) -> tuple[float, float]:
    """Boîte englobante de l'image après scale + rotation (repère écran)."""
    scaled_image_width = view.display_w * view.scale
    scaled_image_height = view.display_h * view.scale
    rotation_radians = math.radians(view.rotation)
    cos_angle = abs(math.cos(rotation_radians))
    sin_angle = abs(math.sin(rotation_radians))
    bounding_width = (scaled_image_width * cos_angle
                       + scaled_image_height * sin_angle)
    bounding_height = (scaled_image_width * sin_angle
                        + scaled_image_height * cos_angle)
    return bounding_width, bounding_height


def clamp_offsets(view: CropView, is_fit_in: bool = False) -> CropView:
    """Retourne une nouvelle `CropView` avec scale/offsets contraints pour
    qu'aucune bordure de l'image n'apparaisse à l'intérieur du canevas.

    Même algorithme que `PhotoCropper._clamp_offsets` : zoom minimal
    dépendant de la rotation (mode crop uniquement), puis clamp des offsets
    dans le repère local (tourné) de l'image.
    """
    scale = view.scale
    if (not is_fit_in and view.original_width > 4
            and view.original_height > 4):
        border_safety_factor = (
            1.0 + 2.0 / min(view.original_width, view.original_height)
        )
        base_effective_w = (view.base_scale * view.original_width
                             * border_safety_factor)
        base_effective_h = (view.base_scale * view.original_height
                             * border_safety_factor)
        rotation_radians = math.radians(view.rotation)
        cos_angle = abs(math.cos(rotation_radians))
        sin_angle = abs(math.sin(rotation_radians))
        required_width = view.canvas_w * cos_angle + view.canvas_h * sin_angle
        required_height = view.canvas_w * sin_angle + view.canvas_h * cos_angle
        min_scale_for_rotation = max(
            required_width / max(base_effective_w, 1e-6),
            required_height / max(base_effective_h, 1e-6),
            1.0,
        )
        scale = max(scale, min_scale_for_rotation)

    border_safety_factor = (
        1.0 + 2.0 / min(view.original_width, view.original_height)
        if (view.original_width > 4 and view.original_height > 4)
        else 1.0
    )
    effective_width = (view.base_scale * view.original_width * scale
                        * border_safety_factor)
    effective_height = (view.base_scale * view.original_height * scale
                         * border_safety_factor)

    rotation_radians = math.radians(view.rotation)
    cos_rotation = math.cos(rotation_radians)
    sin_rotation = math.sin(rotation_radians)

    half_canvas_width = view.canvas_w / 2.0
    half_canvas_height = view.canvas_h / 2.0
    half_image_width = effective_width / 2.0
    half_image_height = effective_height / 2.0

    projected_half_canvas_x = (abs(cos_rotation) * half_canvas_width
                                + abs(sin_rotation) * half_canvas_height)
    projected_half_canvas_y = (abs(sin_rotation) * half_canvas_width
                                + abs(cos_rotation) * half_canvas_height)

    max_local_offset_x = half_image_width - projected_half_canvas_x
    max_local_offset_y = half_image_height - projected_half_canvas_y

    local_offset_x = (cos_rotation * view.offset_x
                       + sin_rotation * view.offset_y)
    local_offset_y = (-sin_rotation * view.offset_x
                       + cos_rotation * view.offset_y)

    if max_local_offset_x <= 0.0:
        local_offset_x = 0.0
    else:
        local_offset_x = min(max_local_offset_x,
                              max(-max_local_offset_x, local_offset_x))

    if max_local_offset_y <= 0.0:
        local_offset_y = 0.0
    else:
        local_offset_y = min(max_local_offset_y,
                              max(-max_local_offset_y, local_offset_y))

    offset_x = cos_rotation * local_offset_x - sin_rotation * local_offset_y
    offset_y = sin_rotation * local_offset_x + cos_rotation * local_offset_y

    return CropView(
        canvas_w=view.canvas_w, canvas_h=view.canvas_h,
        base_scale=view.base_scale, offset_x=offset_x, offset_y=offset_y,
        scale=scale, rotation=view.rotation,
        original_width=view.original_width,
        original_height=view.original_height,
        display_w=view.display_w, display_h=view.display_h,
    )


def compute_crop_with_canvas(image: Image.Image, target_w_px: int,
                              target_h_px: int, view: CropView, *,
                              is_bw: bool = False,
                              rembg_erosion_pct: float = 0.0,
                              rembg_feather_pct: float = 0.0,
                              rembg_bg_mode: int = 0,
                              rembg_original: Image.Image | None = None
                              ) -> Image.Image:
    """Noyau du recadrage : matrice affine (rotation+scale+pan) appliquée à
    `image`, puis composition de fond (si RGBA post-rembg) et N&B.

    Reprend `PhotoCropper._compute_crop_with_canvas` : `view.scale`
    remplace `scale_override or self.scale`.
    """
    rotation_radians = math.radians(view.rotation)
    cos_rotation = math.cos(rotation_radians)
    sin_rotation = math.sin(rotation_radians)

    total_scale_factor = view.base_scale * view.scale
    if total_scale_factor <= 0:
        total_scale_factor = 1e-6

    if view.original_width > 4 and view.original_height > 4:
        total_scale_factor *= 1.0 + 2.0 / min(view.original_width,
                                               view.original_height)

    canvas_center_x = view.canvas_w / 2 + view.offset_x
    canvas_center_y = view.canvas_h / 2 + view.offset_y
    image_center_x = view.original_width / 2
    image_center_y = view.original_height / 2

    scaled_rotated_image_center_x = total_scale_factor * (
        cos_rotation * image_center_x - sin_rotation * image_center_y)
    scaled_rotated_image_center_y = total_scale_factor * (
        sin_rotation * image_center_x + cos_rotation * image_center_y)
    canvas_translation_x = canvas_center_x - scaled_rotated_image_center_x
    canvas_translation_y = canvas_center_y - scaled_rotated_image_center_y

    canvas_to_output_scale_x = view.canvas_w / target_w_px
    canvas_to_output_scale_y = view.canvas_h / target_h_px

    inverse_total_scale = 1.0 / total_scale_factor

    affine_m11 = inverse_total_scale * cos_rotation * canvas_to_output_scale_x
    affine_m12 = inverse_total_scale * sin_rotation * canvas_to_output_scale_y
    affine_m21 = inverse_total_scale * -sin_rotation * canvas_to_output_scale_x
    affine_m22 = inverse_total_scale * cos_rotation * canvas_to_output_scale_y

    inverse_translation_x = inverse_total_scale * (
        cos_rotation * canvas_translation_x
        + sin_rotation * canvas_translation_y)
    inverse_translation_y = inverse_total_scale * (
        -sin_rotation * canvas_translation_x
        + cos_rotation * canvas_translation_y)
    affine_offset_x = -inverse_translation_x
    affine_offset_y = -inverse_translation_y

    affine_coeffs = (affine_m11, affine_m12, affine_offset_x,
                      affine_m21, affine_m22, affine_offset_y)

    # Image.transform(AFFINE) ne supporte que NEAREST/BILINEAR/BICUBIC
    # (LANCZOS lève ValueError) — contrairement à .resize().
    output_image = image.transform(
        (target_w_px, target_h_px), Image.Transform.AFFINE, affine_coeffs,
        resample=Image.Resampling.BICUBIC, fillcolor=(255, 255, 255, 0),
    )

    if output_image.mode == "RGBA":
        output_image = refine_alpha(output_image, rembg_erosion_pct,
                                    rembg_feather_pct)
        if rembg_bg_mode == 0:
            background_layer = Image.new("RGBA", output_image.size,
                                          (255, 255, 255, 255))
        elif rembg_bg_mode == 1:
            background_layer = Image.new("RGBA", output_image.size,
                                          (230, 230, 230, 255))
        else:
            if rembg_original is not None:
                original_crop = rembg_original.convert("RGB").transform(
                    (target_w_px, target_h_px), Image.Transform.AFFINE,
                    affine_coeffs, resample=Image.Resampling.BICUBIC,
                    fillcolor=(255, 255, 255),
                )
                blurred_background = original_crop.filter(
                    ImageFilter.GaussianBlur(radius=64))
            else:
                white_background = Image.new("RGBA", output_image.size,
                                              (255, 255, 255, 255))
                blurred_background = Image.alpha_composite(
                    white_background, output_image
                ).convert("RGB").filter(ImageFilter.GaussianBlur(radius=64))
            background_layer = blurred_background.convert("RGBA")
        subject_mask = output_image.getchannel("A")
        output_image = Image.alpha_composite(
            background_layer, output_image).convert("RGB")
        output_image.info["rembg_alpha"] = subject_mask
    else:
        output_image = output_image.convert("RGB")

    if is_bw:
        output_image = output_image.convert("L").convert("RGB")

    return output_image


def compute_crop_for_format(image: Image.Image, fmt_w_mm: float,
                             fmt_h_mm: float, is_portrait: bool,
                             view: CropView, *, is_bw: bool = False,
                             rembg_erosion_pct: float = 0.0,
                             rembg_feather_pct: float = 0.0,
                             rembg_bg_mode: int = 0,
                             rembg_original: Image.Image | None = None,
                             dpi: int = DPI) -> Image.Image:
    """Recadrage pour un format donné, centré sur le même point de vue que
    le canevas principal (canevas virtuel au ratio du format cible).

    `dpi` peut être réduit (ex. aperçu live d'un tiroir) pour accélérer le
    rendu ; l'export final doit utiliser le `DPI` d'impression (300).
    """
    if is_portrait:
        target_w_px = mm_to_pixels(fmt_w_mm, dpi)
        target_h_px = mm_to_pixels(fmt_h_mm, dpi)
    else:
        target_w_px = mm_to_pixels(fmt_h_mm, dpi)
        target_h_px = mm_to_pixels(fmt_w_mm, dpi)

    target_aspect_ratio = target_w_px / target_h_px
    available_width = view.canvas_w
    available_height = view.canvas_h
    if available_width / available_height > target_aspect_ratio:
        virtual_canvas_height = available_height
        virtual_canvas_width = available_height * target_aspect_ratio
    else:
        virtual_canvas_width = available_width
        virtual_canvas_height = available_width / target_aspect_ratio

    virtual_base_scale = max(virtual_canvas_width / view.original_width,
                              virtual_canvas_height / view.original_height)

    if view.base_scale > 0:
        image_space_offset_x = view.offset_x / (view.base_scale * view.scale)
        image_space_offset_y = view.offset_y / (view.base_scale * view.scale)
    else:
        image_space_offset_x = image_space_offset_y = 0.0
    virtual_offset_x = image_space_offset_x * virtual_base_scale * view.scale
    virtual_offset_y = image_space_offset_y * virtual_base_scale * view.scale

    virtual_view = CropView(
        canvas_w=virtual_canvas_width, canvas_h=virtual_canvas_height,
        base_scale=virtual_base_scale, offset_x=virtual_offset_x,
        offset_y=virtual_offset_y, scale=view.scale, rotation=view.rotation,
        original_width=view.original_width,
        original_height=view.original_height,
        display_w=view.display_w, display_h=view.display_h,
    )
    return compute_crop_with_canvas(
        image, target_w_px, target_h_px, virtual_view, is_bw=is_bw,
        rembg_erosion_pct=rembg_erosion_pct, rembg_feather_pct=rembg_feather_pct,
        rembg_bg_mode=rembg_bg_mode, rembg_original=rembg_original,
    )


def compute_fit_in(image: Image.Image, target_w_px: int, target_h_px: int,
                    original_width: int, original_height: int, *,
                    is_bw: bool = False, rembg_erosion_pct: float = 0.0,
                    rembg_feather_pct: float = 0.0,
                    rembg_bg_mode: int = 0,
                    rembg_original: Image.Image | None = None
                    ) -> Image.Image:
    """Image entière redimensionnée pour tenir dans le format cible (bords
    blancs), rotation ignorée. Reprend `PhotoCropper._compute_fit_in`."""
    source_image = image
    if source_image.mode == "RGBA":
        source_image = refine_alpha(source_image, rembg_erosion_pct,
                                    rembg_feather_pct)
        if rembg_bg_mode == 0:
            background_layer = Image.new("RGBA", source_image.size,
                                          (255, 255, 255, 255))
        elif rembg_bg_mode == 1:
            background_layer = Image.new("RGBA", source_image.size,
                                          (230, 230, 230, 255))
        else:
            if rembg_original is not None:
                blurred_background = rembg_original.convert("RGB").filter(
                    ImageFilter.GaussianBlur(radius=64))
            else:
                white_background = Image.new("RGBA", source_image.size,
                                              (255, 255, 255, 255))
                blurred_background = Image.alpha_composite(
                    white_background, source_image
                ).convert("RGB").filter(ImageFilter.GaussianBlur(radius=64))
            background_layer = blurred_background.convert("RGBA")
        subject_mask = source_image.getchannel("A")
        source_image = Image.alpha_composite(
            background_layer, source_image).convert("RGB")
    else:
        subject_mask = None
        source_image = source_image.convert("RGB")

    fit_scale_factor = min(target_w_px / original_width,
                            target_h_px / original_height)
    resized_width = max(1, int(round(original_width * fit_scale_factor)))
    resized_height = max(1, int(round(original_height * fit_scale_factor)))
    resized_image = source_image.resize((resized_width, resized_height),
                                         Image.Resampling.BICUBIC)
    output_canvas = Image.new("RGB", (target_w_px, target_h_px), "white")
    paste_offset_x = (target_w_px - resized_width) // 2
    paste_offset_y = (target_h_px - resized_height) // 2
    output_canvas.paste(resized_image, (paste_offset_x, paste_offset_y))
    if subject_mask is not None:
        mask_canvas = Image.new("L", (target_w_px, target_h_px), 0)
        mask_canvas.paste(subject_mask.resize(
            (resized_width, resized_height), Image.Resampling.BICUBIC),
            (paste_offset_x, paste_offset_y))
        output_canvas.info["rembg_alpha"] = mask_canvas
    if is_bw:
        output_canvas = output_canvas.convert("L").convert("RGB")
    return output_canvas


def keep_background(adjusted: Image.Image,
                    before: Image.Image) -> Image.Image:
    """Remet le fond de remplacement d'un détourage tel qu'il était
    avant les réglages : seul le sujet est retouché."""
    mask = before.info.get("rembg_alpha")
    if mask is None or mask.size != adjusted.size:
        return adjusted
    return Image.composite(adjusted.convert("RGB"), before.convert("RGB"),
                           mask)


# ================================================================ #
#                    RÉGLAGES COULEUR                               #
# ================================================================ #

def apply_adjustments(input_image: Image.Image, *, exposure: float = 0,
                       contrast: float = 0, saturation: float = 0,
                       hue: float = 0, white_balance: float = 0,
                       vibrance: float = 0) -> Image.Image:
    """Exposition → contraste → saturation → vibrance → teinte → balance
    des blancs.
    Reprend `PhotoCropper._apply_adjustments`."""
    working_image = input_image.convert("RGB")
    if exposure != 0:
        offset = int(exposure * 0.5)
        lab = working_image.convert("LAB")
        l_ch, a_ch, b_ch = lab.split()
        lut = np.clip(np.arange(256) + offset, 0, 255).astype(np.uint8).tolist()
        working_image = Image.merge("LAB", (l_ch.point(lut), a_ch, b_ch)
                                     ).convert("RGB")
    if contrast != 0:
        working_image = ImageEnhance.Contrast(working_image).enhance(
            1.0 + contrast / 100.0)
    if saturation != 0:
        working_image = ImageEnhance.Color(working_image).enhance(
            max(0.0, 1.0 + saturation / 100.0))
    if vibrance != 0:
        working_image = apply_vibrance(working_image, vibrance)
    if hue != 0:
        working_image = apply_hue(working_image, hue)
    if white_balance != 0:
        working_image = apply_white_balance(working_image, white_balance)
    return working_image


def apply_shadows(input_image: Image.Image, value: float) -> Image.Image:
    """value : -100…+100. Positif = éclaircit les ombres."""
    if value == 0:
        return input_image
    strength_factor = value / 100.0
    value_range = np.arange(256, dtype=np.float32)
    normalized_value = value_range / 192.0
    shadow_weight = np.where(normalized_value <= 1.0,
                              np.sin(np.pi * normalized_value), 0.0)
    shadow_amplitude = 60
    lookup_table = np.clip(
        value_range + strength_factor * shadow_amplitude * shadow_weight,
        0, 255).astype(np.uint8)
    image_array = np.array(input_image.convert("RGB"), dtype=np.uint8)
    return Image.fromarray(lookup_table[image_array], "RGB")


def apply_highlights(input_image: Image.Image, value: float) -> Image.Image:
    """value : -100…+100. Positif = éclaircit les hautes lumières."""
    if value == 0:
        return input_image
    strength_factor = value / 100.0
    value_range = np.arange(256, dtype=np.float32)
    normalized_value = (value_range - 64.0) / 192.0
    highlight_weight = np.where(
        (normalized_value >= 0.0) & (normalized_value <= 1.0),
        np.sin(np.pi * normalized_value), 0.0)
    highlight_amplitude = 60
    lookup_table = np.clip(
        value_range + strength_factor * highlight_amplitude * highlight_weight,
        0, 255).astype(np.uint8)
    image_array = np.array(input_image.convert("RGB"), dtype=np.uint8)
    return Image.fromarray(lookup_table[image_array], "RGB")


def apply_whites(input_image: Image.Image, value: float) -> Image.Image:
    """value : -100…+100. Négatif = abaisse le point blanc (le pixel le
    plus clair descend réellement), positif = pousse vers l'écrêtage.

    Complément de `apply_highlights`, dont la courbe s'annule
    volontairement à 255 (préserve le blanc pur) : ici le poids est
    quadratique et MAXIMAL à 255 — pensé pour recaler un scan surexposé
    dont le blanc doit redescendre (retour user)."""
    if value == 0:
        return input_image
    strength_factor = value / 100.0
    value_range = np.arange(256, dtype=np.float32)
    white_weight = (value_range / 255.0) ** 2
    white_amplitude = 80
    lookup_table = np.clip(
        value_range + strength_factor * white_amplitude * white_weight,
        0, 255).astype(np.uint8)
    image_array = np.array(input_image.convert("RGB"), dtype=np.uint8)
    return Image.fromarray(lookup_table[image_array], "RGB")


def apply_blacks(input_image: Image.Image, value: float) -> Image.Image:
    """value : -100…+100. Positif = relève le point noir (débouche le
    noir pur), négatif = l'enfonce.

    Complément de `apply_shadows`, dont la courbe s'annule à 0 (préserve
    le noir pur) : ici le poids est quadratique et maximal à 0."""
    if value == 0:
        return input_image
    strength_factor = value / 100.0
    value_range = np.arange(256, dtype=np.float32)
    black_weight = ((255.0 - value_range) / 255.0) ** 2
    black_amplitude = 80
    lookup_table = np.clip(
        value_range + strength_factor * black_amplitude * black_weight,
        0, 255).astype(np.uint8)
    image_array = np.array(input_image.convert("RGB"), dtype=np.uint8)
    return Image.fromarray(lookup_table[image_array], "RGB")


def tone_curve_lut(highlights=0, shadows=0, whites=0, blacks=0):
    """LUT 256 équivalente à apply_highlights → apply_shadows →
    apply_whites → apply_blacks enchaînés : un seul passage sur l'image
    au lieu de quatre (même rendu, à l'arrondi uint8 près identique)."""
    x = np.arange(256, dtype=np.float32)
    lut = np.arange(256, dtype=np.uint8)
    curves = []
    if highlights:
        n = (x - 64.0) / 192.0
        w = np.where((n >= 0.0) & (n <= 1.0), np.sin(np.pi * n), 0.0)
        curves.append(x + highlights / 100.0 * 60 * w)
    if shadows:
        n = x / 192.0
        w = np.where(n <= 1.0, np.sin(np.pi * n), 0.0)
        curves.append(x + shadows / 100.0 * 60 * w)
    if whites:
        curves.append(x + whites / 100.0 * 80 * (x / 255.0) ** 2)
    if blacks:
        curves.append(x + blacks / 100.0 * 80 * ((255.0 - x) / 255.0) ** 2)
    for c in curves:
        lut = np.clip(c, 0, 255).astype(np.uint8)[lut]
    return lut


def apply_tone_curve(input_image, highlights=0, shadows=0, whites=0,
                     blacks=0):
    if not (highlights or shadows or whites or blacks):
        return input_image
    lut = tone_curve_lut(highlights, shadows, whites, blacks).tolist()
    return input_image.convert("RGB").point(lut * 3)


_SRGB_TO_LINEAR = np.where(
    np.arange(256) / 255.0 <= 0.04045, np.arange(256) / 255.0 / 12.92,
    ((np.arange(256) / 255.0 + 0.055) / 1.055) ** 2.4).astype(np.float32)


# Encodage sRGB tabulé (4096 niveaux linéaires) : bien plus rapide
# qu'un np.power par pixel, sans écart visible en 8 bits.
_lin = np.arange(4096, dtype=np.float64) / 4095.0
_LINEAR_TO_SRGB = (np.where(_lin <= 0.0031308, _lin * 12.92,
                            1.055 * _lin ** (1 / 2.4) - 0.055)
                   * 255.0 + 0.5).astype(np.uint8)
del _lin


def _guided_fast(p, sigma, eps):
    """Filtre guidé rapide (He & Sun 2015) d'un plan float32, coefficients
    calculés sur une version sous-échantillonnée — repris de LightCraft
    (crates/pipeline/src/local.rs)."""
    h, w = p.shape
    s = int(min(16, max(1, sigma // 3)))
    lo = (cv2.resize(p, (max(1, w // s), max(1, h // s)),
                     interpolation=cv2.INTER_AREA) if s > 1 else p)
    sg = sigma / s

    def blur(a):
        return cv2.GaussianBlur(a, (0, 0), sg)
    mean = blur(lo)
    var = np.maximum(blur(lo * lo) - mean * mean, 0)
    a = var / (var + eps)
    b = mean - a * mean
    ma, mb = blur(a), blur(b)
    if s > 1:
        ma = cv2.resize(ma, (w, h), interpolation=cv2.INTER_LINEAR)
        mb = cv2.resize(mb, (w, h), interpolation=cv2.INTER_LINEAR)
    return ma * p + mb


def _smooth(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3 - 2 * t)


def apply_local_tone(input_image, highlights=0, shadows=0):
    """Hautes lumières / ombres locales, à la LightCraft : le poids de
    chaque pixel dépend d'une luminance de base lissée qui respecte les
    contours (filtre guidé sur la log-luminance, ~1,5 % du grand côté),
    pas de sa propre valeur — un ciel brûlé se récupère sans halo gris
    autour des silhouettes. Valeurs -100…+100, ±1,7 IL au maximum."""
    if not (highlights or shadows):
        return input_image
    rgb = np.asarray(input_image.convert("RGB"))
    lin = _SRGB_TO_LINEAR[rgb]
    y = lin @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
    log_l = np.log2(np.maximum(y, 1e-7) / 0.18).astype(np.float32)
    sigma = max(1.0, 0.015 * max(rgb.shape[:2]))
    base = _guided_fast(log_l, sigma, 0.35)
    ws = 1.0 - _smooth(-4.8, 0.3, base)
    wh = _smooth(-1.0, 2.8, base)
    delta = (shadows / 100.0 * 1.7 * ws * np.sqrt(ws)
             + highlights / 100.0 * 1.7 * wh)
    lin *= np.exp2(delta)[..., None]
    np.clip(lin, 0.0, 1.0, out=lin)
    return Image.fromarray(
        _LINEAR_TO_SRGB[(lin * 4095.0 + 0.5).astype(np.uint16)], "RGB")


def auto_tone(input_image):
    """Réglages automatiques (exposition, contraste, hautes lumières,
    ombres, blancs, noirs) d'après les percentiles de luminance — repris
    de LightCraft (crates/pipeline/src/auto.rs), ramenés aux échelles
    -100…+100 de Retouche par lot."""
    img = input_image.convert("RGB")
    img.thumbnail((512, 512))
    lin = _SRGB_TO_LINEAR[np.asarray(img)]
    y = lin @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
    ev = np.sort(np.log2(np.maximum(y, 1e-6) / 0.18).ravel())

    def pct(q):
        return float(ev[int((len(ev) - 1) * q)])
    exposure = float(np.clip(-pct(0.5) * 0.85 - 0.1, -4.0, 4.0))
    p01, p05 = pct(0.01) + exposure, pct(0.05) + exposure
    p95, p995 = pct(0.95) + exposure, pct(0.995) + exposure
    highlights = -min((p995 - 2.2) * 38.0, 90.0) if p995 > 2.2 else 0.0
    shadows = min((-4.0 - p05) * 22.0, 70.0) if p05 < -4.0 else 0.0
    contrast = float(np.clip((6.5 - (p95 - p05)) * 6.0, -20.0, 30.0))
    whites = (min((1.8 - p995) * 25.0, 40.0) if p995 < 1.8
              else -min(max(p995 - 3.5, 0.0) * 10.0, 30.0))
    blacks = (-min((p01 + 5.0) * 10.0, 35.0) if p01 > -5.0
              else min(max(-7.0 - p01, 0.0) * 8.0, 20.0))
    # ponytail: 1 IL ≈ 40 crans du curseur Exposition (décalage L* LAB,
    # cf. apply_adjustments) — calibrage à l'œil, à affiner si besoin.
    return {
        "exposure": round(float(np.clip(exposure * 40, -100, 100))),
        "contrast": round(contrast), "highlights": round(highlights),
        "shadows": round(shadows), "whites": round(whites),
        "blacks": round(blacks), "vibrance": 12,
    }


def apply_hue(input_image: Image.Image, value: float) -> Image.Image:
    """value dans [-180, +180] : vert (négatif) ↔ magenta (positif)."""
    if value == 0:
        return input_image
    normalized_value = value / 180.0
    hue_strength = abs(normalized_value) * 0.30
    base_lookup = np.arange(256, dtype=np.float32)
    if normalized_value > 0:
        red_lookup = np.clip(base_lookup * (1.0 + hue_strength),
                              0, 255).astype(np.uint8)
        green_lookup = np.clip(base_lookup * (1.0 - hue_strength),
                                0, 255).astype(np.uint8)
        blue_lookup = np.clip(base_lookup * (1.0 + hue_strength * 0.7),
                               0, 255).astype(np.uint8)
    else:
        red_lookup = np.clip(base_lookup * (1.0 - hue_strength),
                              0, 255).astype(np.uint8)
        green_lookup = np.clip(base_lookup * (1.0 + hue_strength),
                                0, 255).astype(np.uint8)
        blue_lookup = np.clip(base_lookup * (1.0 - hue_strength * 0.7),
                               0, 255).astype(np.uint8)
    pixel_array = np.array(input_image.convert("RGB"), dtype=np.uint8)
    result_array = np.stack([
        red_lookup[pixel_array[:, :, 0]],
        green_lookup[pixel_array[:, :, 1]],
        blue_lookup[pixel_array[:, :, 2]],
    ], axis=2)
    return Image.fromarray(result_array, "RGB")


def apply_vibrance(input_image: Image.Image, value: float) -> Image.Image:
    """value : -100…+100. Comme la saturation, mais pondérée par
    (1 - saturation du pixel) : les couleurs ternes bougent beaucoup, les
    couleurs déjà vives presque pas."""
    if value == 0:
        return input_image
    px = np.asarray(input_image.convert("RGB"), dtype=np.float32)
    mx, mn = px.max(axis=2), px.min(axis=2)
    sat = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1), 0)
    gray = (px @ np.array([0.299, 0.587, 0.114], np.float32))[..., None]
    factor = 1 + value / 100.0 * (1 - sat)[..., None]
    out = gray + (px - gray) * factor
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), "RGB")


def _wb_hue_gains(wb, hue):
    """Gains RVB de apply_white_balance + apply_hue (curseurs -100..100),
    vectorisés sur des grilles de valeurs — clipping ignoré."""
    s = np.abs(wb) / 100.0 * 0.20
    warm = wb > 0
    r = np.where(warm, 1 + s, 1 - s)
    g = np.where(warm, 1 + 0.2 * s, 1.0)
    b = np.where(warm, 1 - s, 1 + s)
    h = np.abs(hue) / 180.0 * 0.30
    mag = hue > 0
    r = r * np.where(mag, 1 + h, 1 - h)
    g = g * np.where(mag, 1 - h, 1 + h)
    b = b * np.where(mag, 1 + 0.7 * h, 1 - 0.7 * h)
    return r, g, b


# Peau moyenne de référence (sRGB ~ 224, 172, 140) : rapports R/G et B/G.
_SKIN_RG, _SKIN_BG = 224 / 172, 140 / 172


def auto_white_balance(input_image, mode="white", box=None):
    """(white_balance, hue) qui neutralise les blancs (`mode="white"`) ou
    ramène la peau vers un teint moyen (`mode="skin"`). None si aucune
    zone de référence trouvée. `box` (x0, y0, x1, y1 en 0..1) : la
    référence est la moyenne de cette zone de l'aperçu au lieu de la
    détection auto.

    ponytail: référence = 5 % des pixels clairs non brûlés, ou masque
    YCbCr de peau classique ; un cadre sans blanc/peau donne un résultat
    approximatif — une pipette cliquée sur l'aperçu serait l'étape
    suivante.
    """
    small = input_image.convert("RGB").copy()
    small.thumbnail((400, 400))
    px = np.asarray(small, dtype=np.float32).reshape(-1, 3)
    if box is not None:
        w, h = small.size
        yy, xx = np.mgrid[0:h, 0:w]
        mask = ((xx >= box[0] * w - 1) & (xx <= box[2] * w + 1) &
                (yy >= box[1] * h - 1) & (yy <= box[3] * h + 1)).reshape(-1)
        target_rg, target_bg = ((_SKIN_RG, _SKIN_BG) if mode == "skin"
                                else (1.0, 1.0))
    elif mode == "skin":
        ycc = np.asarray(small.convert("YCbCr"),
                         dtype=np.float32).reshape(-1, 3)
        mask = ((ycc[:, 1] > 77) & (ycc[:, 1] < 127) &
                (ycc[:, 2] > 133) & (ycc[:, 2] < 173) &
                (ycc[:, 0] > 60) & (ycc[:, 0] < 240))
        target_rg, target_bg = _SKIN_RG, _SKIN_BG
    else:
        lum = px.mean(axis=1)
        ok = px.max(axis=1) < 250
        if not ok.any():
            return None
        mask = ok & (lum >= np.percentile(lum[ok], 95))
        target_rg = target_bg = 1.0
    if mask.sum() < (1 if box is not None else 50):
        return None
    mean = px[mask].mean(axis=0) + 1e-3
    grid = np.arange(-100, 101, dtype=np.float32)
    wb, hue = np.meshgrid(grid, grid, indexing="ij")
    r, g, b = _wb_hue_gains(wb, hue)
    err = (np.log(mean[0] * r / (mean[1] * g) / target_rg) ** 2 +
           np.log(mean[2] * b / (mean[1] * g) / target_bg) ** 2)
    i, j = np.unravel_index(np.argmin(err), err.shape)
    return int(grid[i]), int(grid[j])




def to_display_profile(img):
    """Alias de `compensate_for_display` : une seule détection du profil
    écran (Windows + macOS) pour que Retouche photo et Hub affichent les
    mêmes couleurs (retour user : sursaturé dans l'un, terne dans l'autre)."""
    return compensate_for_display(img)


def apply_white_balance(input_image: Image.Image, value: float) -> Image.Image:
    """value : -100 = froid (bleu), +100 = chaud (jaune/orange)."""
    if value == 0:
        return input_image
    balance_strength = abs(value) / 100.0 * 0.20
    pixel_array = np.array(input_image.convert("RGB"), dtype=np.float32)
    if value > 0:
        pixel_array[..., 0] = np.clip(
            pixel_array[..., 0] * (1.0 + balance_strength), 0, 255)
        pixel_array[..., 1] = np.clip(
            pixel_array[..., 1] * (1.0 + balance_strength * 0.2), 0, 255)
        pixel_array[..., 2] = np.clip(
            pixel_array[..., 2] * (1.0 - balance_strength), 0, 255)
    else:
        pixel_array[..., 0] = np.clip(
            pixel_array[..., 0] * (1.0 - balance_strength), 0, 255)
        pixel_array[..., 2] = np.clip(
            pixel_array[..., 2] * (1.0 + balance_strength), 0, 255)
    return Image.fromarray(pixel_array.astype(np.uint8), "RGB")


def apply_auto_color_cast(input_image: Image.Image,
                          strength: float = 100) -> Image.Image:
    """Neutralise une dominante (scans anciens virés rouge/jaune) et
    redonne du contraste perdu au délavage : étire chaque canal RVB
    indépendamment entre ses 0,5e/99,5e percentiles (« niveaux auto » par
    canal, les percentiles ignorent les quelques pixels extrêmes plutôt
    que le min/max bruts). `strength` : 0 = inchangé, 100 = correction
    pleine (chaque canal occupe tout 0-255) — chaque scan est délavé
    différemment, ce curseur permet de doser sans repartir sur des
    réglages manuels par photo. Au-delà de 100, extrapole dans le même
    sens (surcorrection) pour les photos les plus tenaces, avec un
    écrêtage plus marqué en contrepartie (retour user : certaines photos
    ont besoin de plus que la correction pleine)."""
    if strength <= 0:
        return input_image
    working_image = input_image.convert("RGB")
    original = np.asarray(working_image, dtype=np.float32)
    stretched = original.copy()
    for channel in range(3):
        band = original[:, :, channel]
        low, high = np.percentile(band, (0.5, 99.5))
        if high - low < 1.0:
            continue  # canal quasi uniforme : l'étirer amplifierait du bruit
        stretched[:, :, channel] = (band - low) * (255.0 / (high - low))
    if strength == 100:
        result = stretched
    else:
        blend = strength / 100.0
        result = original + (stretched - original) * blend
    return Image.fromarray(np.clip(result, 0, 255).astype(np.uint8), "RGB")


# ================================================================ #
#                    SUPPRESSION DE FOND (rembg)                   #
# ================================================================ #

_REMBG_MODEL_ALIASES = {
    ("precise", "human"): "birefnet-portrait",
    ("precise", "general"): "birefnet-general",
    ("fast", "human"): "u2net_human_seg",
    ("fast", "general"): "u2net",
}


def flood_background_mask(image: Image.Image, seed_xy: tuple[int, int] | None,
                           *, tolerance: int = 40, max_px: int = 1500
                           ) -> np.ndarray:
    """Masque booléen (True = fond) à la résolution ORIGINALE de `image`,
    par extension de zone (flood fill), sans modèle IA — voir
    `remove_background_flood`. Renvoyé brut (sans alpha/adoucissement)
    pour permettre de cumuler (union) plusieurs graines successives
    avant de composer l'alpha final via `compose_bg_alpha`.

    `seed_xy` (coordonnées pixel de `image`, ex. clic pipette) : flood
    depuis ce seul point. `None` : passe automatique depuis le haut et les
    côtés, sans clic — taillée pour le portrait sur fond clair (cf. le
    choix des graines plus bas).

    `tolerance` est une distance COULEUR euclidienne (RGB, 0-441) à la
    couleur du point cliqué : on retient les pixels dans cette bande, puis
    la seule composante CONNEXE qui contient la graine.

    Distance couleur et non luminosité seule : sous un éclairage uniforme,
    peau et cheveux tombent souvent à une luminosité proche d'un fond clair
    et se faisaient absorber par erreur, alors que leur teinte chaude reste
    nettement distincte d'un fond neutre (retour user).

    Pourquoi PAS un flood fill en plage flottante (cv2.floodFill sans
    FLOODFILL_FIXED_RANGE), qui compare chaque pixel à son VOISIN et sait
    donc suivre un fond en dégradé — ce dont la bande ci-dessus est
    incapable : mesuré sur les images réelles de l'atelier (tirages
    argentiques scannés), la plage flottante est inutilisable. Un tirage
    scanné n'a aucune arête franche à l'échelle du pixel (optique douce,
    grain, flou de numérisation), donc les écarts entre voisins sont
    partout minuscules et l'image entière forme une seule zone lisse :
    0 % de l'image à la tolérance 2, 80 % à 4, 98 % à 6. Le réglage passe
    de « rien » à « tout » en une dizaine de pixels de glissé, et déborde
    largement au-delà de la zone visée. La bande de couleur, elle, progresse
    régulièrement sur la même image (2 % à 20, 10 % à 40, 18 % à 60, 31 % à
    100) : c'est ce qui la rend dosable à la main.

    Le compromis est donc assumé dans ce sens précis : on renonce à
    traverser un dégradé de fond — pour lequel il faut monter la tolérance,
    voire préférer les modes rembg/BiRefNet — pour garder un réglage
    progressif sur des images texturées et bruitées, qui sont le cas réel.

    cv2 plutôt que scikit-image (`skimage.segmentation.flood`, utilisé
    auparavant) : OpenCV est déjà une dépendance de ce module, ce qui
    supprime une dépendance lourde à installer sur chaque poste, pour un
    résultat identique — la bande + composante connexe ci-dessous est
    exactement la définition de `flood(..., tolerance=...)`.
    """
    rgb = image.convert("RGB")
    w, h = rgb.size
    scale = min(1.0, max_px / max(w, h))
    sw, sh = max(1, round(w * scale)), max(1, round(h * scale))
    small = rgb.resize((sw, sh), Image.Resampling.BILINEAR) if scale < 1.0 else rgb
    arr = np.asarray(small, dtype=np.float64)

    if seed_xy is not None:
        sx, sy = seed_xy
        seeds = [(min(sh - 1, max(0, round(sy * scale))),
                  min(sw - 1, max(0, round(sx * scale))))]
    else:
        # Bord INFÉRIEUR volontairement exclu. Sur un portrait — le cas
        # visé par la passe automatique, photo d'identité sur fond clair —
        # le buste est coupé par le bas du cadre : ce bord est du sujet,
        # pas du fond. Mesuré sur un portrait de synthèse, la seule graine
        # bas-centre suffisait à emporter 70,8 % du sujet (le vêtement
        # entier) ; sans elle, 99,8 % du fond et 0 % du sujet.
        # Restent le haut, les coins hauts et les côtés jusqu'à mi-hauteur,
        # où le fond d'un portrait est toujours visible.
        seeds = [(0, 0), (0, sw - 1), (0, sw // 2),
                 (sh // 4, 0), (sh // 4, sw - 1),
                 (sh // 2, 0), (sh // 2, sw - 1)]

    bg_small = np.zeros((sh, sw), dtype=bool)
    for seed in seeds:
        dist = np.sqrt(((arr - arr[seed]) ** 2).sum(axis=2))
        # La composante connexe évite de retenir, ailleurs dans l'image,
        # des pixels de couleur voisine mais sans lien avec la zone visée.
        _, labels = cv2.connectedComponents(
            (dist <= tolerance).astype(np.uint8), connectivity=8)
        if labels[seed]:
            bg_small |= (labels == labels[seed])

    if scale >= 1.0:
        return bg_small
    bg_full = np.asarray(
        Image.fromarray((bg_small * 255).astype(np.uint8), mode="L")
        .resize((w, h), Image.Resampling.BILINEAR))
    return bg_full > 127


def compose_bg_alpha(image: Image.Image, bg_mask: np.ndarray,
                      feather_px: int = 2) -> Image.Image:
    """Applique `bg_mask` (True = fond, résolution originale de `image`)
    comme canal alpha, adouci de `feather_px` (contour en escalier sinon,
    le flood fill tourne à résolution réduite)."""

    alpha = np.where(bg_mask, 0, 255).astype(np.uint8)
    alpha_img = Image.fromarray(alpha, mode="L").filter(
        ImageFilter.GaussianBlur(feather_px))
    result = image.convert("RGBA")
    result.putalpha(alpha_img)
    return result


def remove_background_flood(image: Image.Image, *, tolerance: int = 40,
                             seed_xy: tuple[int, int] | None = None,
                             max_px: int = 1500) -> Image.Image:
    """Détourage instantané par extension de zone (flood fill) en un seul
    appel — voir `flood_background_mask` + `compose_bg_alpha` pour cumuler
    plusieurs graines (pipette additive)."""

    bg_mask = flood_background_mask(image, seed_xy, tolerance=tolerance,
                                     max_px=max_px)
    return compose_bg_alpha(image, bg_mask)


class FloodPipette:
    """État interactif de la pipette de détourage instantané (flood
    fill) : un clic-glissé fixe la graine, la distance du glissé ajuste
    la tolérance en direct, et plusieurs picks successifs s'accumulent
    (ajout) ou se retranchent (retrait, `sign = -1`) du masque de fond.

    Ne gère ni les événements souris/gestes ni le rendu — seulement
    l'état et la logique de combinaison des masques, pour rester
    utilisable aussi bien depuis un widget basé sur une classe
    (`Recadrage manuel.pyw`) que depuis des closures (`Augmentation
    IA.py`). L'appelant reste responsable de :
      - convertir les coordonnées écran → image (transform propre à
        chaque app) ;
      - appeler `flood_background_mask`/`compose_bg_alpha` avec la
        tolérance et le masque combiné renvoyés ici ;
      - rafraîchir l'affichage.
    """

    # Échelle : distance couleur euclidienne à la graine (0-441), cf.
    # `flood_background_mask`. Sur les tirages scannés de l'atelier, la
    # zone retenue croît régulièrement dans cette plage (2 % de l'image à
    # 20, 10 % à 40, 18 % à 60, 31 % à 100) — d'où un plafond à 150, au
    #-delà duquel on ratisse trop large pour rester utile.
    # `sensitivity` : 0.5 par pixel glissé, soit ~220 px pour aller du
    # défaut au plafond.
    def __init__(self, tolerance: int = 40, *, min_tolerance: int = 5,
                 max_tolerance: int = 150, sensitivity: float = 0.5):
        self.tolerance = tolerance
        self.min_tolerance = min_tolerance
        self.max_tolerance = max_tolerance
        self.sensitivity = sensitivity
        self.sign: int = 1              # 1 = ajoute, -1 = retire
        self.drag_px: float = 0.0
        self.bg_mask: np.ndarray | None = None
        self.armed: bool = False
        self.live_busy: bool = False    # throttle aperçu en direct : 1 seul recalcul en vol
        self.live_gen: int = 0          # jette les résultats devenus obsolètes

    def arm(self) -> None:
        """Arme la pipette pour une nouvelle session (attend un clic) —
        repart d'un masque vide."""
        self.armed = True
        self.bg_mask = None

    def try_start_live(self) -> bool:
        """Pose le verrou `live_busy` et renvoie True si aucun calcul
        n'est déjà en vol — à appeler de façon SYNCHRONE, dans le
        callback de glissement, AVANT de programmer la tâche async
        (`page.run_task`).

        `page.run_task` ne démarre pas la coroutine immédiatement : elle
        n'est exécutée qu'à la prochaine itération de la boucle asyncio.
        Si le verrou n'est posé qu'AU DÉBUT de la coroutine elle-même
        (comme on pourrait le croire), plusieurs callbacks de glissement
        consécutifs peuvent tous voir `live_busy` encore à False et
        programmer chacun leur propre calcul — plusieurs flood fill se
        chevauchent alors, et celui qui termine en dernier n'est pas
        forcément celui parti du point le plus récent : l'aperçu peut se
        figer sur un résultat périmé (retour user : la zone grandissait
        puis ne rétrécissait plus en rejouant le glissé en sens inverse).
        Poser le verrou ici, de façon synchrone, ferme cette fenêtre de
        course."""
        if self.live_busy:
            return False
        self.live_busy = True
        return True

    def disarm(self) -> None:
        self.armed = False

    def toggle_sign(self) -> None:
        self.sign = -1 if self.sign == 1 else 1

    def start_drag(self) -> None:
        self.drag_px = 0.0

    def drag(self, dx: float) -> int:
        """À appeler à chaque delta INCRÉMENTAL de mouvement pendant le
        glissé (`e.local_delta.x` côté Flet — malgré une docstring Flet
        ambiguë, c'est bien incrémental événement par événement : le pan
        de l'image, ailleurs dans ces mêmes apps, fait déjà `offset_x +=
        e.local_delta.x` et fonctionne correctement dans les deux sens,
        ce qui confirme le sens incrémental). Renvoie la tolérance
        courante (pour affichage/aperçu live)."""
        self.drag_px += dx
        return self.live_tolerance()

    def live_tolerance(self) -> int:
        return max(self.min_tolerance, min(self.max_tolerance, round(
            self.tolerance + self.drag_px * self.sensitivity)))

    def end_drag(self) -> int:
        """Fige la tolérance courante comme nouvelle base (le prochain
        glissé en repart) et renvoie sa valeur."""
        self.tolerance = self.live_tolerance()
        self.drag_px = 0.0
        return self.tolerance

    def combine(self, new_mask: np.ndarray) -> np.ndarray | None:
        """Combine `new_mask` (True = fond, ce pick) avec le masque déjà
        accumulé, sans le persister — pour un aperçu en direct."""
        if self.sign < 0:
            if self.bg_mask is None:
                return None
            return self.bg_mask & ~new_mask
        return new_mask if self.bg_mask is None else (self.bg_mask | new_mask)

    def commit(self, new_mask: np.ndarray) -> np.ndarray | None:
        """Persiste la combinaison dans `self.bg_mask`."""
        self.bg_mask = self.combine(new_mask)
        return self.bg_mask

    def reset(self) -> None:
        """Remet à zéro (nouvelle image, restauration, changement de mode)."""
        self.bg_mask = None
        self.armed = False
        self.sign = 1
        self.drag_px = 0.0


_REMBG_LOCK = threading.Lock()


def rembg_session(cache: dict, model_name: str):
    """Session rembg `model_name`, chargée une seule fois dans `cache`
    (verrou : le préchargement et un clic peuvent arriver ensemble)."""
    with _REMBG_LOCK:
        session = cache.get(model_name)
        if session is None:
            import contextlib, io
            try:  # DLL CUDA/cuDNN des paquets pip nvidia-*
                import onnxruntime
                with contextlib.redirect_stdout(io.StringIO()):
                    onnxruntime.preload_dlls()
            except Exception:
                pass
            from rembg import new_session
            with contextlib.redirect_stderr(io.StringIO()):
                session = new_session(model_name)
            cache[model_name] = session
        return session


def preload_rembg(cache: dict, model_name: str) -> None:
    """Charge le modèle en arrière-plan : le premier détourage ne paie
    plus l'import de rembg ni le chargement (~2,5 s sur le Pi)."""
    if importlib.util.find_spec("rembg") is None:
        return

    def _load():
        try:
            rembg_session(cache, model_name)
        except Exception:
            pass
    threading.Thread(target=_load, daemon=True).start()


def run_rembg(image: Image.Image, *, precise: bool = False,
              human: bool = True, session_cache: dict | None = None
              ) -> Image.Image:
    """Supprime le fond via rembg (import paresseux — dépendance lourde,
    ~450 Mo au premier usage en mode précis). Factorise la logique
    dupliquée entre `Recadrage manuel.pyw` et `retouche_ia.py`.

    `session_cache` : dict mutable fourni par l'appelant pour mettre en
    cache la session onnx par mode et éviter de recharger le modèle à
    chaque appel (ex. `{}` conservé entre deux retouches successives).
    """
    try:  # DLL CUDA/cuDNN des paquets pip nvidia-* (sinon repli CPU)
        import contextlib, io, onnxruntime
        with contextlib.redirect_stdout(io.StringIO()):  # avertissement torch cu12/cu13 bénin
            onnxruntime.preload_dlls()
    except Exception:
        pass
    from rembg import remove as _rembg_remove

    precise = precise and BIREFNET_ENABLED
    mode_key = ("precise" if precise else "fast", "human" if human else "general")
    model_name = _REMBG_MODEL_ALIASES[mode_key]
    cache = session_cache if session_cache is not None else {}
    session = rembg_session(cache, model_name)
    return _rembg_remove(image, session=session)


# ================================================================ #
#               RETOUCHE DU MASQUE DE DÉTOURAGE                    #
# ================================================================ #

# Côté long (px) de l'image de travail de GrabCut : ~1 s sur le Pi 5,
# le masque est ensuite remonté en pleine résolution (filtre guidé).
GRABCUT_WORK_PX = 900


def _fit_size(size, max_px):
    """Taille (w, h) réduite pour tenir dans `max_px` (côté long)."""
    w, h = size
    s = min(1.0, max_px / max(w, h))
    return max(1, round(w * s)), max(1, round(h * s))


def _resize_u8(arr, size, interp=cv2.INTER_LINEAR):
    """Redimensionne un tableau uint8 vers `size` = (w, h)."""
    w, h = size
    if arr.shape[1] == w and arr.shape[0] == h:
        return arr
    if interp == cv2.INTER_LINEAR and w < arr.shape[1]:
        interp = cv2.INTER_AREA
    return cv2.resize(arr, (w, h), interpolation=interp)


def stroke_layer(shape, points, radius, scale):
    """Couche uint8 (0/255, bords anticrénelés) d'un trait de pinceau.

    `points` : tableau (N, 2) en pixels de l'image pleine résolution,
    `radius` : rayon en pixels pleine résolution, `scale` : (sx, sy)
    pleine résolution -> `shape`.
    """
    layer = np.zeros(shape, dtype=np.uint8)
    sx, sy = scale
    pts = np.asarray(points, dtype=np.float64).reshape(-1, 2)
    p = np.round(pts * (sx, sy) * 16).astype(np.int32)
    r = max(0.5, radius * (sx + sy) / 2)
    if len(p) == 1 or np.all(p == p[0]):
        cv2.circle(layer, (int(p[0, 0]), int(p[0, 1])), round(r * 16),
                   255, -1, cv2.LINE_AA, shift=4)
    else:
        # Les traits épais d'OpenCV ont des bouts et des jointures ronds.
        cv2.polylines(layer, [p.reshape(-1, 1, 2)], False, 255,
                      max(1, round(2 * r)), cv2.LINE_AA, shift=4)
    return layer


def apply_stroke(mask, layer, keep):
    """`keep` (Soustraire, efface le rouge) : force le sujet ; sinon
    (Ajouter, étend le rouge) : force le fond."""
    if keep:
        return np.maximum(mask, layer)
    return np.minimum(mask, 255 - layer)


# Moteurs du pinceau, indépendants du détourage de départ :
# brut = trait appliqué tel quel ; instant = GrabCut local sur la zone
# du trait, bord recollé à l'image (sans IA) ; rapide / precis = u2net /
# birefnet sur le seul recadrage autour du trait.
AFFINE_TINT = (160, 90, 230)  # voile des traits Affiner
STROKE_ENGINES = ("brut", "instant", "rapide", "precis", "cheveux")
# « cheveux » : pinceau Affiner, BiRefNet si assez de mémoire, sinon
# matting (pymatting, forme close) sous
# le trait, le reste du masque sert de certitude ; léger en mémoire.
# Côté long (px) du recadrage autour d'un trait : GrabCut local, et
# entrée des modèles (ils réduisent de toute façon à 320 / 1024 px).
STROKE_SNAP_PX = 480
STROKE_AI_PX = 1280
# Instantané : part du rayon où le trait est pris tel quel.
STROKE_CORE = 0.25


def stroke_bbox(size, points, radius, pad_ratio=0.35):
    """Rectangle (x0, y0, x1, y1) pleine résolution autour d'un trait,
    avec une marge de contexte pour le modèle, borné à l'image ; None
    si le trait tombe hors de l'image."""
    w, h = size
    pts = np.asarray(points, dtype=np.float64).reshape(-1, 2)
    lo = pts.min(axis=0) - radius
    hi = pts.max(axis=0) + radius
    pad = max(16.0, 2.0 * radius, pad_ratio * float((hi - lo).max()))
    x0 = max(0, math.floor(lo[0] - pad))
    y0 = max(0, math.floor(lo[1] - pad))
    x1 = min(w, math.ceil(hi[0] + pad))
    y1 = min(h, math.ceil(hi[1] + pad))
    if x1 - x0 < 2 or y1 - y0 < 2:
        return None
    return x0, y0, x1, y1


def snap_stroke_mask(rgb, prior, layer, core, keep, *, iters=3):
    """Raffinement local d'un trait, sans IA (GrabCut sur le recadrage).

    Hors du trait, le masque courant `prior` donne sujet et fond
    certains ; le cœur du trait (`core`, trait aminci) est certain du
    côté demandé (sujet pour Ajouter, fond pour Soustraire) ; le reste
    du trait est « probable » et GrabCut tranche d'après les couleurs.
    Sans ce cœur, des cheveux bruns sur un fond rouge sombre partaient
    entiers dans le fond. Renvoie un masque uint8 0/255 à la taille du
    recadrage, ou None si GrabCut n'a pas les deux couleurs."""
    labels = np.where(prior >= 128, cv2.GC_FGD,
                      cv2.GC_BGD).astype(np.uint8)
    zone = layer >= 64
    if not zone.any():
        return None
    labels[zone] = cv2.GC_PR_FGD if keep else cv2.GC_PR_BGD
    labels[core >= 128] = cv2.GC_FGD if keep else cv2.GC_BGD
    fg = np.isin(labels, (cv2.GC_FGD, cv2.GC_PR_FGD))
    if fg.all() or not fg.any():
        return None
    bgd = np.zeros((1, 65), np.float64)
    fgd = np.zeros((1, 65), np.float64)
    img = np.ascontiguousarray(rgb[..., ::-1])
    cv2.grabCut(img, labels, None, bgd, fgd, iters,
                cv2.GC_INIT_WITH_MASK)
    out = np.isin(labels, (cv2.GC_FGD, cv2.GC_PR_FGD))
    return (out * 255).astype(np.uint8)


STROKE_MATTE_PX = 700
# Demi-largeur de la bande inconnue, en part du recadrage.
STROKE_MATTE_BAND = 0.025


# BiRefNet (précis, ~1 Go) coupé : u2net + matting partout, pour la
# vitesse. Code gardé : repasser à True pour le réactiver.
BIREFNET_ENABLED = False


def big_model_ok(min_gb: float = 10.0) -> bool:
    """Assez de mémoire pour BiRefNet (~5 Go) ? Sinon matting."""
    if not BIREFNET_ENABLED:
        return False
    try:
        return (os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
                / 2 ** 30) >= min_gb
    except (ValueError, OSError, AttributeError):
        return True  # Windows : pas de sysconf, machines confortables


def matte_stroke_mask(rgb, prior, layer):
    """Alpha uint8 d'un recadrage par matting : sous le trait, zone
    inconnue ; ailleurs, le masque actuel (seuil 128) fait foi. Mèches
    et cheveux fins, sans modèle IA (~3 s sur le Pi à 700 px)."""
    from pymatting import estimate_alpha_cf
    hard = (prior >= 128).astype(np.uint8)
    tri = hard.astype(np.float64)
    # Inconnu : sous le trait ET près du bord actuel (une bande large
    # laissait le matting inventer des halos de fond).
    band = max(2, int(STROKE_MATTE_BAND * min(rgb.shape[:2])))
    near = (cv2.dilate(hard, np.ones((3, 3), np.uint8), iterations=band)
            != cv2.erode(hard, np.ones((3, 3), np.uint8), iterations=band))
    unknown = (layer >= 32) & near
    if unknown.all() or not unknown.any():
        return prior.copy()
    tri[unknown] = 0.5
    known = tri[~unknown]
    if known.min() == known.max():
        # Pas de sujet ou pas de fond connu autour : rien à apprendre.
        return prior.copy()
    alpha = estimate_alpha_cf(rgb.astype(np.float64) / 255.0, tri)
    out = prior.copy()
    out[unknown] = (np.clip(alpha[unknown], 0, 1) * 255 + 0.5
                    ).astype(np.uint8)
    return out


def rembg_alpha(image: Image.Image, *, precise: bool, human: bool,
                session_cache: dict) -> np.ndarray:
    """Alpha uint8 de rembg sur `image` (recadrage d'un trait)."""
    cut = run_rembg(image.convert("RGB"), precise=precise, human=human,
                    session_cache=session_cache)
    return np.asarray(cut.getchannel("A"))


def crisp_alpha(image: Image.Image, alpha) -> Image.Image:
    """Contour net pour un détourage rapide : u2net rend 320 px de côté,
    agrandis ils font un bord flou. GrabCut tranche dans la seule bande
    du contour, puis le bord est recollé à celui de la photo."""
    rgb = np.asarray(image.convert("RGB"))
    alpha = np.asarray(alpha)
    size = _fit_size(image.size, GRABCUT_WORK_PX)
    small = _resize_u8(alpha, size, cv2.INTER_AREA)
    hard = (small >= 128).astype(np.uint8)
    band = max(2, round(max(size) / 320 * 1.5))
    kernel = np.ones((2 * band + 1,) * 2, np.uint8)
    labels = np.where(hard, cv2.GC_PR_FGD, cv2.GC_PR_BGD).astype(np.uint8)
    labels[cv2.erode(hard, kernel) == 1] = cv2.GC_FGD
    labels[cv2.dilate(hard, kernel) == 0] = cv2.GC_BGD
    if not ((labels == cv2.GC_FGD).any() and (labels == cv2.GC_BGD).any()):
        return Image.fromarray(alpha)  # rien à apprendre
    work = cv2.resize(rgb, size, interpolation=cv2.INTER_AREA)
    cv2.grabCut(np.ascontiguousarray(work[..., ::-1]), labels, None,
                np.zeros((1, 65)), np.zeros((1, 65)), 3,
                cv2.GC_INIT_WITH_MASK)
    out = np.isin(labels, (cv2.GC_FGD, cv2.GC_PR_FGD)).astype(np.uint8)
    return Image.fromarray(guided_upsample(
        cv2.medianBlur(out * 255, 5), rgb, image.width / size[0]))


def guided_upsample(mask_small, guide_rgb, factor):
    """Remonte un masque binaire basse résolution à la taille de
    `guide_rgb` en recollant ses bords sur ceux de l'image (filtre
    guidé, opencv-contrib) ; à défaut, simple bord adouci."""
    h, w = guide_rgb.shape[:2]
    up = cv2.resize(mask_small, (w, h), interpolation=cv2.INTER_LINEAR)
    radius = max(2, round(factor * 1.5))
    guide = cv2.cvtColor(guide_rgb, cv2.COLOR_RGB2GRAY)
    out = _guided_filter(guide.astype(np.float32) / 255.0,
                         up.astype(np.float32) / 255.0, radius, 1e-3)
    return np.clip(out * 255.0 + 0.5, 0, 255).astype(np.uint8)


def _guided_filter(i, p, r, eps):
    """Filtre guidé (He et al.) en boxFilter : pas besoin
    d'opencv-contrib."""
    k = (2 * r + 1, 2 * r + 1)

    def box(x):
        return cv2.boxFilter(x, -1, k)

    mi, mp = box(i), box(p)
    a = (box(i * p) - mi * mp) / (box(i * i) - mi * mi + eps)
    b = mp - a * mi
    return box(a) * i + box(b)


def grabcut_mask(rgb, prior, keep_hint, remove_hint, *, iters=4):
    """Recalcule un masque sujet par GrabCut, sans IA.

    `rgb` : image de travail (h, w, 3) uint8 ; `prior` : masque courant
    uint8 à la même taille, ou None (initialisation par rectangle) ;
    `keep_hint` / `remove_hint` : booléens des traits Ajouter /
    Soustraire, imposés comme sujet / fond certains.

    Avec un masque existant, seul le voisinage des traits qui le
    contredisent peut changer : ailleurs, le détourage IA est gardé tel
    quel (GrabCut seul dégrade souvent un bon masque).

    Renvoie (masque uint8 0/255, zone modifiable uint8 0/255) ou None si
    GrabCut n'a pas de quoi apprendre les deux couleurs.
    """
    h, w = rgb.shape[:2]
    big = max(h, w)
    hints = keep_hint | remove_hint
    labels = np.empty((h, w), dtype=np.uint8)
    if prior is None:
        mx, my = max(1, round(w * 0.03)), max(1, round(h * 0.03))
        labels[:] = cv2.GC_BGD
        # Bas de cadre exclu : un buste y est coupé, c'est du sujet.
        labels[my:, mx:w - mx] = cv2.GC_PR_FGD
        region = np.ones((h, w), dtype=bool)
    else:
        sure = prior >= 128
        # Seuls les traits qui CONTREDISENT le masque (Soustraire sur du
        # sujet, Ajouter sur du fond) ouvrent leur voisinage au recalcul :
        # ailleurs le détourage est gardé tel quel. Laisser GrabCut
        # rebattre tout le contour, ou le voisinage d'un trait posé là
        # où le masque était déjà juste, rognait des cheveux de couleur
        # proche du fond (essai sur portrait réel).
        add = keep_hint & ~sure
        cut = remove_hint & sure
        if not (add.any() or cut.any()):
            return None
        far = np.float32(big)
        d_add = (cv2.distanceTransform((~add).astype(np.uint8),
                                       cv2.DIST_L2, 3) if add.any()
                 else np.full((h, w), far, np.float32))
        d_cut = (cv2.distanceTransform((~cut).astype(np.uint8),
                                       cv2.DIST_L2, 3) if cut.any()
                 else np.full((h, w), far, np.float32))
        region = np.minimum(d_add, d_cut) < 0.08 * big
        labels[:] = np.where(sure, cv2.GC_FGD, cv2.GC_BGD)
        # Autour d'un trait, la zone part du côté qu'il réclame (sujet
        # près d'un Ajouter, fond près d'un Soustraire) : partir du masque
        # faisait apprendre la couleur de l'objet visé au mauvais modèle,
        # et GrabCut ne bougeait presque pas (lampe, coin de meuble).
        labels[region] = np.where(d_add[region] < d_cut[region],
                                  cv2.GC_PR_FGD, cv2.GC_PR_BGD)
    labels[keep_hint] = cv2.GC_FGD
    labels[remove_hint] = cv2.GC_BGD
    region |= hints

    # Calcul limité au rectangle englobant la zone modifiable (+ marge) :
    # plus rapide, et modèle de couleurs local à la retouche.
    ys, xs = np.nonzero(region)
    if not len(xs):
        return None
    pad = max(8, round(0.03 * big))
    x0, x1 = max(0, xs.min() - pad), min(w, xs.max() + pad + 1)
    y0, y1 = max(0, ys.min() - pad), min(h, ys.max() + pad + 1)
    sub = labels[y0:y1, x0:x1].copy()
    fg = np.isin(sub, (cv2.GC_FGD, cv2.GC_PR_FGD))
    if fg.all() or not fg.any():
        return None
    bgd = np.zeros((1, 65), np.float64)
    fgd = np.zeros((1, 65), np.float64)
    img = np.ascontiguousarray(rgb[y0:y1, x0:x1, ::-1])
    cv2.grabCut(img, sub, None, bgd, fgd, iters, cv2.GC_INIT_WITH_MASK)
    labels[y0:y1, x0:x1] = sub
    result = np.isin(labels, (cv2.GC_FGD, cv2.GC_PR_FGD))
    # Miettes de sujet isolées dans la zone recalculée : retirées.
    count, comp, stats, _ = cv2.connectedComponentsWithStats(
        result.astype(np.uint8), connectivity=8)
    tiny = stats[:, cv2.CC_STAT_AREA] < 0.0005 * h * w
    tiny[0] = False
    if tiny.any():
        result &= ~tiny[comp]
    return ((result * 255).astype(np.uint8),
            (region * 255).astype(np.uint8))


def mask_overlay(image: Image.Image) -> Image.Image:
    """Vue de contrôle du masque : le fond retiré est assombri, désaturé
    et teinté de rouge (lisible même sur un vêtement rouge), le sujet
    reste intact. Opérations PIL seulement (≈ 10× plus rapide que numpy
    en flottants) : rejouée à chaque trait de pinceau."""
    image = image.convert("RGBA")
    half = image.convert("L").point(lambda v: v // 2)
    tint = Image.merge("RGB", (half.point(lambda v: v + 120), half, half))
    # Poids de la teinte : 75 % sur le fond retiré, 0 sur le sujet.
    weight = image.getchannel("A").point(
        lambda a: (191 * (255 - a) + 127) // 255)
    return Image.composite(tint, image.convert("RGB"), weight)


class MaskEditor:
    """Retouches d'un masque de détourage, rejouables à toute taille.

    Le masque de départ (`base`, alpha IA/pipette pleine résolution, ou
    None = tout sujet) n'est jamais modifié : les retouches sont une
    liste d'opérations (traits Ajouter/Soustraire, recalculs GrabCut) que
    `render` rejoue à la taille demandée — taille d'affichage pendant
    l'édition, pleine résolution à l'export. Annuler = retirer la
    dernière opération.

    Lecture depuis un autre thread (aperçu live, export) : chaque rendu
    travaille sur une copie de la liste des opérations.
    """

    def __init__(self, source: Image.Image, base: np.ndarray | None):
        self.source = source
        self.size = source.size
        self.base = base
        self.ops = []
        self.version = 0
        self._rgb = {}
        self._render_cache = {}

    @property
    def has_edits(self) -> bool:
        return bool(self.ops)

    def rebase(self, base: np.ndarray | None) -> None:
        """Nouveau masque de départ (nouveau détourage), retouches
        gardées."""
        self.base = base
        self._render_cache = {}
        self.version += 1

    def add_stroke(self, keep: bool, radius: float, points,
                   engine: str = "brut") -> dict | None:
        """Ajoute un trait ; `engine` (cf. STROKE_ENGINES) dit comment
        le raffiner, une fois pour toutes, avec `refine_stroke`."""
        pts = np.asarray(points, dtype=np.float64).reshape(-1, 2)
        if not len(pts):
            return None
        op = {"kind": "stroke", "keep": bool(keep),
              "radius": float(radius), "points": pts, "engine": engine}
        self.ops.append(op)
        self.version += 1
        return op

    def refine_stroke(self, op, segment=None, *,
                      prior_px: int = 2000) -> bool:
        """Calcule, une seule fois, le masque de la zone d'un trait
        (gardé dans l'opération : annuler et rejouer l'aperçu ne le
        recalculent pas). Appelable depuis un thread.

        Instantané : GrabCut local (cf. snap_stroke_mask). Rapide /
        Précis : `segment(image PIL RGB) -> alpha uint8`, le modèle ne
        voit que le recadrage autour du trait. Le résultat ne compte que
        sous le trait (cf. `_apply`). False si rien n'a été calculé : le
        trait reste brut."""
        engine = op.get("engine", "brut")
        if engine == "brut" or "cand" in op:
            return False
        bbox = stroke_bbox(self.size, op["points"], op["radius"])
        if bbox is None:
            return False
        x0, y0, x1, y1 = bbox
        crop = self.source.crop(bbox).convert("RGB")
        if engine in ("instant", "cheveux"):
            wsize = _fit_size(crop.size, STROKE_SNAP_PX
                              if engine == "instant" else STROKE_MATTE_PX)
            if wsize != crop.size:
                crop = crop.resize(wsize, Image.Resampling.BILINEAR)
            ww, wh = wsize
            # Masque SANS ce trait (ni les suivants), réduit, recadré.
            psize = _fit_size(self.size, prior_px)
            ops = list(self.ops)
            # Recherche par identité : comparer des dicts contenant des
            # tableaux numpy lèverait une erreur.
            end = next((i for i, o in enumerate(ops) if o is op),
                       len(ops))
            prior = self._base_at(psize)
            for other in ops[:end]:
                prior = self._apply(prior, other, psize)
            ps = psize[0] / self.size[0]
            px0, py0 = math.floor(x0 * ps), math.floor(y0 * ps)
            px1 = max(px0 + 1, math.ceil(x1 * ps))
            py1 = max(py0 + 1, math.ceil(y1 * ps))
            prior = _resize_u8(prior[py0:py1, px0:px1], wsize,
                               cv2.INTER_NEAREST)
            pts = op["points"] - (x0, y0)
            scale = (ww / (x1 - x0), wh / (y1 - y0))
            layer = stroke_layer((wh, ww), pts, op["radius"], scale)
            core = stroke_layer((wh, ww), pts,
                                op["radius"] * STROKE_CORE, scale)
            if engine == "cheveux" and segment is not None:
                big = np.array(segment(self.source.crop(bbox).convert(
                    "RGB").resize(wsize, Image.Resampling.BILINEAR)),
                    dtype=np.uint8)
                cand = big
            elif engine == "cheveux":
                cand = matte_stroke_mask(np.asarray(crop), prior, layer)
            else:
                cand = snap_stroke_mask(np.asarray(crop), prior, layer,
                                        core, op["keep"])
        else:
            if segment is None:
                return False
            wsize = _fit_size(crop.size, STROKE_AI_PX)
            if wsize != crop.size:
                crop = crop.resize(wsize, Image.Resampling.BILINEAR)
            cand = np.array(segment(crop), dtype=np.uint8)
            # Cœur du trait certain du côté demandé, comme Instantané :
            # sans lui, un trait que le modèle contredit disparaissait
            # entièrement au relâchement.
            ww, wh = wsize
            core = stroke_layer((wh, ww), op["points"] - (x0, y0),
                                op["radius"] * STROKE_CORE,
                                (ww / (x1 - x0), wh / (y1 - y0)))
            if op["keep"]:
                np.maximum(cand, core, out=cand)
            else:
                np.minimum(cand, 255 - core, out=cand)
        op["bbox"] = bbox
        op["cand"] = cand
        self._render_cache = {}
        self.version += 1
        return cand is not None

    def undo(self) -> bool:
        if not self.ops:
            return False
        self.ops.pop()
        self.version += 1
        return True

    def snapshot(self) -> "MaskEditor":
        """Copie figée (export en tâche de fond pendant que l'édition
        continue) : même source et mêmes caches, liste d'opérations
        copiée."""
        twin = MaskEditor(self.source, self.base)
        twin.ops = list(self.ops)
        twin.version = self.version
        twin._rgb = self._rgb
        return twin

    def rgb_at(self, size) -> np.ndarray:
        arr = self._rgb.get(size)
        if arr is None:
            if size == self.size:
                arr = np.asarray(self.source.convert("RGB"))
            else:
                arr = np.asarray(self.source.convert("RGB").resize(
                    size, Image.Resampling.BILINEAR))
            if len(self._rgb) > 3:
                self._rgb.clear()
            self._rgb[size] = arr
        return arr

    def _base_at(self, size) -> np.ndarray:
        w, h = size
        if self.base is None:
            return np.full((h, w), 255, dtype=np.uint8)
        return _resize_u8(self.base, size).copy()

    def _grabcut_at(self, op, size):
        cache = op.setdefault("cache", {})
        hit = cache.get(size)
        if hit is None:
            factor = size[0] / op["mask"].shape[1]
            soft = guided_upsample(op["mask"], self.rgb_at(size), factor)
            weight = _resize_u8(op["region"], size)
            if len(cache) > 2:
                cache.clear()
            hit = cache[size] = (soft, weight)
        return hit

    def _stroke_cand_at(self, op, size):
        """Masque raffiné d'un trait à `size` : (fenêtre, masque)."""
        cache = op.setdefault("cache", {})
        hit = cache.get(size)
        if hit is None:
            sx, sy = size[0] / self.size[0], size[1] / self.size[1]
            x0, y0, x1, y1 = op["bbox"]
            bx0, by0 = math.floor(x0 * sx), math.floor(y0 * sy)
            bx1 = min(size[0], max(bx0 + 1, math.ceil(x1 * sx)))
            by1 = min(size[1], max(by0 + 1, math.ceil(y1 * sy)))
            cand = op["cand"]
            if op["engine"] in ("instant", "cheveux"):
                # Bord recollé à celui de l'image (filtre guidé).
                rgb = self.rgb_at(size)[by0:by1, bx0:bx1]
                cand = guided_upsample(cand, rgb,
                                       (bx1 - bx0) / cand.shape[1])
            else:
                cand = _resize_u8(cand, (bx1 - bx0, by1 - by0))
            if len(cache) > 2:
                cache.clear()
            hit = cache[size] = ((bx0, by0, bx1, by1), cand)
        return hit

    def _apply(self, mask, op, size):
        if op["kind"] == "stroke":
            scale = (size[0] / self.size[0], size[1] / self.size[1])
            if op.get("cand") is None:
                if op["engine"] == "cheveux":
                    return mask  # pas encore calculé
                layer = stroke_layer(mask.shape, op["points"],
                                     op["radius"], scale)
                return apply_stroke(mask, layer, op["keep"])
            # Trait raffiné : le résultat ne remplace le masque que sous
            # le trait (sujet = max, fond = min).
            (bx0, by0, bx1, by1), cand = self._stroke_cand_at(op, size)
            layer = stroke_layer(
                (by1 - by0, bx1 - bx0),
                op["points"] - (bx0 / scale[0], by0 / scale[1]),
                op["radius"], scale).astype(np.uint16)
            mask = mask.copy()
            sub = mask[by0:by1, bx0:bx1]
            if op["engine"] == "cheveux":
                # Le modèle remplace le masque sous le trait.
                mix = (layer * cand + (255 - layer) * sub + 127) // 255
                sub[...] = mix.astype(np.uint8)
            elif op["keep"]:
                eff = (layer * cand + 127) // 255
                np.maximum(sub, eff.astype(np.uint8), out=sub)
            else:
                eff = (layer * (255 - cand.astype(np.uint16)) + 127) // 255
                np.minimum(sub, (255 - eff).astype(np.uint8), out=sub)
            return mask
        soft, weight = self._grabcut_at(op, size)
        w = weight.astype(np.float32) / 255.0
        mixed = soft * w + mask * (1.0 - w)
        return (mixed + 0.5).astype(np.uint8)

    def render(self, size=None, live=None) -> np.ndarray:
        """Masque uint8 (h, w) à `size` (défaut : pleine résolution).
        `live` : trait en cours (keep, radius, points), dessiné sans être
        enregistré."""
        size = tuple(size or self.size)
        version, ops = self.version, list(self.ops)
        hit = self._render_cache.get(size)
        if hit is not None and hit[0] == version:
            mask = hit[1]
        else:
            mask = self._base_at(size)
            for op in ops:
                mask = self._apply(mask, op, size)
            if size != self.size:
                # Pas de cache en pleine résolution (export ponctuel).
                if len(self._render_cache) > 2:
                    self._render_cache.clear()
                self._render_cache[size] = (version, mask)
        if live is not None and len(live[2]) and len(live) < 4:
            keep, radius, points = live
            scale = (size[0] / self.size[0], size[1] / self.size[1])
            layer = stroke_layer(mask.shape, points, radius, scale)
            mask = apply_stroke(mask, layer, keep)
        return mask

    def pending_affine(self) -> list:
        """Traits Affiner pas encore calculés (attendent OK)."""
        return [o for o in list(self.ops) if o.get("kind") == "stroke"
                and o.get("engine") == "cheveux" and "cand" not in o]

    def compose(self, size=None, live=None) -> Image.Image:
        """Image RGBA : pixels d'origine + masque retouché."""
        size = tuple(size or self.size)
        rgb = self.rgb_at(size)
        mask = self.render(size, live)
        # Traits Affiner en attente du bouton OK (et celui en cours) :
        # simple voile coloré, le masque n'est pas encore recalculé.
        veils = [(o["radius"], o["points"]) for o in self.pending_affine()]
        tint = AFFINE_TINT
        if live is not None and len(live) > 3 and len(live[2]):
            veils.append((live[1], live[2]))
            tint = live[3]
        if veils:
            scale = (size[0] / self.size[0], size[1] / self.size[1])
            layer = np.zeros(mask.shape, np.uint8)
            for radius, points in veils:
                layer = np.maximum(layer, stroke_layer(
                    mask.shape, points, radius, scale))
            a = layer.astype(np.uint16) * 140 // 255
            rgb = ((rgb.astype(np.uint16) * (255 - a[..., None])
                    + np.array(tint, np.uint16) * a[..., None]) // 255
                   ).astype(np.uint8)
            mask = np.maximum(mask, (a * 255 // 140).astype(np.uint8))
        image = Image.fromarray(rgb, mode="RGB")
        image.putalpha(Image.fromarray(mask, mode="L"))
        return image

    def grabcut(self, *, work_px: int = GRABCUT_WORK_PX,
                iters: int = 4) -> bool:
        """Recalcule le masque par GrabCut, guidé par les traits.
        Ajoute une opération annulable ; False si rien n'a pu être
        calculé (pas de trait ni de masque exploitable)."""
        ops = list(self.ops)
        has_gc = any(op["kind"] != "stroke" for op in ops)
        with_prior = self.base is not None or has_gc
        if not with_prior:
            # Sans masque de départ, toute l'image est recalculée : plus
            # petite image de travail pour rester vers 2-3 s.
            work_px = min(work_px, 640)
        size = _fit_size(self.size, work_px)
        w, h = size
        scale = (w / self.size[0], h / self.size[1])
        keep = np.zeros((h, w), dtype=bool)
        remove = np.zeros((h, w), dtype=bool)
        for op in ops:
            if op["kind"] != "stroke":
                continue
            layer = stroke_layer((h, w), op["points"], op["radius"],
                                 scale) >= 128
            (keep if op["keep"] else remove)[layer] = True
            (remove if op["keep"] else keep)[layer] = False
        prior = None
        if with_prior:
            # Masque SANS les traits : ce sont eux qu'on confronte au
            # masque pour savoir où recalculer (cf. grabcut_mask).
            prior = self._base_at(size)
            for op in ops:
                if op["kind"] != "stroke":
                    prior = self._apply(prior, op, size)
        result = grabcut_mask(self.rgb_at(size), prior, keep, remove,
                              iters=iters)
        if result is None:
            return False
        mask, region = result
        self.ops.append({"kind": "grabcut", "mask": mask,
                         "region": region})
        self.version += 1
        return True


# ================================================================ #
#                    PLANCHES D'IMPRESSION (imposition)             #
# ================================================================ #

def build_print_sheet(cropped_image: Image.Image, layout: str, dpi: int = DPI,
                       *, previous_image: Image.Image | None = None,
                       bottom_half: bool = True
                       ) -> Image.Image | None:
    """Assemble une ou plusieurs copies d'une photo déjà recadrée sur une
    planche d'impression.

    Paramètres
    ----------
    cropped_image : image déjà recadrée au format identité (10x15 portrait
        pour `id2`/`id4`, ou format libre pour `bordure`).
    layout : ``"bordure"`` (bord blanc 5mm), ``"polaroid"`` (127x152mm,
        photo 10x10 centrée), ``"id2"`` (102x102mm, 2 copies empilées),
        ``"id4"`` (127x102mm, grille 2x2), ``"id4_10x20"`` (102x203mm,
        4 copies par moitié — nécessite un appairage de 2 photos).
    previous_image : pour ``id4_10x20`` uniquement — la photo précédente en
        attente d'appairage. Si fourni, la planche complète (les deux
        moitiés) est retournée ; sinon `None` est retourné (mise en attente,
        à charge de l'appelant de garder `cropped_image` pour le prochain
        appel).
    bottom_half : pour ``id4_10x20`` isolé (fin de batch) — moitié de la
        feuille à remplir (`CONSTANTS.ID_X4_10x20_PHOTOS_BOTTOM`).

    Reprend la géométrie de `PhotoCropper.validate_and_next` (bordures et
    planches), reformulée sans état de batch caché.
    """
    if layout == "bordure":
        margin = mm_to_pixels(5, dpi)
        w, h = cropped_image.size
        canvas = Image.new("RGB", (w, h), "white")
        inner = cropped_image.resize((w - 2 * margin, h - 2 * margin),
                                      Image.Resampling.BICUBIC)
        canvas.paste(inner, (margin, margin))
        return canvas

    if layout == "polaroid":
        sheet_w, sheet_h = mm_to_pixels(127, dpi), mm_to_pixels(152, dpi)
        photo_size = mm_to_pixels(100, dpi)
        canvas = Image.new("RGB", (sheet_w, sheet_h), "white")
        photo = cropped_image.resize((photo_size, photo_size),
                                      Image.Resampling.BICUBIC)
        canvas.paste(photo, ((sheet_w - photo_size) // 2,
                              (sheet_h - photo_size) // 3))
        return canvas

    if layout == "id2":
        sheet_w, sheet_h = mm_to_pixels(102, dpi), mm_to_pixels(102, dpi)
        gap = mm_to_pixels(5, dpi)
        photo_h = (sheet_h - gap) // 2
        canvas = Image.new("RGB", (sheet_w, sheet_h), "white")
        photo = cropped_image.resize((sheet_w, photo_h),
                                      Image.Resampling.BICUBIC)
        canvas.paste(photo, (0, 0))
        canvas.paste(photo, (0, photo_h + gap))
        return canvas

    if layout == "id4":
        sheet_w, sheet_h = mm_to_pixels(127, dpi), mm_to_pixels(102, dpi)
        gap = mm_to_pixels(5, dpi)
        cell_w = (sheet_w - gap) // 2
        cell_h = (sheet_h - gap) // 2
        canvas = Image.new("RGB", (sheet_w, sheet_h), "white")
        photo = cropped_image.resize((cell_w, cell_h),
                                      Image.Resampling.BICUBIC)
        for row in range(2):
            for col in range(2):
                x = col * (cell_w + gap)
                y = row * (cell_h + gap)
                canvas.paste(photo, (x, y))
        return canvas

    if layout == "id4_10x20":
        sheet_w, sheet_h = mm_to_pixels(102, dpi), mm_to_pixels(203, dpi)
        gap = mm_to_pixels(5, dpi)
        half_h = sheet_h // 2
        cell_w = (sheet_w - gap) // 2
        cell_h = (half_h - gap) // 2

        def _paste_id4_block(canvas, image, top_y):
            photo = image.resize((cell_w, cell_h), Image.Resampling.BICUBIC)
            for row in range(2):
                for col in range(2):
                    x = col * (cell_w + gap)
                    y = top_y + row * (cell_h + gap)
                    canvas.paste(photo, (x, y))

        if previous_image is None:
            return None  # mis en attente d'appairage par l'appelant

        canvas = Image.new("RGB", (sheet_w, sheet_h), "white")
        top_image, bottom_image = (
            (previous_image, cropped_image) if bottom_half
            else (cropped_image, previous_image)
        )
        _paste_id4_block(canvas, top_image, 0)
        _paste_id4_block(canvas, bottom_image, half_h)
        return canvas

    raise ValueError(f"layout inconnu : {layout!r}")


# ================================================================ #
#   RETOUCHE (Débruiter, Virage, Grain pellicule, Copyright, Netteté)
# ================================================================ #
# Extractions fidèles des scripts autonomes du même nom : mêmes formules,
# mêmes noms, partagées avec Data/Retouche photo.pyw (aperçu live).


def apply_denoise(image: Image.Image, *, h: float = 4, h_color: float = 4,
                   template_window: int = 7, search_window: int = 21
                   ) -> Image.Image:
    """Réduction de bruit Non-Local Means — reprise fidèle de Débruiter.py."""
    bgr = cv2.cvtColor(np.array(image.convert("RGB")), cv2.COLOR_RGB2BGR)
    denoised_bgr = cv2.fastNlMeansDenoisingColored(
        bgr, None, h=h, hColor=h_color,
        templateWindowSize=template_window, searchWindowSize=search_window)
    return Image.fromarray(cv2.cvtColor(denoised_bgr, cv2.COLOR_BGR2RGB))


def apply_sharpen(image: Image.Image, *, radius1: float = 4,
                   percent1: int = 42, radius2: float = 2,
                   percent2: int = 42) -> Image.Image:
    """Deux passes d'UnsharpMask — reprise fidèle de Améliorer netteté.py."""
    result = image.filter(
        ImageFilter.UnsharpMask(radius=radius1, percent=percent1,
                               threshold=0))
    return result.filter(
        ImageFilter.UnsharpMask(radius=radius2, percent=percent2,
                               threshold=0))


def lift_shadows(gray, lift_pct):
    """Remonte le point noir avant colorisation, sans toucher le blanc :
    gray=0 -> lift_pct/100, gray=1 -> inchangé (pied de courbe argentique).
    Éclaircit l'image dans le fichier plutôt qu'en réduisant la densité à
    l'impression, ce qui délaverait aussi les hautes lumières colorées
    (retour user). Reprise fidèle de Virage.py."""
    if lift_pct <= 0:
        return gray
    lift = lift_pct / 100.0
    return lift + (1.0 - lift) * gray


def colorize_hsl(pil_img, hue_deg, saturation_pct, shadow_lift_pct=0):
    """Convertit en niveaux de gris puis colorise en HSL à teinte/saturation
    fixes — la luminosité de chaque pixel reste celle du noir et blanc,
    exactement comme "Coloriser" dans Photoshop/Affinity (noir en L=0,
    blanc en L=1, teinte pleine au milieu). Reprise fidèle de Virage.py."""
    gray = np.asarray(pil_img.convert("L"), dtype=np.float64) / 255.0
    gray = lift_shadows(gray, shadow_lift_pct)
    hue, sat = (hue_deg % 360) / 360.0, saturation_pct / 100.0
    # LUT de 256 entrées (une par niveau de gris possible) : colorsys ne
    # traite qu'un pixel à la fois, mais teinte/saturation étant fixes ici,
    # 256 appels suffisent au lieu d'un par pixel de l'image.
    lut = np.array(
        [colorsys.hls_to_rgb(hue, level / 255.0, sat) for level in range(256)],
        dtype=np.float32) * 255.0
    indices = np.clip(np.round(gray * 255), 0, 255).astype(np.uint8)
    return Image.fromarray(lut[indices].astype(np.uint8))


def colorize_multiply(pil_img, hue_deg, saturation_pct, lightness_pct,
                      shadow_lift_pct=0):
    """Convertit en niveaux de gris puis pose une couleur unie en mode
    Multiply par-dessus — exactement un calque couleur uni HSL + mode de
    fusion "Multiplier" dans Affinity/Photoshop (résultat = gris × couleur).

    Contrairement à "Coloriser" (substitution HSL), la teinte de la couleur
    reste visible jusque dans les hautes lumières : un gris à 255 (blanc)
    multiplié par la couleur redonne la couleur elle-même, jamais du blanc
    pur — un tirage papier ancien n'est jamais neutre, même dans ses zones
    les plus claires (retour user : hautes lumières "cramées" avec l'ancienne
    méthode, besoin de plus de contrôle sur la teinte obtenue).

    Multiply ne peut qu'assombrir (résultat <= gris) : shadow_lift_pct
    remonte le point noir en amont pour compenser une image trop sombre
    (retour user), sans toucher le blanc donc sans affecter la couleur des
    hautes lumières. Reprise fidèle de Virage.py."""
    gray = np.asarray(pil_img.convert("L"), dtype=np.float64) / 255.0
    gray = lift_shadows(gray, shadow_lift_pct)
    hue, light, sat = (hue_deg % 360) / 360.0, lightness_pct / 100.0, saturation_pct / 100.0
    color_rgb = np.array(colorsys.hls_to_rgb(hue, light, sat), dtype=np.float64)
    result = gray[:, :, np.newaxis] * color_rgb[np.newaxis, np.newaxis, :]
    return Image.fromarray(np.round(result * 255).astype(np.uint8))


_LUTS_DIR = Path(__file__).resolve().parent / "LUTs"


def list_cube_luts() -> list[str]:
    """Noms de fichiers .cube présents dans Data/LUTs, triés — la liste
    proposée par Retouche photo.pyw suit donc le contenu du dossier sans
    rien à déclarer ailleurs (retour user : LUTs déposés à la volée)."""
    if not _LUTS_DIR.is_dir():
        return []
    return sorted(p.name for p in _LUTS_DIR.glob("*.cube"))


@functools.lru_cache(maxsize=8)
def _load_cube_lut(name: str):
    """Parse un LUT 3D .cube (Adobe/DaVinci Resolve) en table
    (size, size, size, 3) indexée [b, g, r] — le fichier liste les valeurs
    avec l'indice rouge variant le plus vite, ce qui correspond à l'ordre
    C d'un reshape (N, N, N, 3) une fois les axes nommés (bleu, vert,
    rouge). Mis en cache par nom de fichier : un LUT ne change pas entre
    deux images d'un même lot."""
    size = None
    domain_min = np.zeros(3, dtype=np.float32)
    domain_max = np.ones(3, dtype=np.float32)
    values = []
    # utf-8-sig : plusieurs LUTs du commerce (export Adobe/Windows) sont
    # sauvegardés avec un BOM, qui masquait sinon le mot-clé LUT_3D_SIZE
    # sur la première ligne et faisait échouer le parsing en silence
    # (retour user : aucun effet visible, aucune erreur).
    with open(_LUTS_DIR / name, "r", encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or line.startswith("TITLE"):
                continue
            if line.startswith("LUT_3D_SIZE"):
                size = int(line.split()[-1])
            elif line.startswith("DOMAIN_MIN"):
                domain_min = np.array(line.split()[1:4], dtype=np.float32)
            elif line.startswith("DOMAIN_MAX"):
                domain_max = np.array(line.split()[1:4], dtype=np.float32)
            else:
                parts = line.split()
                if len(parts) == 3:
                    values.append([float(v) for v in parts])
    if not size or len(values) != size ** 3:
        raise ValueError(f"LUT .cube invalide ou incomplet : {name}")
    table = np.array(values, dtype=np.float32).reshape(size, size, size, 3)
    return table, domain_min, domain_max, size


def apply_cube_lut(pil_img: Image.Image, lut_name: str,
                   intensity: float = 100.0) -> Image.Image:
    """Applique un LUT 3D .cube par interpolation trilinéaire, mélangé à
    l'image d'origine selon `intensity` (0-100 %, comme un calque LUT
    d'opacité réduite). Silencieusement sans effet si `lut_name` est vide
    ou introuvable (fichier déplacé/supprimé entre deux lancements)."""
    if not lut_name or intensity <= 0:
        return pil_img
    try:
        table, domain_min, domain_max, size = _load_cube_lut(lut_name)
    except (OSError, ValueError):
        return pil_img

    amount = np.clip(intensity, 0.0, 100.0) / 100.0
    if np.all(domain_min == 0) and np.all(domain_max == 1):
        # Même trilinéaire, en C (Pillow) : ~20× plus rapide que numpy,
        # l'aperçu ne patine plus avec un LUT actif (retour user).
        src = pil_img.convert("RGB")
        mapped = src.filter(ImageFilter.Color3DLUT(
            size, table.reshape(-1, 3).tolist()))
        return Image.blend(src, mapped, float(amount))

    rgb = np.asarray(pil_img.convert("RGB"), dtype=np.float32) / 255.0
    span = np.maximum(domain_max - domain_min, 1e-6)
    coord = np.clip((rgb - domain_min) / span, 0.0, 1.0) * (size - 1)
    i0 = np.floor(coord).astype(np.int32)
    i1 = np.minimum(i0 + 1, size - 1)
    frac = coord - i0
    r0, g0, b0 = i0[..., 0], i0[..., 1], i0[..., 2]
    r1, g1, b1 = i1[..., 0], i1[..., 1], i1[..., 2]
    fr, fg, fb = frac[..., 0:1], frac[..., 1:2], frac[..., 2:3]

    def corner(bi, gi, ri):
        return table[bi, gi, ri]

    c00 = corner(b0, g0, r0) * (1 - fr) + corner(b0, g0, r1) * fr
    c10 = corner(b0, g1, r0) * (1 - fr) + corner(b0, g1, r1) * fr
    c01 = corner(b1, g0, r0) * (1 - fr) + corner(b1, g0, r1) * fr
    c11 = corner(b1, g1, r0) * (1 - fr) + corner(b1, g1, r1) * fr
    c0 = c00 * (1 - fg) + c10 * fg
    c1 = c01 * (1 - fg) + c11 * fg
    mapped = c0 * (1 - fb) + c1 * fb

    blended = rgb * (1 - amount) + mapped * amount
    return Image.fromarray((np.clip(blended, 0.0, 1.0) * 255).astype(np.uint8))


def add_chromatic_aberration(pil_img: Image.Image, strength: float,
                             axial_ratio: float = 0.15) -> Image.Image:
    """Aberration chromatique radiale + axiale : R agrandi, B rétréci, G =
    référence. Reprise fidèle de Grain pellicule.py.

    strength    : intensité en % de la diagonale (0.3 = subtil · 1.0 =
                  prononcé · 2.0 = fort)
    axial_ratio : part de translation uniforme ajoutée (0 = purement
                  radial, 0.15 = subtil au centre)
    """
    if strength <= 0:
        return pil_img
    img = np.array(pil_img, dtype=np.float32) / 255.0
    h, w = img.shape[:2]
    cy, cx = h / 2.0, w / 2.0

    scale = strength / 100.0
    scale_r = 1.0 + scale
    scale_b = max(1e-6, 1.0 - scale)

    y_grid, x_grid = np.mgrid[0:h, 0:w].astype(np.float32)
    dx = x_grid - cx
    dy = y_grid - cy

    axial = strength / 100.0 * min(h, w) * axial_ratio

    map_x_r = (cx + dx / scale_r + axial).astype(np.float32)
    map_y_r = (cy + dy / scale_r + axial).astype(np.float32)
    map_x_b = (cx + dx / scale_b - axial).astype(np.float32)
    map_y_b = (cy + dy / scale_b - axial).astype(np.float32)

    r = cv2.remap(img[:, :, 0], map_x_r, map_y_r, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    g = img[:, :, 1]
    b = cv2.remap(img[:, :, 2], map_x_b, map_y_b, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)

    result = np.clip(np.stack([r, g, b], axis=-1), 0.0, 1.0)
    return Image.fromarray((result * 255).astype(np.uint8))


def add_desaturate_extremes(
    pil_img: Image.Image,
    shadow_threshold: float,
    shadow_intensity: float,
    highlight_threshold: float,
    highlight_intensity: float,
    midtone_boost: float = 0.0,
) -> Image.Image:
    """Désature les ombres/HL et booste optionnellement la saturation des
    mi-tons. Reprise fidèle de Grain pellicule.py.

    shadow_threshold    : luma en dessous duquel les ombres sont désaturées
                          (ex. 0.25)
    shadow_intensity    : force de la désaturation dans les ombres (0.0–1.0)
    highlight_threshold : luma au-dessus duquel les hautes lumières sont
                          désaturées (ex. 0.85)
    highlight_intensity : force de la désaturation dans les hautes
                          lumières (0.0–1.0)
    midtone_boost       : saturation supplémentaire en mi-tons (0 = aucun,
                          0.3 = prononcé)
    """
    img = np.array(pil_img, dtype=np.float32) / 255.0
    luma = 0.299 * img[:, :, 0] + 0.587 * img[:, :, 1] + 0.114 * img[:, :, 2]
    gray = np.stack([luma, luma, luma], axis=-1)

    # Masque doux pour les ombres : 1.0 en luma=0, 0.0 au seuil
    shadow_mask = np.clip(1.0 - luma / max(1e-6, shadow_threshold), 0.0, 1.0)[:, :, np.newaxis]
    # Masque doux pour les hautes lumières : 0.0 au seuil, 1.0 en luma=1
    highlight_mask = np.clip(
        (luma - highlight_threshold) / max(1e-6, 1.0 - highlight_threshold), 0.0, 1.0
    )[:, :, np.newaxis]

    result = img + (gray - img) * shadow_mask * shadow_intensity
    result = result + (gray - result) * highlight_mask * highlight_intensity

    if midtone_boost > 0:
        # Masque mi-tons = (1 - shadow_mask) × (1 - highlight_mask) :
        # vaut 1 entre les deux seuils, retombe à 0 aux extrêmes.
        midtone_mask = (1.0 - shadow_mask) * (1.0 - highlight_mask)
        result = result + (result - gray) * midtone_mask * midtone_boost

    return Image.fromarray((np.clip(result, 0.0, 1.0) * 255).astype(np.uint8))


_GRAIN_CACHE = {}


def _make_grain(amount, color_ratio, chroma_shift, size_px, grain_h, grain_w,
                w, h, out_w, out_h):
    """Champ de grain (out_h, out_w, 3) — cf. add_film_grain."""
    rng = np.random.default_rng()
    grain_mono = rng.normal(0.0, amount, (grain_h, grain_w, 1)).astype(np.float32)

    if chroma_shift > 0.0:
        # Couches d'émulsion indépendantes : grain distinct par canal,
        # chacun agrandi séparément
        gr = cv2.resize(rng.normal(0.0, amount, (grain_h, grain_w)).astype(np.float32), (w, h), interpolation=cv2.INTER_CUBIC)
        gg = cv2.resize(rng.normal(0.0, amount, (grain_h, grain_w)).astype(np.float32), (w, h), interpolation=cv2.INTER_CUBIC)
        gb = cv2.resize(rng.normal(0.0, amount, (grain_h, grain_w)).astype(np.float32), (w, h), interpolation=cv2.INTER_CUBIC)
        # Décalage diagonal opposé entre R et B (G = référence)
        shift = round(chroma_shift * size_px)
        if shift > 0:
            gr = np.roll(gr, shift=( shift,  shift), axis=(0, 1))
            gb = np.roll(gb, shift=(-shift, -shift), axis=(0, 1))
        mono_full = cv2.resize(grain_mono[:, :, 0], (w, h), interpolation=cv2.INTER_CUBIC)
        mono_w = 1.0 - color_ratio
        grain = np.stack([
            mono_full * mono_w + gr * color_ratio,
            mono_full * mono_w + gg * color_ratio,
            mono_full * mono_w + gb * color_ratio,
        ], axis=-1)
    else:
        grain_color = rng.normal(0.0, amount, (grain_h, grain_w, 3)).astype(np.float32)
        grain_small = np.repeat(grain_mono, 3, axis=2) * (1.0 - color_ratio) + grain_color * color_ratio
        grain = cv2.resize(grain_small, (w, h), interpolation=cv2.INTER_CUBIC)
    if (w, h) != (out_w, out_h):
        grain = cv2.resize(grain, (out_w, out_h),
                           interpolation=cv2.INTER_AREA)

    return grain


def add_film_grain(
    pil_img: Image.Image,
    amount: float,
    size: float,
    color_ratio: float,
    shadow_boost: float,
    floor: float,
    chroma_shift: float = 0.0,
    ref_size=None,
) -> Image.Image:
    """Applique un grain argentique simulé à une image PIL RGB. Reprise
    fidèle de Grain pellicule.py.

    chroma_shift > 0 : grain indépendant par canal R/G/B avec décalage
    spatial, simulant le désalignement physique des couches d'émulsion
    argentique.

    ref_size (largeur, hauteur du plein format) : aperçu sur proxy. La
    grille de grain est celle du plein format, agrandie à ≤ 2× le proxy
    puis moyennée (INTER_AREA) à sa taille — le grain affiché est celui
    du fichier final réduit, pas un grain plus gros/plus fort propre au
    proxy (retour user : aperçu pour l'impression).
    """
    img = np.array(pil_img, dtype=np.float32) / 255.0
    out_h, out_w = img.shape[:2]
    h, w = out_h, out_w
    ref_w, ref_h = ref_size or (out_w, out_h)
    if ref_w > out_w:
        f = min(1.0, 2.0 * out_w / ref_w)
        w, h = max(1, round(ref_w * f)), max(1, round(ref_h * f))
    else:
        f = 1.0

    size_px_ref = max(1.0, size / 100.0 * min(ref_h, ref_w))
    size_px = size_px_ref * f
    grain_h = max(1, round(ref_h / size_px_ref))
    grain_w = max(1, round(ref_w / size_px_ref))

    # Grille de grain gardée tant que réglages et tailles ne bougent pas :
    # l'aperçu ne la régénère plus à chaque geste (retour user : lent), et
    # le grain ne scintille plus d'un rendu à l'autre.
    cache_key = (amount, size, color_ratio, chroma_shift, out_w, out_h,
                 ref_w, ref_h)
    grain = _GRAIN_CACHE.get(cache_key)
    if grain is None:
        grain = _make_grain(amount, color_ratio, chroma_shift, size_px,
                            grain_h, grain_w, w, h, out_w, out_h)
        if len(_GRAIN_CACHE) > 8:
            _GRAIN_CACHE.clear()
        _GRAIN_CACHE[cache_key] = grain

    luma = (0.299 * img[:, :, 0] + 0.587 * img[:, :, 1] + 0.114 * img[:, :, 2])
    luma = (0.299 * img[:, :, 0] + 0.587 * img[:, :, 1] + 0.114 * img[:, :, 2])
    # Parabole centrée sur les mi-tons avec plancher : peak à luma=0.5 (×1.0),
    # ombres/hautes lumières à floor — grain présent partout mais atténué
    # aux extrêmes
    weight = floor + (1.0 - floor) * np.clip(4.0 * luma * (1.0 - luma), 0.0, 1.0) ** shadow_boost
    weight = weight[:, :, np.newaxis]

    result = np.clip(img + grain * weight, 0.0, 1.0)
    return Image.fromarray((result * 255).astype(np.uint8))


def add_halation(
    pil_img: Image.Image,
    threshold: float,
    radius: float,
    intensity: float,
    red_shift: float,
) -> Image.Image:
    """Halo rougeâtre autour des hautes lumières (rebond de lumière sur la
    base du film). Reprise fidèle de Grain pellicule.py.

    radius est exprimé en % de la plus petite dimension de l'image
    (ex. 5 = 5 %). Blend mode Screen : img + h - img·h — jamais de
    clipping sur les HL déjà proches de 1.0.
    """
    img = np.array(pil_img, dtype=np.float32) / 255.0
    h, w = img.shape[:2]
    luma = 0.299 * img[:, :, 0] + 0.587 * img[:, :, 1] + 0.114 * img[:, :, 2]

    # Masque doux au-dessus du seuil
    mask = np.clip((luma - threshold) / max(1e-6, 1.0 - threshold), 0.0, 1.0)

    # Layer de halo basé sur le masque seul (pas img*mask) : la lumière
    # réfléchie par la base du film est indépendante des pixels sombres
    # environnants.
    halo = np.stack([
        np.clip(mask * (1.0 + red_shift), 0.0, 1.0),         # canal R boosté
        mask * max(0.0, 1.0 - red_shift * 0.2),              # canal G légèrement réduit
        mask * max(0.0, 1.0 - red_shift * 0.6),              # canal B atténué
    ], axis=-1).astype(np.float32)

    # Sigma en pixels (radius = % de la plus petite dim).
    # On floute à résolution réduite (effet basse fréquence) pour la
    # vitesse : on cible sigma ~20px dans l'espace réduit, puis on remonte.
    sigma = max(1.0, radius / 100.0 * min(h, w))
    scale = min(1.0, 20.0 / sigma)
    if scale < 1.0:
        sh, sw = max(1, int(h * scale)), max(1, int(w * scale))
        halo_s = cv2.resize(halo, (sw, sh), interpolation=cv2.INTER_AREA)
        halo_s = cv2.GaussianBlur(halo_s, (0, 0), sigmaX=sigma * scale, sigmaY=sigma * scale)
        blurred = cv2.resize(halo_s, (w, h), interpolation=cv2.INTER_LINEAR).astype(np.float32)
    else:
        blurred = cv2.GaussianBlur(halo, (0, 0), sigmaX=sigma, sigmaY=sigma)

    # Screen : img + h - img·h  (jamais de clipping — pixel à 0.95 avec
    # halo 0.15 donne 0.9575 au lieu de 1.10 en additif ; sur luma=0 le
    # halo s'exprime pleinement)
    halo = blurred * intensity
    result = np.clip(img + halo - img * halo, 0.0, 1.0)
    return Image.fromarray((result * 255).astype(np.uint8))


def add_bloom(
    pil_img: Image.Image,
    radius: float,
    intensity: float,
) -> Image.Image:
    """Glow général par superposition de l'image floutée en mode Soft
    Light. Reprise fidèle de Grain pellicule.py.

    radius est exprimé en % de la plus petite dimension de l'image
    (ex. 6 = 6 %). Soft Light renforce le contraste et la saturation
    perçue — effect argentique prononcé. La courbe (shoulder) permet
    d'atténuer a posteriori quand l'effet est trop marqué.
    """
    img = np.array(pil_img, dtype=np.float32) / 255.0
    h, w = img.shape[:2]
    sigma = max(1.0, radius / 100.0 * min(h, w))
    scale = min(1.0, 20.0 / sigma)
    if scale < 1.0:
        sh, sw = max(1, int(h * scale)), max(1, int(w * scale))
        img_s = cv2.resize(img, (sw, sh), interpolation=cv2.INTER_AREA)
        img_s = cv2.GaussianBlur(img_s, (0, 0), sigmaX=sigma * scale, sigmaY=sigma * scale)
        blurred = cv2.resize(img_s, (w, h), interpolation=cv2.INTER_LINEAR).astype(np.float32)
    else:
        blurred = cv2.GaussianBlur(img, (0, 0), sigmaX=sigma, sigmaY=sigma).astype(np.float32)
    # Soft Light (Photoshop)
    D = np.where(img <= 0.25,
                 ((16.0 * img - 12.0) * img + 4.0) * img,
                 np.sqrt(np.clip(img, 0.0, 1.0)))
    soft = np.where(blurred <= 0.5,
                    img - (1.0 - 2.0 * blurred) * img * (1.0 - img),
                    img + (2.0 * blurred - 1.0) * (D - img))
    result = img * (1.0 - intensity) + np.clip(soft, 0.0, 1.0) * intensity
    return Image.fromarray((np.clip(result, 0.0, 1.0) * 255).astype(np.uint8))


# ── Effets « Luminar » : Structure, Vignette, Mystique, Brume, Rayons ────
def _blur_pct(arr, radius_pct, min_sigma=20.0):
    """Flou gaussien d'un rayon en % de la petite dimension, calculé en
    basse résolution au-delà de ~min_sigma px de sigma (comme add_bloom)."""
    h, w = arr.shape[:2]
    sigma = max(0.5, radius_pct / 100.0 * min(h, w))
    scale = min(1.0, min_sigma / sigma)
    arr = arr.astype(np.float32, copy=False)
    if scale >= 1.0:
        return cv2.GaussianBlur(arr, (0, 0), sigma)
    sh, sw = max(1, int(h * scale)), max(1, int(w * scale))
    small = cv2.resize(arr, (sw, sh), interpolation=cv2.INTER_AREA)
    small = cv2.GaussianBlur(small, (0, 0), sigma * scale)
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)


def _gblur(arr, sigma, min_sigma=12.0):
    """GaussianBlur en basse résolution au-delà de ~min_sigma px."""
    h, w = arr.shape[:2]
    scale = min(1.0, min_sigma / max(sigma, 1e-3))
    arr = arr.astype(np.float32, copy=False)
    if scale >= 0.8:
        return cv2.GaussianBlur(arr, (0, 0), sigma)
    sh, sw = max(1, int(h * scale)), max(1, int(w * scale))
    small = cv2.resize(arr, (sw, sh), interpolation=cv2.INTER_AREA)
    small = cv2.GaussianBlur(small, (0, 0), sigma * scale)
    return cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)


def _luma(img):
    return 0.299 * img[..., 0] + 0.587 * img[..., 1] + 0.114 * img[..., 2]


def _to_pil(img):
    return Image.fromarray((np.clip(img, 0.0, 1.0) * 255 + 0.5)
                           .astype(np.uint8))


def add_structure(pil_img, amount, radius):
    """Micro-contraste local sur la luminance, ménageant ombres et hautes
    lumières (pas d'effet HDR). amount : -100..100 ; radius : % (0.2-5)."""
    img = np.asarray(pil_img.convert("RGB"), np.float32) / 255.0
    luma = _luma(img)
    detail = luma - _blur_pct(luma, radius)
    mid = 1.0 - np.abs(luma * 2.0 - 1.0) ** 2  # mi-tons favorisés
    gain = amount / 100.0 * 1.6
    out = img + (gain * detail * mid)[..., None]
    return _to_pil(out)


def add_vignette(pil_img, amount, size, feather, roundness=50.0):
    """Assombrit (amount < 0) ou éclaircit (> 0) les bords. size : % de la
    zone épargnée ; feather : douceur 0-100 ; roundness : 0 = suit le
    cadre, 100 = cercle."""
    img = np.asarray(pil_img.convert("RGB"), np.float32) / 255.0
    h, w = img.shape[:2]
    ys, xs = np.ogrid[-1:1:complex(0, h), -1:1:complex(0, w)]
    r = roundness / 100.0
    big = max(h, w)
    ax = (1 - r) + r * w / big
    ay = (1 - r) + r * h / big
    d = np.sqrt((xs * ax) ** 2 + (ys * ay) ** 2) / math.sqrt(2)
    inner = size / 100.0
    soft = max(0.02, feather / 100.0)
    m = np.clip((d - inner * (1 - soft)) / max(1e-3, 1 - inner * (1 - soft)),
                0.0, 1.0)
    m = m * m * (3 - 2 * m)
    a = amount / 100.0
    if a < 0:
        out = img * (1.0 + a * m)[..., None]
    else:
        out = img + (1.0 - img) * (a * m)[..., None]
    return _to_pil(out)


def add_mystical(pil_img, amount, softness, shadows):
    """Lueur rêveuse type « Mystical » : copie floutée en Soft Light +
    Screen (éclat doux, détails gardés), ombres approfondies et
    saturation légère. amount 0-1, softness % (1-30), shadows 0-1."""
    img = np.asarray(pil_img.convert("RGB"), np.float32) / 255.0
    blur = _blur_pct(img, softness)
    soft = np.where(blur <= 0.5,
                    img - (1 - 2 * blur) * img * (1 - img),
                    img + (2 * blur - 1) * (np.sqrt(img) - img))
    screen = 1 - (1 - img) * (1 - blur * 0.6)
    dreamy = soft * 0.6 + screen * 0.4
    luma = _luma(img)[..., None]
    dreamy = dreamy * (1 - shadows * 0.5 * (1 - luma) ** 2)
    g = _luma(dreamy)[..., None]
    dreamy = g + (dreamy - g) * (1 + 0.25 * amount)
    out = img + (dreamy - img) * amount
    return _to_pil(out)


def add_detail(pil_img, source, small, medium, large, protect):
    """Rend les détails perdus par les effets rêveurs : contraste local
    à trois tailles, lu sur `source` (la photo avant ces effets).
    Curseurs 0-100 ; protect épargne les zones lisses (peau, bruit)."""
    img = np.asarray(pil_img.convert("RGB"), np.float32) / 255.0
    prev = _luma(np.asarray(source.convert("RGB"), np.float32) / 255.0)
    add = np.zeros_like(prev)
    for amount, radius, top in ((small, 0.12, 0.5), (medium, 0.6, 0.3),
                                (large, 3.0, 0.12)):
        blur = _blur_pct(prev, radius)
        band, prev = prev - blur, blur
        if amount:
            t2 = (protect / 100.0 * 0.05) ** 2
            keep = band * band / (band * band + t2 + 1e-9)
            # Écarts au-delà de `top` atténués : pas de halo au bord.
            add += amount / 100.0 * 2.0 * keep * band / (
                1 + (band / top) ** 2)
    luma = _luma(img)
    room = np.clip(4 * luma * (1 - luma), 0, 1) ** 0.5  # ni noir ni blanc
    return _to_pil(img + (add * room)[..., None])


def add_dramatic(pil_img, amount, contrast, brightness, saturation):
    """Rendu brut et cinéma type « Dramatic » de Luminar : grands écarts
    de lumière tassés, relief local poussé, couleurs éteintes.
    amount et contrast 0-100, brightness et saturation -100..100."""
    img = np.asarray(pil_img.convert("RGB"), np.float32) / 255.0
    luma = _luma(img)
    side = min(luma.shape)
    # Bases qui suivent les contours : pas de halo autour des sujets.
    fine = _guided_fast(luma, max(1.0, side * 0.004), 0.002)
    wide = _guided_fast(luma, max(2.0, side * 0.03), 0.02)
    # Hautes lumières et ombres ramenées vers les mi-tons.
    tone = np.clip(wide + 0.35 * (0.45 - wide) * np.abs(2 * wide - 0.9),
                   0, 1) ** (2.0 ** (-brightness / 100.0))
    c = contrast / 100.0
    room = np.clip(4 * tone * (1 - tone), 0, 1) ** 0.5  # ni noir ni blanc
    grey = tone + (luma - wide) + c * room * (
        1.8 * (fine - wide) + 1.2 * (luma - fine))
    grey = np.clip(grey, 0, 1)
    ratio = np.clip(grey / np.maximum(luma, 0.02), 0, 1.6)
    res = grey[..., None] + (img - luma[..., None]) * (
        ratio * (1 + saturation / 100.0))[..., None]
    return _to_pil(img + (res - img) * (amount / 100.0))


_DEPTH_URLS = {
    "small": "https://huggingface.co/onnx-community/"
             "depth-anything-v2-small/resolve/main/onnx/"
             "model_quantized.onnx",
    "base": "https://huggingface.co/onnx-community/"
            "depth-anything-v2-base/resolve/main/onnx/"
            "model_quantized.onnx"}
_depth_state = {"session": {}, "cache": []}
# Part de l'égalisation par rang dans l'étagement hors ciel (0 = aucune).
_DEPTH_EQ = 0.5


def _depth_session(kind="small"):
    """Session Depth Anything V2 (small 27 Mo, base 100 Mo pour le mode
    qualité), téléchargée au premier usage dans ~/.cache/hub_models."""
    if kind not in _depth_state["session"]:
        import onnxruntime
        import urllib.request
        path = os.path.join(os.path.expanduser("~"), ".cache",
                            "hub_models",
                            f"depth_anything_v2_{kind}_q.onnx")
        if not os.path.exists(path):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".part"
            urllib.request.urlretrieve(_DEPTH_URLS[kind], tmp)
            os.replace(tmp, path)
        _depth_state["session"][kind] = onnxruntime.InferenceSession(
            path, providers=["CPUExecutionProvider"])
    return _depth_state["session"][kind]


def _depth_rough(img):
    """Éloignement estimé sans IA : zones floues / peu détaillées = loin
    (arrière-plan, bokeh, ciel), un peu de dégradé vertical en plus."""
    luma = _luma(img)
    detail = np.abs(luma - _blur_pct(luma, 0.4))
    detail = _blur_pct(detail, 4)
    detail /= max(1e-4, float(np.percentile(detail, 97)))
    h = img.shape[0]
    ramp = np.linspace(1.0, 0.0, h, dtype=np.float32)[:, None]
    far = 0.75 * (1 - np.clip(detail, 0, 1)) + 0.25 * ramp
    return np.clip(_blur_pct(far, 2), 0, 1)


def _guided(guide, src, r, eps=1e-3):
    """Filtre guidé : recale les bords de src sur ceux de la photo."""
    box = lambda a: cv2.boxFilter(a, -1, (r, r))  # noqa: E731
    mg, ms = box(guide), box(src)
    a = (box(guide * src) - mg * ms) / (box(guide * guide) - mg * mg + eps)
    b = ms - a * mg
    return box(a) * guide + box(b)


def _disparity(img, size, kind):
    """Disparité brute (grand = proche) à la taille d'entrée `size`."""
    sess = _depth_session(kind)
    h, w = img.shape[:2]
    k = float(size) / max(h, w)
    th = max(14, int(round(h * k / 14)) * 14)
    tw = max(14, int(round(w * k / 14)) * 14)
    x = cv2.resize(img, (tw, th), interpolation=cv2.INTER_AREA)
    x = (x - np.array([0.485, 0.456, 0.406], np.float32)) \
        / np.array([0.229, 0.224, 0.225], np.float32)
    x = x.transpose(2, 0, 1)[None].astype(np.float32)
    d = sess.run(None, {sess.get_inputs()[0].name: x})[0][0]
    return d.astype(np.float32)


def _depth_precise(img, quality=False):
    """Éloignement IA 0..1 à la résolution du modèle (passe 518 px ;
    qualité : modèle base). Mise à la taille : _depth_fit."""
    # ponytail: l'ancienne passe fine 742/1036 px triplait le temps
    # (22 s -> 6 s sur le Pi) pour un écart invisible après recalage.
    kind = "base" if quality else "small"
    d = g = _disparity(img, 518, kind)
    # Étagement calé sur les valeurs courantes, pas sur un point isolé ;
    # le ciel (disparité minimale) part au plus loin.
    lo, hi = np.percentile(d, (2, 99))
    d = np.clip((d - lo) / max(1e-6, hi - lo), 0, 1)
    # Le modèle donne une disparité (~1/distance) : on repasse en
    # distance, en log, sinon tout le lointain (îlot, montagnes) finit
    # au même blanc et la perspective disparaît.
    d = np.log(1.0 / (d + 0.005))
    # Ciel = disparité quasi nulle : mis au plus loin ; le reste
    # s'étale sur 0..0.92 pour ne pas être écrasé dans le noir par le
    # ciel.
    sky = np.zeros(d.shape, bool)
    if quality:
        gn = np.clip((g - lo) / max(1e-6, hi - lo), 0, 1)
        # Le modèle met parfois le ciel à mi-distance : on prend la
        # valeur du haut de l'image comme référence de ciel.
        # Ciel déjà ~0 : seuil absolu très bas, sinon le lointain
        # brumeux (disparité minuscule) passerait pour du ciel.
        # ponytail: heuristique sur le haut de l'image ; modèle de
        # segmentation du ciel si elle rate encore.
        ref = float(np.median(gn[:max(2, gn.shape[0] // 40)]))
        sky = gn < (min(0.35, ref + 0.04) if ref > 0.05 else 0.004)
    ground = d[~sky] if (~sky).sum() > 100 else d.ravel()
    a, b = np.percentile(ground, (1, 99.5))
    # Gamma 0.6 : étire le proche (avant / arrière d'un bâtiment séparés).
    lin = np.clip((d - a) / max(1e-6, b - a), 0, 1) ** 0.6
    # Égalisation partielle hors ciel : les plans peu représentés ne
    # restent pas écrasés dans une seule teinte.
    gs = np.sort(ground)
    rank = np.interp(d, gs, np.linspace(0, 1, gs.size, dtype=np.float32))
    d = ((1 - _DEPTH_EQ) * lin + _DEPTH_EQ * rank).astype(np.float32) * 0.92
    d[sky] = 1.0
    return d


def _depth_fit(img, d, quality=True):
    """Carte d (résolution du modèle) mise à la taille de img ; en
    qualité, bords recalés sur la photo à ~2500 px (filtre guidé)."""
    h, w = img.shape[:2]
    far = cv2.resize(d, (w, h), interpolation=cv2.INTER_CUBIC)
    if quality:
        g = _luma(img)
        sc = min(1.0, 2500.0 / max(g.shape))
        if sc < 1:
            g = cv2.resize(g, None, fx=sc, fy=sc,
                           interpolation=cv2.INTER_AREA)
        f = cv2.resize(far, (g.shape[1], g.shape[0]),
                       interpolation=cv2.INTER_AREA)
        r = max(3, int(max(g.shape) / 250)) | 1
        f = _guided(g, f, r, 4e-4)
        far = cv2.resize(f, (w, h), interpolation=cv2.INTER_LINEAR)
    return np.clip(far, 0, 1)


# Appelé (sans argument) avant un calcul de carte : voile de l'interface.
on_depth = None

# Un seul calcul IA à la fois : deux en parallèle (vignette + rendu)
# saturent la mémoire du Pi.
_depth_lock = threading.Lock()


def _depth_find(img):
    """Entrée du cache pour cette photo, quelle que soit sa taille :
    vignette 16x16 et proportions quasi identiques (proxy, aperçu
    réduit et export partagent l'inférence). Une carte calculée sur
    une image plus petite que l'entrée du modèle ne sert pas pour une
    plus grande."""
    h, w = img.shape[:2]
    thumb = cv2.resize(img, (16, 16), interpolation=cv2.INTER_AREA)
    res = min(518, max(h, w))
    for e in tuple(_depth_state["cache"]):
        if (abs(e["ratio"] - w / h) < 0.01 and e["res"] >= res
                and float(np.abs(e["thumb"] - thumb).max()) < 0.01):
            return e
    return {"ratio": w / h, "res": max(h, w), "thumb": thumb}


def depth_map(img, precise=0):
    """Carte d'éloignement 0 (proche) .. 1 (loin) d'une image float RGB.
    L'inférence est mise en cache par contenu, à la résolution du
    modèle ; seule la mise à la taille est refaite. Repli sur
    l'estimation si le modèle échoue."""
    # ponytail: seul le mode qualité sert (retour user) ; le paramètre
    # reste pour les anciens préréglages.
    pin = _depth_state.get("pin")
    if pin is not None and abs(pin.shape[1] / pin.shape[0]
                               - img.shape[1] / img.shape[0]) < 0.01:
        return cv2.resize(pin, (img.shape[1], img.shape[0]),
                          interpolation=cv2.INTER_LINEAR)
    return _depth_infer(img)


def _depth_infer(img):
    """depth_map sans la carte épinglée : inférence en cache."""
    e = _depth_find(img)
    if "d" not in e:
        # Verrou pour l'inférence seulement ; la carte a pu être
        # calculée par l'autre fil pendant l'attente.
        with _depth_lock:
            e = _depth_find(img)
            if "d" not in e:
                if on_depth:
                    on_depth()
                try:
                    e["d"], e["ai"] = _depth_precise(img, True), True
                except Exception as exc:
                    print(f"Profondeur IA indisponible : {exc}")
                    e["d"], e["ai"] = _depth_rough(img), False
                cache = _depth_state["cache"]
                cache[:] = [c for c in cache if not (
                    abs(c["ratio"] - e["ratio"]) < 0.01
                    and float(np.abs(c["thumb"] - e["thumb"]).max())
                    < 0.01)][-5:] + [e]
    return _depth_fit(img, e["d"], e["ai"])


def _roughness(img, shape):
    """0 lisse (eau, champ, route) .. 1 texturé (toits, arbres) : la
    brume se pose d'abord sur ce qui est plat et bas."""
    g = cv2.resize(np.asarray(img.convert("L"), np.float32),
                   shape[::-1], interpolation=cv2.INTER_AREA)
    e = np.abs(cv2.Laplacian(g, cv2.CV_32F, ksize=3))
    e = cv2.GaussianBlur(e, (0, 0), max(2.0, shape[1] * 0.006))
    return np.clip(e / max(1e-3, float(np.percentile(e, 90))), 0, 1)


def brume_mask(d, a, img=None):
    """Masque 0..1 de la Brume à la taille de la carte d (≤ 1280 px) :
    hauteur au-dessus du sol, zone de profondeur, trous. Tout suit le
    pavé sx/sy : une volute déplacée garde sa forme. img : la brume
    suit le plat (eau, prés) plutôt que les toits."""
    soft = max(0.01, a.get("zone_soft", 100) / 200)
    m = np.ones(d.shape, np.float32)
    rough = 0 if img is None else _roughness(img, d.shape)
    if a.get("height", 100) < 100:
        # 0 = rien, petites valeurs = fine nappe au ras du sol.
        eye = eye_level_height(
            d, horizon=float(a.get("horizon", 0)),
            tilt=float(a.get("horizon_tilt", 0)))
        # Nappe au sol (nuage dense, bords nets) : toujours ; la vue à
        # hauteur d'œil s'y ajoute (sinon simple voile sur les vues
        # en hauteur comme la 2773).
        top = a["height"] / 100 * (1 + soft / 2) - soft / 2
        ht = ground_height(d) + 0.15 * rough
        gnd = np.clip(0.5 + (top - ht) / soft, 0, 1)
        if eye is None:
            m *= gnd
        else:
            # Photo à hauteur d'homme : Hauteur 25 = l'œil, au-delà
            # l'appareil est dans la brume.
            ef = eye_fog(eye + 0.3 * rough * (eye < 1), a["height"] / 25,
                         soft)
            # Œil au ras de la nappe : le rayon la frôle à l'horizon,
            # d'où une marche nette ; Contour l'adoucit verticalement.
            sig = max(2.0, soft * 0.15 * d.shape[0])
            m *= np.maximum(gnd, cv2.GaussianBlur(ef, (1, 0), sigmaX=0.1,
                                                 sigmaY=sig))
    if a.get("zone_w", 100) < 100:
        m *= np.clip(1 - (np.abs(d - a.get("zone", 0.5))
                          - a["zone_w"] / 200) / soft, 0, 1)
    sx, sy = float(a.get("sx", 0)), float(a.get("sy", 0))
    if sx or sy:
        m = _parallax_shift(m, sx, sy, d, cv2.BORDER_REPLICATE)
    holes = float(a.get("holes", 0))
    if holes > 0:
        # Irrégularité : la nappe se casse en amas entiers posés au sol.
        m = m * (1 - holes + holes * _clumps(d, a, soft))
    return m


def _clumps(d, a, soft, fov=60.0, steps=90):
    """Amas en volume : champ de hauteur de nuages posé sur un sol
    plan (bruit 3 octaves x bruit de paquets), traversé par un rayon
    par pixel. Perspective, parallaxe et occlusion par la scène
    (zs < Z : l'objet passe devant) viennent de la géométrie."""
    H, W = d.shape
    k = min(1.0, 260.0 / max(H, W))
    h, w = max(8, int(H * k)), max(8, int(W * k))
    f = cv2.resize(d.astype(np.float32), (w, h),
                   interpolation=cv2.INTER_AREA)
    # Profondeur lissée mais bords gardés : la brume bute net sur les
    # silhouettes.
    f = cv2.bilateralFilter(np.clip(f, 0, 1), 7, 0.08, 5)
    zs = np.exp(np.clip(f, 0, 1) * math.log(80.0))
    foc = 0.5 * w / math.tan(math.radians(fov) / 2)
    hz = float(a.get("horizon", 0) or 0)
    yh = (hz / 100.0 if hz else 0.4) * h
    seed = int(a.get("seed", 0))
    N = 512
    holes = float(a.get("holes", 0))
    # Sous-bruit : le détail du nuage (5 octaves, du gros au fin).
    det = sum(g * _cloud_noise(N, N, sz, 61 + seed + q)
              for q, (sz, g) in enumerate(((28.0, 1.0), (14.0, 0.55),
                                           (7.0, 0.3), (3.5, 0.17),
                                           (1.8, 0.1))))
    det = (det - det.min()) / max(1e-6, np.ptp(det))
    # Bruit-masque : de grandes plaques qui découpent la nappe.
    mk = _cloud_noise(N, N, 35.0, 79 + seed)
    mk = (mk - mk.mean()) / max(1e-6, mk.std())
    thr = -1.4 + 2.2 * holes
    # Contour progressif, largeur fixe (ni trait net ni flou).
    t = np.clip((mk - thr) / 0.9 + 0.5, 0, 1)
    mask = t * t * (3 - 2 * t)
    field = mask * (0.35 + 0.65 * det) * (0.6 + 0.4 * mask)
    # Pavage miroir : périodique, donc pas de couture au modulo.
    field = np.block([[field, field[:, ::-1]],
                      [field[::-1], field[::-1, ::-1]]]).astype(np.float32)
    N = 2 * N
    # Sommet des amas sous la caméra (hauteur 1), sinon on est dedans.
    # Au-delà de 60 la caméra est dans la brume (contre-plongée).
    top = 0.15 + 1.4 * float(a.get("height", 50)) / 100.0
    size = max(0.1, float(a.get("holes_size", 0.8)))
    per = 30.0 * size / N          # unités monde par texel
    sx, sy = float(a.get("sx", 0)), float(a.get("sy", 0))
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    dx = (xx - w / 2) / foc
    dy = (yy - yh) / foc           # >0 sous l'horizon
    # Hauteur caméra tirée de la scène : sol à zs sous la ligne dy.
    g = (dy > 2.0 / foc) & (f < 0.95)
    if g.sum() > 50:
        cam = float(np.median((zs * dy)[g]))
    else:
        # Contre-plongée : pas de sol visible, échelle tirée de la
        # scène (sinon la brume est minuscule).
        sc = f < 0.95
        cam = float(np.median((zs * np.abs(dy) + 0.05 * zs)[sc])) \
            if sc.sum() > 50 else 1.0
    # Échelle verticale : la caméra, ou le haut de la scène s'il la
    # dépasse (clocher en contre-plongée : la brume peut le noyer).
    sc = f < 0.95
    hs = float(np.percentile((cam - dy * zs)[sc], 97)) if sc.sum() > 50 \
        else cam
    scale = max(cam, hs)
    top *= scale
    # Couches de brume (cartes verticales face à l'appareil) posées à
    # des profondeurs croissantes : taille et parallaxe suivent la
    # distance, chaque couche est cachée par ce qui est devant elle.
    # Le bruit est lu en (x, hauteur) : bancs étirés à l'horizontale.
    trans = np.ones((h, w), np.float32)
    zk = np.geomspace(0.5, 60.0, 16).astype(np.float32) * scale / cam
    pc = per * scale
    for t, Z in enumerate(zk):
        ry = cam - dy * Z          # hauteur sur la couche
        u = ((dx * Z + sx * 20 * scale) / pc + t * 97.0) % N
        v = (ry * 2.5 / pc - sy * 20 + t * 61.0) % N
        dens = cv2.remap(field, u, v, cv2.INTER_LINEAR,
                         borderMode=cv2.BORDER_WRAP)
        # Plus dense au ras du sol ; le haut s'efface (Contour).
        hf = np.clip(1 - ry / max(1e-6, top), 0, 1) ** (0.5 + 2 * soft)
        hf[ry < 0] = 0
        # Occultation douce : un objet devant la couche la coupe.
        occ = np.clip((zs - Z) / (0.25 * Z), 0, 1)
        trans *= 1 - np.clip(dens * hf * occ * 0.9, 0, 1)
    return cv2.resize(1 - trans, (W, H), interpolation=cv2.INTER_LINEAR)


def eye_level_height(far, fov=60.0, horizon=0.0, tilt=0.0):
    """Hauteur de chaque point en hauteurs d'œil (1 = appareil, 0 = sol)
    pour une photo prise debout : horizon visible (ciel jusqu'au sol
    lointain). None si pas d'horizon (vue plongeante : ground_height).
    horizon : 0 auto, sinon ligne d'horizon en % de la hauteur (au
    centre) ; tilt : bord droit moins bord gauche, en % de la hauteur.
    Ciel : hauteur du rayon à la distance 8 (comme height_map).
    ponytail: focale fixe `fov`, profondeur relative exp(f·ln 80)."""
    H, W = far.shape
    k = min(1.0, 384.0 / max(H, W))
    h, w = max(8, int(H * k)), max(8, int(W * k))
    f = cv2.resize(far, (w, h), interpolation=cv2.INTER_AREA)
    sky = f > 0.97
    rows = np.arange(h, dtype=np.float32)[:, None]
    low = np.where(sky.any(0), np.where(sky, rows, -1).max(0), -1)
    cols = low >= 0
    if horizon > 0:
        x = np.arange(w, dtype=np.float32)[None, :] / w - 0.5
        y_h = (horizon + tilt * x) / 100 * h
    elif cols.mean() < 0.25 or np.median(low[cols]) < 0.2 * h:
        return None
    else:
        y_h = float(np.median(low[cols]))
    foc = 0.5 * w / math.tan(math.radians(fov) / 2)
    f = cv2.GaussianBlur(f, (0, 0), 3)
    z = np.exp(np.minimum(f, 0.97) * math.log(80.0))
    drop = (rows - y_h) / foc * z  # descente sous l'œil
    gnd = drop[(rows > y_h + 0.1 * h) & ~sky]
    if gnd.size < 20:
        if horizon <= 0:
            return None
        # Horizon placé tout en bas (contre-plongée) : pas de sol
        # visible, l'échelle vient de ce qui est au-dessus.
        gnd = np.abs(drop[~sky])
        if gnd.size < 20:
            return None
    cam = max(1e-3, float(np.percentile(gnd, 90)))
    rs = np.broadcast_to(1 + (y_h - rows) / foc * 8.0 / cam, (h, w))
    # Bords flous de la carte : jamais plus haut que le ciel voisin
    # (sinon liseré sans brume autour des arbres).
    r = np.where(sky, rs, np.minimum(1 - drop / cam, np.maximum(rs, 1)))
    r = cv2.GaussianBlur(r.astype(np.float32), (0, 0), 1.0)
    return cv2.resize(r, (W, H), interpolation=cv2.INTER_LINEAR)


def eye_fog(r, top, soft):
    """Part du rayon œil→point dans la nappe de hauteur `top` (en
    hauteurs d'œil). Appareil dans la brume : tout est voilé, les
    points plus hauts que la nappe en partie. Le bord est lissé en
    moyennant plusieurs hauteurs de nappe : pas de cassure."""
    s = max(0.02, soft)
    lo = np.minimum(r, 1)
    span = np.maximum(np.abs(r - 1), 1e-3)
    frac = np.zeros(r.shape, np.float32)
    ts = np.linspace(top - s, top + s, 9)
    for t in ts:
        frac += np.clip((t - lo) / span, 0, 1)
    return (frac / len(ts)).astype(np.float32)


def ground_height(far):
    """Hauteur 0 (sol) .. 1 au-dessus du sol, par rangée de profondeur :
    pour chaque tranche d'éloignement, le sol est la ligne la plus basse
    de l'image à cette distance ; on mesure l'écart vertical au-dessus,
    agrandi avec la distance (perspective). Ciel = 1.
    ponytail: sol vu comme une ligne par distance (pas de pente
    latérale) ; suffisant pour une vue plongeante de drone."""
    H, W = far.shape
    k = min(1.0, 384.0 / max(H, W))
    h, w = max(8, int(H * k)), max(8, int(W * k))
    f = cv2.resize(far, (w, h), interpolation=cv2.INTER_AREA)
    rows = np.broadcast_to(np.arange(h, dtype=np.float32)[:, None], (h, w))
    nb = 48
    bi = np.clip((f * nb).astype(int), 0, nb - 1)
    yg = np.full(nb, np.nan, np.float32)
    for b in range(nb):
        m = bi == b
        if m.sum() > w // 4:
            yg[b] = np.percentile(rows[m], 92)
    ok = ~np.isnan(yg)
    if ok.sum() < 2:
        return np.zeros_like(far)
    yg = np.interp(np.arange(nb), np.flatnonzero(ok), yg[ok])
    # Le sol remonte quand on s'éloigne : ligne du sol décroissante.
    yg = np.minimum.accumulate(yg)
    ygp = np.interp(f * nb - 0.5, np.arange(nb), yg).astype(np.float32)
    up = np.maximum(0, ygp - rows) / h * (0.4 + 2 * f)
    up = up / max(1e-3, float(np.percentile(up[f < 0.9], 95)))
    up = np.where(f > 0.97, 1.0, np.clip(up, 0, 1)).astype(np.float32)
    return cv2.resize(cv2.GaussianBlur(up, (0, 0), 1.5), (W, H),
                      interpolation=cv2.INTER_LINEAR)


def height_map(far, fov=60.0):
    """Hauteur 0 (sol, eau) .. 1 (cimes, crêtes) déduite de la carte
    d'éloignement : rétro-projection 3D (focale supposée `fov`°), puis
    plan du sol ajusté sur l'enveloppe basse des points.
    ponytail: fov fixe et plan unique, un relief très vallonné a des
    collines « hautes » ; lire la focale EXIF si ça gêne."""
    h, w = far.shape
    k = min(1.0, 512.0 / max(h, w))
    sh, sw = max(8, int(h * k)), max(8, int(w * k))
    f = cv2.resize(far, (sw, sh), interpolation=cv2.INTER_AREA)
    z = np.exp(f * math.log(80.0))  # distance relative 1..80
    foc = 0.5 * sw / math.tan(math.radians(fov) / 2)
    yy, xx = np.mgrid[0:sh, 0:sw].astype(np.float32)
    X = (xx - sw / 2) / foc * z
    Y = -(yy - sh / 2) / foc * z  # vers le haut
    sky = f < 0.97
    A = np.stack([X[sky], z[sky], np.ones(int(sky.sum()))], 1)
    yv = Y[sky]
    keep = np.ones(len(yv), bool)
    for _ in range(4):  # descend vers l'enveloppe basse
        coef = np.linalg.lstsq(A[keep], yv[keep], rcond=None)[0]
        keep = yv <= A @ coef
        if keep.sum() < 20:
            break
    ht = Y - (coef[0] * X + coef[1] * z + coef[2])
    lo, hi = np.percentile(ht[sky], (3, 97))
    ht = np.clip((ht - lo) / max(1e-6, hi - lo), 0, 1)
    # Ciel : hauteur du rayon assez proche (z = 8 : la
    # couche traversée), mesurée depuis l'horizon
    # du plan du sol — juste au-dessus de l'horizon, le rayon est encore
    # bas et traverse la brume.
    y_hz = sh / 2 - coef[1] * foc
    hs = ((y_hz - yy) / foc * 8.0 - coef[2] - lo) / max(1e-6, hi - lo)
    hs = np.maximum(hs, 0).astype(np.float32)
    ht[~sky] = hs[~sky]
    # Bords flous de la carte (profondeur intermédiaire) : pas plus haut
    # que le ciel du même pixel, sinon liseré sans brume. Sous
    # l'horizon (hs nul, vue plongeante de drone) : hauteur réelle, sinon
    # tout passe pour du sol et la brume couvre l'image entière.
    # Plafond relâché en approchant de l'horizon : hs y tombe à 0, d'où
    # une ligne de brume dense d'un bord à l'autre (photo de drone).
    near = np.clip(1 - (y_hz - yy) / (0.08 * sh), 0, 1)
    # ponytail: plafond toujours appliqué (continu) ; le `where hs > 0`
    # faisait une marche quand hs devenait positif au-dessus de y_hz.
    ht = np.minimum(ht, np.maximum(hs, near))
    ht = cv2.GaussianBlur(ht, (0, 0), 1.0)
    cam = float(np.clip((-coef[2] - lo) / max(1e-6, hi - lo), 0, 1))
    return cv2.resize(ht, (w, h), interpolation=cv2.INTER_LINEAR), cam


def pin_depth(pil_img, fix=None):
    """Calcule la carte sur la photo source et la partage entre les
    effets (brume, rayons) : une seule carte, indépendante des réglages
    appliqués avant eux, corrections au pinceau `fix` comprises. None
    pour retirer."""
    _depth_state["pin"] = None
    if pil_img is not None:
        _depth_state["pin"] = source_depth(pil_img, fix)


def _snap(img, m):
    """Bords de m recalés sur la photo (filtre guidé, en ~800 px) : ni
    halo ni liseré autour des silhouettes."""
    g = _luma(img)
    s = min(1.0, 800.0 / max(g.shape))
    gs = cv2.resize(g, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    ms = cv2.resize(m.astype(np.float32), gs.shape[::-1],
                    interpolation=cv2.INTER_AREA)
    ms = _guided(gs, ms, max(3, int(max(gs.shape) / 100)) | 1, 2e-3)
    return cv2.resize(np.clip(ms, 0, 1), m.shape[::-1],
                      interpolation=cv2.INTER_CUBIC)


def _depth_view(far):
    """Carte affichée : blanc = loin, noir = proche."""
    g = (np.clip(far, 0, 1) * 255).astype(np.uint8)
    return Image.fromarray(g).convert("RGB")


def _fbm(h, w, base, rng, octaves=6, stretch=3.0):
    """Bruit fractal étiré horizontalement (nappes couchées)."""
    out = np.zeros((h, w), np.float32)
    total = 0.0
    for octave in range(octaves):
        cell = base / (2 ** octave)
        gh = max(2, int(h / cell) + 2)
        gw = max(2, int(w / (cell * stretch)) + 2)
        grid = rng.random((gh, gw)).astype(np.float32)
        layer = cv2.resize(grid, (w, h), interpolation=cv2.INTER_CUBIC)
        weight = 0.55 ** octave
        out += layer * weight
        total += weight
    return out / total


def _grain(h, w, seed, sig=None):
    """Bruit rond centré (écart-type ~1) ; sig px, ~1 px à 800 px."""
    rng = np.random.default_rng(seed + 1000 * _SEED)
    if sig is None:
        sig = max(0.6, max(h, w) / 700.0 * (5 + 16 * _GRAIN))
    # Grand sigma : bruit tiré en basse résolution, même aspect.
    k = min(1.0, 6.0 / sig)
    lh, lw = max(2, int(h * k)), max(2, int(w * k))
    g = cv2.GaussianBlur(rng.standard_normal((lh, lw)).astype(np.float32),
                         (0, 0), sig * k)
    if k < 1.0:
        g = cv2.resize(g, (w, h), interpolation=cv2.INTER_CUBIC)
    return g / max(1e-3, float(g.std()))


def _cloud_noise(h, w, size, seed=11):
    """Brume effilochée 0..1, graine fixe (même motif à chaque rendu) :
    bruit fractal couché, déformé par un second bruit (volutes), puis
    « crêtes » fines pour les filaments. size : % de la petite dim."""
    rng = np.random.default_rng(seed)
    base = max(2.0, size / 100.0 * min(h, w))
    # Calcul en basse résolution (rapide), agrandi à la fin.
    k = min(1.0, 700.0 / max(h, w))
    sh, sw = max(8, int(h * k)), max(8, int(w * k))
    b = base * k
    wx = (_fbm(sh, sw, b, rng, 4) - 0.5) * b * 1.2
    wy = (_fbm(sh, sw, b, rng, 4) - 0.5) * b * 0.5
    n = _fbm(sh, sw, b, rng, 6)
    yy, xx = np.mgrid[0:sh, 0:sw].astype(np.float32)
    n = cv2.remap(n, xx + wx, yy + wy, cv2.INTER_LINEAR,
                  borderMode=cv2.BORDER_REFLECT)
    ridge = 1.0 - np.abs(n - 0.5) * 2.0  # filaments
    ridge = cv2.GaussianBlur(ridge ** 2, (0, 0), max(1.0, b * 0.04),
                             sigmaY=max(0.5, b * 0.015))
    n = 0.75 * n + 0.25 * ridge
    # Flou couché : traînées horizontales douces, pas de bords nets.
    n = cv2.GaussianBlur(n, (0, 0), max(1.0, b * 0.08),
                         sigmaY=max(0.5, b * 0.025))
    lo, hi = np.percentile(n, (2, 98))
    n = np.clip((n - lo) / max(1e-6, hi - lo), 0, 1)
    return cv2.resize(n, (w, h), interpolation=cv2.INTER_CUBIC)


def _depth_weight(far, depth):
    """Poids 0..1 selon l'éloignement. depth 0 uniforme, 1 surtout le
    fond, au-delà (jusqu'à 3) le fond seul, de plus en plus tranché."""
    expo = 1.3 + max(0.0, depth - 1.0) * 3.0
    d = min(1.0, depth)
    return (1 - d) + d * far ** expo


_noise_cache = {}


# ponytail: variante globale du bruit, posée par add_haze (pas
# thread-safe ; passer seed partout si deux brumes tournent en
# parallèle).
_SEED = 0
_SHIFT = (0.0, 0.0)  # déplacement des nappes (-1..1), posé par add_haze
_GRAIN = 0.0  # taille du sous-bruit 0..1, posée par add_haze
_RES = 640.0  # résolution des volutes (grand côté), posée par add_haze
_VOLUME = False  # volutes en champ de densité éclairé (Nubis/Hillaire)
_VOL_LIGHT = None  # éclairage calculé par _volume_top
_SUN = None  # position du soleil des Rayons (% du cadre), sinon zénith


def _worley(h, w, cell, rng):
    """Bruit de Worley : 1 au centre de cellules aléatoires de taille
    ~cell, 0 à leur bord (formes rondes de cumulus)."""
    n = max(4, int(h * w / max(1.0, cell) ** 2))
    pts = np.full((h, w), 255, np.uint8)
    pts[rng.integers(0, h, n), rng.integers(0, w, n)] = 0
    d = cv2.distanceTransform(pts, cv2.DIST_L2, 5)
    v = np.clip(1 - d / (0.75 * cell), 0, 1)
    # Bords de cellules adoucis : pas de découpe nette.
    return cv2.GaussianBlur(v * v * (3 - 2 * v), (0, 0),
                            max(0.6, cell * 0.08)).astype(np.float32)


def _volume_top(ms, top, lvl, r0, contrast, edge, rng):
    """Dessus de la nappe en champ de densité (Schneider, Nubis) :
    profil en hauteur sous la ligne, forme Perlin-Worley, bords rongés
    par un Worley fin. Éclairage d'en haut (Hillaire 2016) :
    Beer-Lambert multi-diffusion sum a^i exp(-b^i tau) et effet powder
    1 - exp(-2 tau). Rangé dans _VOL_LIGHT."""
    global _VOL_LIGHT
    h, w = ms.shape
    yy = np.arange(h, dtype=np.float32)[:, None]
    # Profil : rien au-dessus de top - 2 r0, plein à top + r0.
    dy = yy - top[None, :]
    # Profil en hauteur (Schneider) suivant le contraste : 0 stratus
    # plat et fin, 1 cumulus haut et bombé.
    k = float(np.clip(contrast, 0, 1))
    up_, dn_ = r0 * (0.6 + 3.4 * k), r0 * (1.0 + 3.0 * k)
    hp = np.clip((dy + up_) / (up_ + r0), 0, 1)
    hp = hp * hp * (3 - 2 * hp) if k > 0.5 else hp
    # Seulement une bande de quelques volutes sous le dessus : sinon
    # un mur de nuages monte partout où la nappe est partielle.
    hp = hp * np.exp(-np.maximum(dy - r0, 0) / dn_)
    # Nappe collée au haut du cadre : pas de rangée de nuages au bord.
    hp = hp * np.clip(top[None, :] / (4.0 * r0) - 0.5, 0, 1)
    base = 0.6 * _worley(h, w, 2.0 * r0, rng) \
        + 0.4 * _worley(h, w, r0, rng)
    pw = _grain(h, w, 53, max(1.0, r0)) * 0.15 + base
    dens = np.clip((pw - (1 - hp)) / max(1e-3, hp.max()), 0, 1) * hp
    # Érosion : Worley fin, plus fort près du bord (dens faible).
    fine = _worley(h, w, r0 * (0.25 + 0.3 * _GRAIN), rng)
    # Octaves plus fines tant qu'elles font au moins 2 px : c'est ce
    # que la résolution Qualité ajoute (finesse des bords).
    cell, wt = r0 * (0.25 + 0.3 * _GRAIN) * 0.4, 0.5
    while cell >= 2.0 and wt > 0.1:
        fine = (fine + wt * _worley(h, w, cell, rng)) / (1 + wt)
        cell, wt = cell * 0.4, wt * 0.6
    ero = (0.3 + 0.4 * edge) * (1 - fine) * (1 - dens)
    dens = np.clip((dens - ero) / max(1e-3, 1 - ero.min()), 0, 1)
    dens = cv2.GaussianBlur(dens, (0, 0), max(0.6, r0 * 0.04))
    dens = dens * lvl[None, :]
    # Seulement sur une nappe dense : pas de rangée isolée dans le ciel.
    lm = max(1e-3, float(lvl.max()))
    dens = dens * np.clip((lvl - 0.55 * lm) / (0.25 * lm), 0, 1)[None, :]
    _VOL_LIGHT = (_volume_light(dens, r0, contrast), dens)
    return dens


def _hg(c, g):
    """Phase de Henyey-Greenstein."""
    return (1 - g * g) / (4 * np.pi * (1 + g * g - 2 * g * c) ** 1.5)


_SUN_CACHE = {}


def _sun_geom(h, w):
    """Direction moyenne vers le soleil, angle de vue et phases, ne
    dépendant que de la taille et de _SUN : calculés une fois."""
    key = (h, w, _SUN)
    if key in _SUN_CACHE:
        return _SUN_CACHE[key]
    sx, sy = (50.0, -200.0) if _SUN is None else _SUN
    sx, sy = sx / 100.0 * w, sy / 100.0 * h
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    vx, vy = sx - xx, sy - yy
    dist = np.sqrt(vx * vx + vy * vy) + 1e-3
    # Direction moyenne vers le soleil pour la marche (champ lisse).
    dx, dy = float(np.mean(vx / dist)), float(np.mean(vy / dist))
    # Angle de vue : pixel proche du soleil = contre-jour (cos -> 1).
    diag = float(np.hypot(h, w))
    c = np.clip(1.6 * np.exp(-dist / (0.35 * diag)) - 0.6, -1, 1)
    p0 = 0.5 * _hg(0.0, 0.8) + 0.5 * _hg(0.0, -0.3)
    phs = []
    for i in range(3):
        cc = 0.5 ** i
        ph = 0.5 * _hg(c, 0.8 * cc) + 0.5 * _hg(c, -0.3 * cc)
        phs.append(np.clip(ph / p0, 0, 4).astype(np.float32))
    if len(_SUN_CACHE) > 4:
        _SUN_CACHE.clear()
    _SUN_CACHE[key] = (dx, dy, c.astype(np.float32), phs)
    return _SUN_CACHE[key]


def _volume_light(dens, r0, contrast):
    """Lumière du soleil (_SUN, en % du cadre ; zénith sinon) à travers
    le champ de densité (Hillaire 2016/2020) : épaisseur optique vers le
    soleil, multi-diffusion sum a^i exp(-b^i tau) p(g c^i), phase à
    deux lobes (liseré argenté en contre-jour), effet powder."""
    h, w = dens.shape
    dx, dy, c, phs = _sun_geom(h, w)
    n = 8
    L = 3.0 * r0
    tau = np.zeros_like(dens)
    for k in range(1, n + 1):
        t = L * k / n
        M = np.float32([[1, 0, -dx * t], [0, 1, -dy * t]])
        tau += cv2.warpAffine(dens, M, (w, h),
                              borderMode=cv2.BORDER_CONSTANT)
    tau = tau * (4.0 / n) * (0.5 + contrast)
    tau = cv2.GaussianBlur(tau, (0, 0), max(1.0, r0 * 0.3))
    lum = 0.0
    for i in range(3):
        a = b = 0.5 ** i
        lum = lum + a * np.exp(-tau * b) * phs[i]
    # Beer-Powder (Schneider, Horizon Zero Dawn) : 2 e^-d (1 - e^-2d),
    # bords fins sombres, cœur lumineux ; plus marqué dos au soleil.
    d = cv2.GaussianBlur(dens, (0, 0), max(1.0, r0 * 0.3)) * 3
    bp = np.clip(2 * (1 - np.exp(-2 * d)), 0, 1)
    k = 0.3 + 0.4 * (1 - c) / 2
    return np.clip(lum / 1.75 * ((1 - k) + k * bp), 0, 1.6)


_PAR_FAR = None  # profondeur pour le décalage en parallaxe (add_haze)


def _parallax_shift(a, sx, sy, far=None, border=cv2.BORDER_REFLECT):
    """Décale a de (sx, sy) × demi-taille, en parallaxe : le proche
    glisse vite, le lointain à peine (far 0 proche .. 1 loin)."""
    h, w = a.shape[:2]
    if far is None:
        far = _PAR_FAR
    if far is None:
        k = np.float32(1.0)
    else:
        f = cv2.resize(far.astype(np.float32), (w, h),
                       interpolation=cv2.INTER_AREA)
        k = cv2.GaussianBlur(0.2 + 1.6 * (1 - f), (0, 0), max(1, w / 80))
    xx, yy = np.meshgrid(np.arange(w, dtype=np.float32),
                         np.arange(h, dtype=np.float32))
    return cv2.remap(a, xx - k * (sx * w * 0.5), yy - k * (sy * h * 0.5),
                     cv2.INTER_LINEAR, borderMode=border)


def _cloud_noise_cached(h, w, size, seed):
    seed += 1000 * _SEED
    key = (h, w, round(size, 1), seed)
    if key not in _noise_cache:
        if len(_noise_cache) > 24:
            _noise_cache.pop(next(iter(_noise_cache)))
        _noise_cache[key] = _cloud_noise(h, w, size, seed)
    n = _noise_cache[key]
    if _SHIFT != (0.0, 0.0):
        n = _parallax_shift(n, *_SHIFT)
    return n


def add_haze(pil_img, amount, depth, warmth, precise=False,
             clouds=0.0, cloud_size=30.0, show_depth=False,
             ground=0.0, ground_height=0.3,
             bumps=1.0, fond=1.0, contrast=1.0, distort=0.5, edge=0.1, seed=0,
             visible=0.0, grain=1.0, volume=False, sun=None,
             sx=0.0, sy=0.0, far=None, horizon=0.0, horizon_tilt=0.0,
             ramp=0.5, holes=0.0, holes_size=0.8, f35=0.0, height=42.0):
    """Brume / voile atmosphérique : mélange vers une couleur laiteuse,
    dense au loin selon la carte de profondeur. depth : 0 uniforme,
    1 = seulement l'arrière-plan. warmth -1 froid .. 1 chaud.
    clouds 0-1 : nappes irrégulières plutôt qu'un voile uni, en
    perspective (plus fines au loin)."""
    if max(pil_img.size) > 1600:
        # ponytail: brume calculée à 1600 px et reportée en différence
        # sur la pleine définition (3 Go sinon : le Pi coupe l'app).
        small = pil_img.convert("RGB")
        small.thumbnail((1600, 1600))
        args = dict(locals())
        for k in ("pil_img", "small", "args"):
            args.pop(k, None)
        hz = add_haze(small, **args)
        delta = (np.asarray(hz, np.float32)
                 - np.asarray(small, np.float32))
        full = np.asarray(pil_img.convert("RGB"), np.float32)
        base = cv2.resize(np.asarray(small, np.float32), pil_img.size,
                          interpolation=cv2.INTER_LINEAR)
        delta = cv2.resize(delta, pil_img.size,
                           interpolation=cv2.INTER_LINEAR)
        # Le détail fin de la pleine définition s'efface sous la brume
        # dense (sinon il repasse à travers : craquelé, plus de flou).
        # ponytail: opacité estimée depuis |delta|, pas l'alpha exact.
        keep = np.exp(-np.abs(delta).mean(axis=2, keepdims=True) / 6)
        out = base + delta + (full - base) * keep
        return Image.fromarray(np.clip(out + 0.5, 0, 255).astype(np.uint8))
    global _SEED, _SHIFT, _GRAIN, _RES, _VOLUME, _VOL_LIGHT, _SUN
    _SUN = sun
    # volume : 1 diffus (boules éclairées en volume), 2 volume.
    # Volume = mer de nuages pleine (cloud_sea), à la place de la brume
    # au sol.
    # Atmosphère seul mode (Diffus, Volume, Nuée retirés, retour user).
    volume = 4
    # ponytail: ancien Volume (cloud_sea) remplacé par _fog_world.
    vol2 = False
    _VOLUME, _VOL_LIGHT = 1, None
    # Résolution des volutes : rapide 960 px, qualité la moitié de
    # l'image (3000 px max : mémoire saturée sur le Pi).
    _RES = 720.0 if precise < 1 else float(
        np.clip(max(pil_img.size) / 2, 960, 3000))
    _SEED = int(seed)
    _SHIFT = (float(sx), float(sy))
    # Détail : 1 = petites sous-volutes nombreuses, 0 = grosses.
    _GRAIN = 1.0 - float(grain)
    # Volume : la Densité règle la longueur du dégradé nuage/paysage.
    fade = float(distort)
    # Densité : curseur 0-1 remappé sur l'ancienne plage 0,15-0,64.
    distort = 0.15 + 0.49 * float(distort)
    # ponytail: nappes coupées (taches sombres qui cachent les
    # volutes) ; la houle et les bancs font le relief.
    clouds = 0.0
    img = np.asarray(pil_img.convert("RGB"), np.float32) / 255.0
    color = np.array([0.86 + 0.08 * warmth, 0.86 + 0.02 * warmth,
                      0.86 - 0.08 * warmth], np.float32)
    # La brume prend la lumière de la scène : teinte locale très floue
    # (couchant magenta, ombres bleues du matin…), luminosité gardée.
    amb = _blur_pct(img, 12.5 * max(img.shape[:2]) / min(img.shape[:2]))
    amb = amb / (amb.mean(axis=2, keepdims=True) + 1e-3)
    color = color * (0.4 + 0.6 * np.clip(amb, 0.3, 2.0))
    far = (depth_map(img, precise) if far is None else cv2.resize(
        far, img.shape[1::-1], interpolation=cv2.INTER_LINEAR))
    # Fond : tout ce qui est plus loin que ce seuil compte comme le fond.
    far = np.clip(far / max(0.05, fond), 0, 1)
    global _PAR_FAR
    _PAR_FAR = far
    sky_cut = 1.0
    # Retouche passe ground=0 (Hauteur gérée par brume_mask) : Volume
    # ne doit pas en dépendre, sinon il ne fait rien.
    if vol2 and not show_depth:
        # Volume : mer de nuages pleine vue d'en haut, cumulus qui en
        # sortent ; remplace la brume au sol.
        import cloud_sea
        sea = cloud_sea.sea(
            img, far, layer=ground_height, size=bumps, billow=contrast,
            detail=grain, soft=edge, amount=amount,
            density=ground or 1.0,
            warmth=warmth, sun=sun, res=min(_RES, 1200.0), seed=seed,
            recul=depth, visible=visible, fade=fade,
            horizon=horizon, tilt=horizon_tilt, shift=_SHIFT,
            ramp=ramp)
        if sea is not None:
            return _to_pil(sea)
    # Brume au sol : dense près de l'eau / des fonds, s'efface en montant.
    hw = 1.0
    if ground > 0:
        ht, cam = height_map(far)
        # Moyenne de la densité le long du rayon, de l'œil (cam) au
        # point : la brume où l'on se tient couvre aussi le haut des
        # arbres et le bas du ciel, pas seulement le pied des troncs.
        sc = max(1e-4, ground_height ** 2)
        d = ht - cam
        safe = np.where(np.abs(d) < 1e-3, 1e-3, d)
        ray = np.where(np.abs(d) < 1e-3, np.exp(-np.maximum(ht, 0) / sc),
                       sc * (np.exp(-cam / sc) - np.exp(-ht / sc)) / safe)
        ray = np.clip(ray, 0, 1).astype(np.float32)
        # Bords recalés sur la photo (filtre guidé, en ~800 px) : ni
        # halo ni liseré autour des silhouettes, transition douce.
        ray = _snap(img, ray)
        if int(volume) != 3:
            ray = _bumpy_top(ray, bumps, edge, far,
                             amp=1 - 0.75 * ground_height,
                             contrast=contrast)
        hw = (1 - ground) + ground * np.clip(ray, 0, 1)
    if show_depth:
        return _depth_view(far)
    m = _depth_weight(far, depth) * hw
    if np.ndim(sky_cut):
        # Volume : la brume monte du sol ; sous sa hauteur même le
        # proche est voilé, au-dessus rien.
        m = sky_cut * (0.9 + 0.6 * m)
    expo = 1.3 + max(0.0, depth - 1.0) * 3.0
    d = min(1.0, depth)
    h, w = img.shape[:2]
    # Saturation douce sous un plafond : monter l'intensité épaissit le
    # premier plan sans noyer le fond, qui reste lisible sous cap.
    # Fond visible : 0 = brume jusqu'à 0.97, 1 = plafond 0.3.
    cap = float(np.clip(0.97 - 0.67 * visible, 0.05, 0.97))
    # Au-delà de 1, l'intensité épaissit les nappes sans voiler les
    # zones claires (faible densité) : courbe plus raide en bas.
    g = 1.0 + 0.5 * max(0.0, amount - 1.0)
    a = (cap * (1 - np.exp(-amount * np.clip(m, 0, None) ** g
                           / cap)))[..., None]
    swell = None
    if contrast > 0:
        # Houle : 0 = nappe d'eau plate, 1 = mer de nuages. Bandes
        # étirées en largeur, serrées au loin, larges devant ; le dessus
        # de chaque vague est éclairé, le creux derrière plus sombre.
        # L'opacité reste pleine : du relief, pas de trous.
        sc = min(1.0, _RES / max(h, w))
        lh, lw = max(1, int(h * sc)), max(1, int(w * sc))
        sw = max(8, lw // 3)
        big = cv2.resize(_cloud_noise_cached(lh, sw, lh * 0.12, 31), (lw, lh),
                         interpolation=cv2.INTER_CUBIC)
        small = cv2.resize(_cloud_noise_cached(lh, sw, lh * 0.04, 37), (lw, lh),
                           interpolation=cv2.INTER_CUBIC)
        fl = cv2.resize(far.astype(np.float32), (lw, lh),
                        interpolation=cv2.INTER_AREA)
        tz = fl * small + (1 - fl) * big
        q0, q1 = np.percentile(tz, (5, 95))
        tn = np.clip((tz - q0) / max(1e-3, q1 - q0), 0, 1)
        dd = max(1, lh // 40)
        crest = np.clip((tn - np.roll(tn, dd, axis=0)) * 3, -1, 1)
        crest[:dd] = 0
        crest = cv2.GaussianBlur(crest, (0, 0), dd)
        # Sous-bruit : petites bosses de nuage dans la houle (2397),
        # plus fines au loin.
        fine = _grain(lh, lw, 41)
        sh = contrast * (0.12 * (tn - 0.5) + 0.2 * crest
                         + 0.03 * np.clip(fine, -2.5, 2.5))
        swell = cv2.resize(sh, (w, h), interpolation=cv2.INTER_CUBIC)
        if ground > 0:
            # ponytail: nappe haute = boules de cumulus, la houle
            # les écrase ; on l'efface quand la nappe monte.
            swell = swell * np.clip(hw, 0, 1) * (1 - ground_height) ** 2
        op = cv2.resize(1 + 0.25 * contrast * (tn - 0.5), (w, h),
                        interpolation=cv2.INTER_CUBIC)
        a = np.clip(a * op[..., None], 0, cap)
    # Diffusion : la lumière diffusée floute et adoucit le lointain,
    # pas seulement un voile laiteux posé dessus.
    sig = max(h, w) / 90.0
    blur = _blur_pct(img, 100 * sig / min(h, w), 5.0)
    img = img + (blur - img) * np.clip(a * 3.6 * distort, 0, 1)
    fc = color
    if ground > 0:
        # Dessus des volutes éclairé, corps plus sombre ; plus marqué
        # quand la brume est basse.
        dd = max(1, int(h * 0.008))
        tl = np.clip((hw - np.roll(hw, dd, axis=0)) * 8, 0, 1)
        tl[:dd] = 0
        kk = ground * (1 - 0.6 * ground_height)
        f = 1 - 0.18 * kk + 0.45 * kk * cv2.GaussianBlur(tl, (0, 0), dd)
        # Occlusion ambiante : creux entre volutes (densité plus basse
        # que le voisinage) plus sombres, à deux échelles.
        hwf = np.asarray(hw, np.float32)
        ao = sum(np.clip(_gblur(hwf, h * sc) - hwf, 0, 1)
                 for sc in (0.01, 0.04))
        f = f * (1 - np.clip(ao * 4.0 * contrast, 0, 0.5))
        if _VOL_LIGHT is not None:
            # Volume : éclairage calculé dans le champ de densité.
            lt, dn = (cv2.resize(x, (w, h), interpolation=cv2.INTER_LINEAR)
                      for x in _VOL_LIGHT)
            v = np.clip(dn * 2, 0, 1) * ground
            f = f * (1 - v) + v * (0.45 + 0.75 * lt)
        # Lumière tirée de la photo : bosses éclairées vers les tons
        # les plus clairs de l'image, creux vers une ombre froide.
        la = img.mean(axis=2)
        hi = img[la >= np.percentile(la, 97)].mean(0)
        hi = (hi / max(1e-3, hi.mean())).astype(np.float32)
        cool = np.array([0.94, 0.98, 1.08], np.float32)
        tn = np.clip((f - 1) / 0.25, -1, 1)[..., None]
        tint = 1 + np.maximum(tn, 0) * (hi - 1) * 0.7 \
            + np.maximum(-tn, 0) * (cool - 1)
        fc = color * f[..., None] * tint
    out = img * (1 - a * (1 - 0.6 * clouds)) \
        + fc * a * (1 - 0.6 * clouds)
    shade = np.array([0.84, 0.87, 0.93], np.float32) * color
    if clouds > 0:
        # Couches successives de nappes translucides, du fond vers
        # l'avant : chaque couche ne voile que ce qui est derrière elle ;
        # leur taille suit 1/distance (perspective).
        fd = far ** expo
        layers = 10
        for i in reversed(range(layers)):
            t = (i + 0.5) / layers
            vis = np.clip((fd - t * 0.9) * layers + 0.5, 0, 1)
            vis = (1 - d) + d * vis
            n = _cloud_noise_cached(
                h, w, max(3.0, cloud_size * 1.4 * (1.05 - t) ** 1.6),
                11 + i)
            n = np.clip((n - 0.35) * 1.8, 0, 1) ** 1.6
            col = shade + (color * 1.06 - shade) * n[..., None]
            al = np.clip(amount * clouds * 0.32 * n * vis * hw * sky_cut,
                         0, 0.9)
            al = al[..., None]
            out = out * (1 - al) + col * al
    # ponytail: épaisseur, fondu et volutes figés au max (retour user).
    if int(volume) == 4:
        out = _fog_world(out, far, amount, color, shade, contrast,
                         cloud_size, horizon, cap, holes=holes,
                         holes_size=holes_size, seed=seed, f35=f35,
                         height=height, density=distort, ramp=ramp,
                         detail=grain)
    elif int(volume) == 3:
        out = _fog_volume(out, far, np.clip(hw, 0, None) ** g * sky_cut,
                          amount, color, shade, distort, contrast, cap)
    else:
        out = _fog_banks(out, far, np.clip(hw, 0, None) ** g * sky_cut,
                         amount, 1.0, color, shade, 1.0, 1.0, distort,
                         n=14, bumps=bumps, contrast=contrast, cap=cap,
                         soft_vol=int(volume) == 1)
    if swell is not None:
        # Houle posée en dernier : elle marque aussi les bancs.
        out = out * np.clip(1 + swell * a[..., 0], 0.82, 1.15)[..., None]
    return _to_pil(out)


def _sub_balls(img, cx, cy, r, v, rng, depth, top=True):
    """Petites boules sur le haut d'une boule (récursif, depth niveaux)."""
    if depth <= 0 or r < 1.2:
        return
    # Détail : 1 = beaucoup de petites, 0 = peu de grosses. Niveaux
    # suivants au tiers, peu nombreux (sinon nb**3 cercles).
    q = 0.12 + 0.3 * _GRAIN
    nb = min(14, max(2, int(round(1.5 / q))))
    if not top:
        q, nb = 0.35, 5
    for _ in range(nb):
        t = rng.uniform(np.pi * 1.1, np.pi * 1.9)
        # Tailles aléatoires : casse la forme trop régulière.
        rr = r * q * float(np.clip(rng.lognormal(0.0, 0.35), 0.5, 1.8))
        x = int(cx + r * 0.7 * np.cos(t))
        y = int(cy + r * 0.7 * np.sin(t))
        cv2.circle(img, (x, y), max(1, int(rr)), v, -1, cv2.LINE_AA)
        _sub_balls(img, x, y, rr, v, rng, depth - 1, False)


def _cumulus(img, cx, cy, r, v, rng, tall, depth):
    """Un nuage construit comme au dessin : grosses sphères pour la
    forme (empilées en tour si tall est haut, aplaties en
    stratocumulus si bas), puis sous-sphères de plus en plus petites
    sur leurs bords (_sub_balls) qui cassent la forme parfaite.
    tall 0 stratocumulus, 0,5 cumulus, 1 cumulus bourgeonnant."""
    asp = 0.5 + 0.5 * min(1.0, 2.0 * tall)
    masses = [(cx, cy, r, asp)]
    # Épaules : deux sphères plus petites de part et d'autre.
    for sd in (-1, 1):
        rr = r * rng.uniform(0.5, 0.75)
        masses.append((cx + sd * r * rng.uniform(0.6, 0.95),
                       cy + r * 0.15, rr, asp))
    # Tour : sphères empilées, chacune un peu plus petite.
    y, rr = cy, r
    for _ in range(int(round(3 * tall))):
        y -= rr * asp * rng.uniform(0.7, 0.95)
        rr *= rng.uniform(0.68, 0.85)
        masses.append((cx + rng.uniform(-0.3, 0.3) * rr, y, rr, asp))
    for x, yy, rr, a in masses:
        cv2.ellipse(img, (int(x), int(yy)),
                    (max(1, int(rr)), max(1, int(rr * a))), 0, 0, 360,
                    v, -1, cv2.LINE_AA)
    for x, yy, rr, a in masses:
        _sub_balls(img, int(x), int(yy), rr * (0.6 + 0.4 * a), v, rng,
                   depth)


def _bumpy_top(m, bumps, edge, far=None, amp=1.0, contrast=0.5,
               seed=5):
    """Dessus de la brume au sol en boules (cumulus) : disques flous
    posés le long du bord supérieur de la nappe (là où m passe 0.5),
    plus petits vers le haut du cadre (plus loin) ; dessous plat."""
    global _VOL_LIGHT
    H, W = m.shape
    s = min(1.0, _RES / max(H, W))
    h, w = max(1, int(H * s)), max(1, int(W * s))
    ms = cv2.resize(m.astype(np.float32), (w, h),
                    interpolation=cv2.INTER_AREA)
    rng = np.random.default_rng(seed + 1000 * _SEED)
    balls = np.zeros((h, w), np.float32)
    sub = np.zeros((h, w), np.float32)
    thr = 0.5 * float(np.percentile(ms, 99.5))
    # ponytail: curseur remappé sur l'ancienne plage 0,5-1 (en dessous,
    # boules trop espacées, retour user).
    # Minimum très petit (Qualité) ; l'espacement suit r, donc plus
    # de volutes quand elles rapetissent.
    r0 = h * (0.012 + 0.068 * bumps)
    if thr <= 0.02:
        return m
    # Ligne du dessus lissée sur la largeur : les boules suivent la
    # nappe au lieu de sauter d'une colonne à l'autre (brume haute,
    # bord progressif).
    hit = ms >= thr
    has = hit.any(axis=0)
    if not has.any():
        return m
    top = np.where(has, hit.argmax(axis=0), h).astype(np.float32)
    lvl = np.array([ms[int(y):, i].mean() if y < h else 0.0
                    for i, y in enumerate(top)], np.float32)
    # Ligne large quelle que soit la taille : petites volutes = pas de
    # contour qui épouse chaque toit.
    k = max(1.0, r0 * 1.5, w * 0.06)
    wgt = cv2.GaussianBlur(has.astype(np.float32)[None, :], (0, 0), k)[0]
    top = cv2.GaussianBlur((top * has)[None, :], (0, 0), k)[0] \
        / np.maximum(wgt, 1e-3)
    lvl = cv2.GaussianBlur(lvl[None, :], (0, 0), k)[0]
    x = w if _VOLUME == 2 else 0.0
    if _VOLUME == 2:
        balls = _volume_top(ms, top, lvl, r0, contrast, edge, rng) \
            * (wgt[None, :] > 0.3)
    while x < w:
        i = int(x)
        if wgt[i] > 0.3:
            y = top[i]
            # Tailles très variées (log-normale) : grosses et petites
            # volutes mêlées, pas une rangée régulière.
            r = 0.6 * r0 * (0.4 + 0.6 * y / h) * float(np.clip(
                rng.lognormal(0.0, 0.5), 0.3, 2.6))
            # Les boules émergent de la nappe avec le contraste :
            # enfoncées (bord plat) à 0, sorties à 1 ; forme, pas opacité.
            cy = int(y + r * (1.0 - 0.65 * contrast))
            # Forme en sphères (balls), détail fractal sur sub.
            _cumulus(balls, i, cy, r, float(lvl[i]), rng, bumps, 0)
            _cumulus(sub, i, cy, r, float(lvl[i]), rng, bumps, 4)
            # Serrées : une seule masse bosselée, pas des ronds.
            x += r * rng.uniform(0.45, 0.8)
        else:
            x += 4
    # Fondu + bord bousculé par du bruit : des rondeurs de brume, pas
    # des disques dessinés.
    # ponytail: bruit rond, pas le bruit à filaments (traînées façon
    # aurore boréale avec de petites volutes).
    if _VOLUME != 2:
        tx = _grain(h, w, 17, max(1.0, r0 * 0.25))
        nz = 0.2 * (0.3 + 0.7 * edge)
        balls = balls * np.clip(1 + nz * tx, 0, None)
        balls = cv2.GaussianBlur(balls, (0, 0),
                                 max(0.6, r0 * (0.03 + 0.87 * edge)))
    # Sous-volutes floutées à leur échelle : sinon le flou des grosses
    # les efface.
    qs = 0.04 + 0.1 * _GRAIN
    sub = cv2.GaussianBlur(sub, (0, 0),
                           max(0.6, r0 * qs * (0.15 + 0.6 * edge
                                             + 1.5 * _GRAIN)))
    # Relief des sous-volutes même posées dans une grosse : leur bord
    # ressort (sub moins sa version floue), pas juste leur contour.
    rel = np.clip(sub - cv2.GaussianBlur(sub, (0, 0),
                                         max(1.0, r0 * qs * 0.8)), 0, 1)
    # Volutes au minimum : nappe lisse, sans sous-volutes ; Détail au
    # minimum : sous-volutes adoucies, peu de relief.
    sw = float(contrast)
    balls = (np.maximum(balls, sub * sw)
             + 0.6 * sw * (1 - 0.75 * _GRAIN) * rel)
    # Détail intérieur : petites bosses dans chaque volute (comme 214).
    # ponytail: grain fin (bruit blanc flouté ~1 px à 800 px), pas un
    # bruit de volutes : celui-ci créait des formes étrangères.
    d = 0.08 * contrast
    balls = balls * np.clip(1 + d * _grain(h, w, 23), 0, None)
    if far is not None:
        # Les boules restent derrière ce qui est plus proche que la
        # nappe (arbres du premier plan) : profondeur au pied de la ligne.
        fs = cv2.resize(far.astype(np.float32), (w, h),
                        interpolation=cv2.INTER_AREA)
        yi = np.clip(top.astype(int) + 2, 0, h - 1)
        ft = cv2.GaussianBlur(fs[yi, np.arange(w)][None, :], (0, 0), k)[0]
        balls = balls * np.clip((fs - ft[None, :] + 0.06) / 0.06, 0, 1)
        # Pas de volutes dans le ciel : une nappe plus haute que l'œil
        # ne peut pas avoir son dessus au-dessus de l'horizon (sinon mur
        # de nuages debout face à l'appareil) ; là, brume unie.
        balls = balls * np.clip((0.97 - fs) / 0.04, 0, 1)
        # Au loin (mer de brume plate), pas de rangée de volutes : elle
        # formait une ligne seule à travers le cadre.
        # Profondeur de la ligne elle-même (par colonne) : toute la
        # rangée s'efface, pas seulement ses pixels lointains.
        balls = balls * np.clip((0.45 - ft) / 0.12, 0, 1)[None, :]
    if _VOLUME == 1:
        # Mix : formes des boules (déjà masquées : pas de ligne au
        # loin), lumière du volume.
        _VOL_LIGHT = (_volume_light(balls, r0, contrast), balls)
    # Ajout seul remis à l'échelle : la nappe garde son bord net (sinon
    # le bord ré-échantillonné dessinait une ligne au loin).
    add = (1 - ms) * balls * amp * (1 - 0.1 * edge)
    add = cv2.resize(add, (W, H), interpolation=cv2.INTER_LINEAR)
    return m + add


def _dome_relief(h, w, r0, i, cv, dy, sf):
    """Modulation 0.45..1.25 d'un banc par la texture fractale de dômes
    (cloud_sea), décalée par banc ; plus marquée près du bord."""
    import cloud_sea
    levels, tr0, n = cloud_sea._texture(0, 1.0)
    tex = levels[0]
    sc = tr0 / max(1.0, r0 * 0.7)
    xs = (np.arange(w, dtype=np.float32) * sc + 173 * i) % n
    ys = (np.arange(h, dtype=np.float32) * sc * 1.6 + 311 * i) % n
    mx, my = np.meshgrid(xs, ys)
    t = cv2.remap(tex, mx, my, cv2.INTER_LINEAR,
                  borderMode=cv2.BORDER_WRAP)
    near = np.exp(-np.maximum(dy, 0) / (sf * 6 + r0 * 4))
    return np.clip(1 + (np.clip(t, 0, 1.2) - 0.6) * 2.4 * cv
                   * (0.4 + 0.6 * near), 0.2, 1.6)


def _puff_field(h, w, base, r0, rng, tall, levels):
    """Champ de hauteur de volutes : grosses sphères posées le long de
    base (y par colonne), en tour si tall est haut, puis sous-sphères
    de plus en plus petites sur leur arrondi (levels niveaux). Chaque
    sphère est un dôme (max des hauteurs) : creux nets entre elles."""
    hf = np.zeros((h, w), np.float32)
    small = []

    def stamp(cx, cy, r, z0):
        if r < 12:
            # Petites sphères : tracées ensemble plus bas.
            small.append((cx, cy, r, z0))
            return
        x0, x1 = max(0, int(cx - r)), min(w, int(cx + r) + 2)
        y0, y1 = max(0, int(cy - r)), min(h, int(cy + r) + 2)
        if x0 >= x1 or y0 >= y1:
            return
        xs = np.arange(x0, x1, dtype=np.float32) - cx
        ys = np.arange(y0, y1, dtype=np.float32)[:, None] - cy
        d2 = r * r - xs * xs - ys * ys
        z = np.where(d2 > 0, z0 + np.sqrt(np.maximum(d2, 0)), 0)
        np.maximum(hf[y0:y1, x0:x1], z, out=hf[y0:y1, x0:x1])

    def flush():
        """Sphères de rayon < 12 px, vectorisées par lots ; le max
        rend l'ordre indifférent, le résultat est le même."""
        if not small:
            return
        a = np.asarray(small, np.float32)
        cx, cy, r, z0 = a[:, 0], a[:, 1], a[:, 2], a[:, 3]
        o = np.arange(-12, 14, dtype=np.float32)
        for i in range(0, len(a), 4096):
            sl = slice(i, i + 4096)
            px = np.floor(cx[sl] - 12)[:, None] + o + 12
            py = np.floor(cy[sl] - 12)[:, None] + o + 12
            dx = px - cx[sl, None]
            dy = py - cy[sl, None]
            d2 = (r[sl, None, None] ** 2 - dy[:, :, None] ** 2
                  - dx[:, None, :] ** 2)
            z = z0[sl, None, None] + np.sqrt(np.maximum(d2, 0))
            ok = ((d2 > 0) & (z > 0)
                  & (px[:, None, :] >= 0) & (px[:, None, :] < w)
                  & (py[:, :, None] >= 0) & (py[:, :, None] < h))
            n_ = np.nonzero(ok)
            idx = (py[n_[0], n_[1]].astype(np.int64) * w
                   + px[n_[0], n_[2]].astype(np.int64))
            np.maximum.at(hf.reshape(-1), idx, z[ok])

    def subs(cx, cy, r, z0, lv):
        if lv <= 0 or r < 2.0:
            return
        # Moins de sous-sphères à chaque niveau (coût), tailles mêlées.
        nb = (7, 5, 4, 3)[min(3, levels - lv)]
        for _ in range(nb):
            a = rng.uniform(np.pi * 1.0, np.pi * 2.0)
            rr = r * min(0.6, max(0.18, float(
                rng.lognormal(np.log(0.38), 0.3))))
            d = r * rng.uniform(0.75, 0.95)
            x, y = cx + d * np.cos(a), cy + d * np.sin(a)
            # Posée sur la surface du parent, à moitié enfoncée.
            zp = z0 + np.sqrt(max(0.0, r * r - d * d))
            stamp(x, y, rr, zp - rr * 0.5)
            subs(x, y, rr, zp - rr * 0.5, lv - 1)

    asp = 0.55 + 0.45 * min(1.0, 2.0 * tall)
    c = -r0
    while c < w + r0:
        r = r0 * float(np.clip(rng.lognormal(0.0, 0.45), 0.35, 2.2))
        cx = c
        by = float(base[int(np.clip(cx, 0, w - 1))])
        # Grosse sphère à moitié dans le banc, épaules, puis tour.
        masses = [(cx, by + r * 0.35, r)]
        for sd in (-1, 1):
            if rng.random() < 0.6:
                rr = r * rng.uniform(0.5, 0.75)
                masses.append((cx + sd * r * rng.uniform(0.6, 0.9),
                               by + rr * 0.4, rr))
        y, rr = by + r * 0.35, r
        for _ in range(int(round(3 * tall * rng.uniform(0.5, 1.2)))):
            y -= rr * asp * rng.uniform(0.6, 0.85)
            rr *= rng.uniform(0.65, 0.85)
            masses.append((cx + rng.uniform(-0.3, 0.3) * rr, y, rr))
        for x, yy, rr in masses:
            stamp(x, yy, rr, 0.0)
            subs(x, yy, rr, 0.0, levels)
        c += r * rng.uniform(0.6, 1.0)
    flush()
    return hf


def _puff_shade(hf, r0, contrast, wgt):
    """Éclairage des sphères par leur normale (soleil des Rayons,
    zénith sinon) et occlusion douce dans les creux entre elles ;
    wgt dose l'effet (fort sur le dessus, nul dans le corps)."""
    # Jonctions adoucies : volutes de brume, pas des bulles de savon.
    hf = cv2.GaussianBlur(hf, (0, 0), max(0.8, r0 * 0.06))
    gx = cv2.Sobel(hf, cv2.CV_32F, 1, 0, ksize=3) / 8
    gy = cv2.Sobel(hf, cv2.CV_32F, 0, 1, ksize=3) / 8
    nn = np.sqrt(gx * gx + gy * gy + 1)
    # Soleil des Rayons (% du cadre), zénith sinon : lumière d'en haut.
    sx, sy = (50.0, -200.0) if _SUN is None else _SUN
    sx, sy = float(sx) - 50.0, float(sy) - 50.0
    ln = max(1e-3, float(np.hypot(sx, sy)))
    lx, ly, lz = 0.7 * sx / ln, 0.7 * sy / ln, 0.7
    lam = np.clip((-gx * lx - gy * ly + lz) / nn, 0, 1)
    ao = np.clip(_gblur(hf, max(1.0, r0 * 0.25))
                 - hf, 0, None) / max(1.0, r0 * 0.3)
    k = 0.2 * contrast * wgt
    sh = 1 + k * (lam - 0.6) * 2 - np.clip(ao, 0, 1) * k * 0.6
    return np.where(hf > 0, sh, 1.0).astype(np.float32)


def _fog_volume(out, far, hw, amount, color, shade, distort=0.5,
                contrast=0.5, cap=0.97, steps=28):
    """Brume en volume continu : densité 3D (bruit interpolé en
    profondeur, grain plus fin au loin) intégrée de l'appareil jusqu'à
    la surface (Beer-Lambert). Lumière par l'épaisseur traversée
    au-dessus : dessus clair, dessous ombré, sans bords de bancs."""
    H, W = far.shape
    s = min(1.0, _RES / max(H, W))
    h, w = max(1, int(H * s)), max(1, int(W * s))
    if s < 1:
        far = cv2.resize(far, (w, h), interpolation=cv2.INTER_AREA)
        if np.ndim(hw):
            hw = cv2.resize(hw, (w, h), interpolation=cv2.INTER_AREA)
        color, shade = (cv2.resize(np.asarray(c, np.float32), (w, h),
                                   interpolation=cv2.INTER_AREA)
                        if np.ndim(c) == 3 else c for c in (color, shade))
    hw = np.broadcast_to(np.asarray(hw, np.float32), (h, w))
    color = np.asarray(color, np.float32)
    shade = np.asarray(shade, np.float32)
    # Tranches de bruit : interpolées en profondeur, donc continues.
    m = 7
    cs = max(4.0, 0.14 * max(h, w))
    sl = [np.clip(_cloud_noise_cached(h, w, cs * (1.1 - j / m) ** 1.5,
                                      61 + j), 0, None) for j in range(m)]
    # Octave fine : volutes dans la masse.
    fn = [np.clip(_cloud_noise_cached(h, w, cs * 0.3 * (1.1 - j / m)
                                      ** 1.5, 81 + j), 0, None)
          for j in range(m)]
    sl = [x * (0.4 + 1.2 * y / max(1e-3, float(y.mean())))
          for x, y in zip(sl, fn)]
    sl = [x / max(1e-3, float(x.mean())) for x in sl]
    dt = 1.0 / steps
    k = amount * (6.0 + 18.0 * distort)
    T = np.ones((h, w), np.float32)
    C = np.zeros((h, w, 3), np.float32)
    for i in range(steps):
        t = (i + 0.5) * dt
        u = t * (m - 1)
        j = min(m - 2, int(u))
        f = u - j
        n = sl[j] * (1 - f) + sl[j + 1] * f
        # Volutes plus contrastées selon contrast.
        n = np.clip(n - 0.7 * contrast, 0, None) ** (1 + contrast)
        inside = np.clip((far - t) / dt + 0.5, 0, 1)
        rho = k * hw * n * inside
        # Lumière : épaisseur de la tranche au-dessus du pixel.
        up = np.cumsum(rho, axis=0) * (2.0 / h)
        up = cv2.GaussianBlur(up, (0, 0), max(1.0, h * 0.01))
        lit = np.exp(-up * (1 + 2 * contrast))[..., None]
        light = shade + (color * 1.06 - shade) * lit
        a = 1 - np.exp(-rho * dt)
        C += (T * a)[..., None] * light
        T *= 1 - a
    tc = np.maximum(T, 1 - cap)
    if cap < 0.97:
        # Fond visible : la lumière de la brume suit son opacité
        # plafonnée ; sinon elle s'ajoutait au fond gardé (blanc cramé).
        r = (1 - tc) / np.maximum(1 - np.maximum(T, 0.03), 1e-6)
        C = C * r[..., None]
    T = tc
    if s < 1:
        T = cv2.resize(T, (W, H), interpolation=cv2.INTER_LINEAR)
        C = cv2.resize(C, (W, H), interpolation=cv2.INTER_LINEAR)
    return out * T[..., None] + C


def _auto_horizon(f, zs):
    """Ligne d'horizon (px) tirée de la profondeur : bas du ciel s'il y
    en a, sinon prolongement du sol (1/distance ~ y - horizon, nul à
    l'horizon), ce qui marche aussi en vue plongeante de drone.
    ponytail: sol supposé plat ; 40 % si rien d'exploitable."""
    h, w = f.shape
    sky = f > 0.95
    cols = sky[: h * 3 // 4].any(axis=0)
    if cols.mean() > 0.5:
        # Dernière ligne de ciel par colonne, médiane.
        last = h * 3 // 4 - 1 - np.argmax(sky[: h * 3 // 4][::-1], axis=0)
        return float(np.median(last[cols])) + 1
    g = ~sky
    g[: h // 5] = False
    if g.sum() > 200:
        yy = np.nonzero(g)[0].astype(np.float32)
        inv = 1.0 / zs[g]
        a, b = np.polyfit(inv, yy, 1)
        return float(np.clip(b, -1.5 * h, 0.9 * h))
    return 0.4 * h


def _fog_world(out, far, amount, color, shade, contrast=0.5, size=30.0,
               horizon=0.0, cap=0.97, steps=40, fov=60.0, holes=0.0,
               holes_size=0.8, seed=0, f35=0.0,
               height=42.0, density=0.5, ramp=0.5,
               detail=1.0):
    """Atmosphère (retour user, façon Luminar) : brouillard continu posé
    sur un sol plan, densité exp(-hauteur), nappes lues dans le plan
    du sol (perspective naturelle). Rayon marché de l'appareil jusqu'à
    la scène, pas tirés au hasard par pixel : ni couches ni cassure,
    la nappe continue sous les objets.
    ponytail: focale fixe `fov`, profondeur relative exp(f·ln 80)."""
    H, W = far.shape
    k = min(1.0, 420.0 / max(H, W))
    h, w = max(8, int(H * k)), max(8, int(W * k))
    f = np.clip(cv2.resize(far.astype(np.float32), (w, h),
                           interpolation=cv2.INTER_AREA), 0, 1)
    zs = np.exp(f * math.log(80.0))
    # Focale EXIF (équiv. 24x36, sur le grand côté) sinon `fov`.
    foc = (f35 / 36.0 * max(w, h) if f35 > 0
           else 0.5 * w / math.tan(math.radians(fov) / 2))
    yh = horizon / 100.0 * h if horizon else _auto_horizon(f, zs)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    dx = (xx - w / 2) / foc
    dy = (yy - yh) / foc
    g = (dy > 2.0 / foc) & (f < 0.95)
    cam = float(np.median((zs * dy)[g])) if g.sum() > 50 else 1.0
    cam = max(cam, 1e-3)
    # Nappes : bruit lissé (pavage miroir, sans couture), plan du sol.
    N = 256
    nz = sum(gn * _cloud_noise(N, N, sz, 31 + q + int(seed)) for q, (sz, gn)
             in enumerate(((24.0, 1.0), (10.0, 0.5 * detail),
                           (4.0, 0.25 * detail))))
    nz = (nz - nz.min()) / max(1e-6, np.ptp(nz))
    nz = np.block([[nz, nz[:, ::-1]], [nz[::-1], nz[::-1, ::-1]]])
    nz = nz.astype(np.float32)
    # Amas : grandes plaques lues aussi dans le plan du sol (pas de
    # cartes verticales, donc pas de lignes horizontales).
    mk = _cloud_noise(N, N, 40.0, 79 + int(seed))
    mk = (mk - mk.mean()) / max(1e-6, mk.std())
    mk = np.clip((mk - (-1.4 + 2.2 * holes)) / 0.9 + 0.5, 0, 1)
    mk = mk * mk * (3 - 2 * mk)
    mk = np.block([[mk, mk[:, ::-1]], [mk[::-1], mk[::-1, ::-1]]])
    mk = (1 - holes + holes * mk).astype(np.float32)
    N *= 2
    per = cam * (0.4 + size / 30.0) * 6.0 / N   # monde par texel
    perk = per * (0.5 + float(holes_size))      # taille des amas
    # Hauteur 42 (défaut) = nappe d'origine.
    hf = 0.35 * cam * max(0.05, float(height) / 42.0)
    kd_mul = 2.0 * float(density)               # Densité 0,5 = 1
    zmin = 0.05 * cam
    zend = np.maximum(zs, zmin * 1.01)
    lr = np.log(zend / zmin)
    rng = np.random.default_rng(5)
    jit = rng.random((h, w)).astype(np.float32)
    kd = amount * 0.8 / cam * kd_mul
    T = np.ones((h, w), np.float32)
    L = np.zeros((h, w), np.float32)
    for i in range(steps):
        t = (i + jit) / steps
        Z = zmin * np.exp(lr * t)
        dz = Z * lr / steps
        ht = np.maximum(cam - dy * Z, 0)
        u = (dx * Z / per) % N
        v = (Z / per + 0.7 * ht / per) % N
        n = cv2.remap(nz, u, v, cv2.INTER_LINEAR,
                      borderMode=cv2.BORDER_WRAP)
        n = np.clip((n - 0.5 * contrast) / (1 - 0.5 * contrast), 0, 1)
        rho = kd * (0.5 + 0.5 * n) * np.exp(-ht / hf)
        if ramp != 0.5:
            # Progression : plus dense au loin (>0,5) ou devant (<0,5).
            rho = rho * (Z / cam) ** ((float(ramp) - 0.5) * 1.5)
        if holes > 0:
            rho *= cv2.remap(mk, (dx * Z / perk) % N, (Z / perk) % N,
                             cv2.INTER_LINEAR, borderMode=cv2.BORDER_WRAP)
        a = 1 - np.exp(-rho * dz)
        # Dessus éclairé, fond de nappe plus sombre.
        L += T * a * (1 - np.exp(-ht / hf * 2.5)) ** 0.5
        T *= 1 - a
    # Ciel : l'horizon supposé fait une marche nette ; fondue en
    # hauteur (le ciel n'a pas de bord réel à garder).
    sky = cv2.GaussianBlur((f > 0.95).astype(np.float32), (0, 0), 2.0)
    sg = 0.08 * h
    T = T * (1 - sky) + cv2.GaussianBlur(T, (1, 0), 0.1, sigmaY=sg) * sky
    L = L * (1 - sky) + cv2.GaussianBlur(L, (1, 0), 0.1, sigmaY=sg) * sky
    # Grain du tirage aléatoire lissé (sans recréer de marches).
    T = cv2.GaussianBlur(T, (0, 0), 1.2)
    L = cv2.GaussianBlur(L, (0, 0), 1.2)
    T = np.maximum(T, 1 - cap)
    a = np.maximum(1 - T, 1e-6)
    lit = np.clip(L / a, 0, 1)
    T = cv2.resize(T, (W, H), interpolation=cv2.INTER_LINEAR)
    lit = cv2.resize(lit, (W, H), interpolation=cv2.INTER_LINEAR)
    color = np.asarray(color, np.float32)
    shade = np.asarray(shade, np.float32)
    col = shade + (color * 1.06 - shade) * (0.35 + 0.65 * lit[..., None])
    return out * T[..., None] + col * (1 - T[..., None])


# Tirages aléatoires des bancs (ondes, décalage, volutes), par
# géométrie : régler intensité, densité ou couleur ne les refait pas.
_banks_cache = {}


def _fog_banks(out, far, hw, amount, thick, color, shade, spread=0.5,
               curl=0.5, distort=0.5, n=7, bumps=0.5, contrast=0.5,
               cap=0.97, soft_vol=False):
    """Bancs de brume en couches, du fond vers l'avant, comme des vagues :
    chaque banc a un bord supérieur ondulé, éclairé, qui se détache du
    banc de derrière ; il ne recouvre que ce qui est plus loin que lui.
    thick règle la netteté des bords et la présence des bancs.
    ponytail: hauteur des bancs déduite de la ligne où la profondeur
    vaut t ; pas de vraie simulation volumique."""
    H, W = far.shape
    # Masques calculés en basse résolution (bords déjà doux), puis
    # agrandis ; seul le mélange final se fait en pleine résolution.
    s = min(1.0, _RES / max(H, W))
    h, w = max(1, int(H * s)), max(1, int(W * s))
    far_full = far
    if s < 1:
        far = cv2.resize(far, (w, h), interpolation=cv2.INTER_AREA)
        if np.ndim(hw):
            hw = cv2.resize(hw, (w, h), interpolation=cv2.INTER_AREA)
    up = (lambda a: a) if s >= 1 else (lambda a: cv2.resize(
        a, (W, H), interpolation=cv2.INTER_LINEAR))
    rng = np.random.default_rng(7 + 1000 * _SEED)
    # Le rng avance d'un banc à l'autre : toute la séquence est gardée,
    # sous une clé couvrant tout ce dont elle dépend.
    gkey = (hashlib.sha1(np.ascontiguousarray(far)).digest(), far.shape,
            n, _SEED, _SHIFT, float(curl), float(contrast), float(bumps),
            max(H, W) <= 400)
    geo = _banks_cache.get(gkey)
    fresh = geo is None
    if fresh:
        geo = {}
    # Pavé : sx fait glisser les volutes le long des bancs, sy avance ou
    # recule les bancs dans la profondeur ; tout est recalculé sur la scène.
    dx = _SHIFT[0] * w * 0.5
    mv = np.float32([[1, 0, dx], [0, 1, 0]])

    def roll(a):
        return cv2.warpAffine(a, mv, a.shape[::-1],
                              borderMode=cv2.BORDER_REFLECT_101)
    yy = np.arange(h, dtype=np.float32)[:, None]
    rows = np.broadcast_to(yy, (h, w))
    soft = h * (0.05 * (1 - thick) + 0.015)
    # Ce qui est derrière une volute épaisse se floute, même au proche.
    blur = _blur_pct(out, 100 * max(H, W) / 70.0 / min(H, W),
                     5.0)
    # Mélange accumulé en basse résolution, agrandi une seule fois :
    # résultat = out·A + blur·B + C (14 bancs en pleine résolution
    # coûtaient ~10 s sur le Pi).
    A = np.ones((h, w), np.float32)
    B = np.zeros((h, w), np.float32)
    C = np.zeros((h, w, 3), np.float32)
    up_ = up
    up = (lambda a: a)  # tout reste en basse résolution dans la boucle
    if s < 1:
        # Couleur de brume par pixel (teinte de la scène) : à la même
        # basse résolution.
        color, shade = (cv2.resize(np.asarray(c, np.float32), (w, h),
                                   interpolation=cv2.INTER_AREA)
                        if np.ndim(c) == 3 else c for c in (color, shade))
    for i in reversed(range(n)):
        # Du premier plan (0.05) au fond.
        t = float(np.clip(0.05 + 0.9 * (i + 0.5) / n + 0.15 * _SHIFT[1],
                          0.02, 0.98))
        band = np.abs(far - t) < 0.06
        if band.sum() < w:
            continue
        # Bord qui suit le relief : par colonne, la ligne où la
        # profondeur vaut t (pas une ligne seule à hauteur fixe qui
        # traverse tout le cadre).
        y0 = float(np.median(rows[band]))
        cnt = band.sum(axis=0).astype(np.float32)
        ym = (rows * band).sum(axis=0) / np.maximum(cnt, 1)
        kk = max(2.0, w * 0.025)
        wgt = cv2.GaussianBlur((cnt > 0).astype(np.float32)[None, :],
                               (0, 0), kk)[0]
        ycol = cv2.GaussianBlur((ym * (cnt > 0)).astype(np.float32)[
            None, :], (0, 0), kk)[0] / np.maximum(wgt, 1e-3)
        ycol = np.where(wgt > 1e-3, ycol, y0)[None, :]
        present = np.clip(wgt * 2.5, 0, 1)[None, :]
        # Bord ondulé : grandes ondes + petites crêtes, plus fines au loin.
        k = max(3, int(6 + 10 * t))
        if fresh:
            wave = cv2.resize(rng.random((1, k)).astype(np.float32),
                              (w, 1), interpolation=cv2.INTER_CUBIC)
            rip = cv2.resize(rng.random((1, k * 4)).astype(np.float32),
                             (w, 1), interpolation=cv2.INTER_CUBIC)
            wave, rip = roll(wave), roll(rip)
            jit = rng.uniform(-0.03, 0.03)
        else:
            wave, rip, jit, hf = geo[i]
        # Calme plat (contraste 0) : bord presque droit, sans boules.
        cv = contrast
        amp = h * 0.06 * (1.1 - t) * (0.3 + 1.4 * curl) * (0.1 + 0.9 * cv)
        # Bord bousculé par la texture : pas une ligne trop propre.
        # ponytail: bruit rond ; le bruit à filaments faisait des
        # rideaux verticaux (aurore boréale) sous le bord.
        tx = 0.5 + 0.25 * _grain(h, w, 91 + i,
                                 max(1.0, h * 0.05 * (1.05 - t)))
        tx = roll(tx)
        edge = ycol - amp * (0.3 + wave + 0.5 * curl * rip) \
            - amp * (0.2 + 0.8 * curl) * tx \
            + jit * h
        # Dessus en boules (cumulus) : demi-cercles posés sur le bord,
        # plus petits au loin ; dessous plat.
        # Écart fond/avant adouci (x2,6 au lieu de x5,5) et plancher plus
        # haut : la dernière couche ne fait plus une bande de miettes.
        r0 = h * 0.036 * (0.35 + 0.75 * (1 - t)) * (0.6 + 1.9 * bumps)
        # Volutes : vraies sphères puis sous-sphères (champ de hauteur
        # 2D) posées sur le bord lisse. Pas de profil par colonne : il
        # étirait chaque bosse vers le bas en rideau.
        if fresh:
            hf = None
            if r0 >= 1.5 and cv > 0:
                # Aperçu de glisser (≤ 400 px) : un seul niveau de
                # boules.
                hf = _puff_field(h, w, edge[0], r0, rng, bumps,
                                 1 if max(H, W) <= 400
                                 else 3 if t < 0.35 else 2)
            geo[i] = (wave, rip, jit, hf)
        dy = yy - edge
        # Au loin, bords fondus et bancs plus légers (spread).
        sf = soft * (1 + 1.5 * spread + 3 * spread * t ** 2) \
            * (1 + 6 * max(0.0, t - 0.5))
        cov = np.clip(dy / sf, 0, 1)
        cov = cov * np.exp(-np.maximum(dy, 0) / (h * (0.25 + 0.3 * t)))
        tex = 0.5 + 0.12 * _grain(h, w, 71 + i,
                                  max(1.0, h * 0.06 * (1.05 - t)))
        tex = roll(tex)
        # Densité : volute épaisse opaque, creux fin qui laisse voir.
        dens = np.clip(0.55 + (tex - 0.5) * 9 * contrast, 0.0, 1)
        cov = cov * dens * (1 + 0.5 * contrast) * present
        if hf is not None:
            # Silhouette festonnée : les sphères sont opaques, bord
            # adouci sur ~1 px seulement.
            # Seulement au-dessus du bord : sous le bord, le banc reste
            # un voile (pas un empilement de bulles).
            # Densité selon l'épaisseur traversée : bord de sphère
            # transparent, cœur plus dense (plus de bulle « opaque »).
            cp = (1 - np.exp(-1.6 * hf / max(1.0, r0))) * present \
                * np.clip(1 - dy / (r0 * 0.8), 0, 1)
            cov = np.maximum(cov, cp * cov.max(initial=0.0) * 0.9)
        if soft_vol:
            # Nuage en volume : opacité par l'épaisseur traversée
            # (sphères + corps qui s'épaissit en descendant), sans
            # bord, liseré ni ombre de banc.
            body = np.clip(dy / (h * 0.15 * (1.1 - t)), 0, 1.5)
            tau = body * dens * present
            if hf is not None:
                tau = tau + hf / max(1.0, r0) * 2.0 * present
            tau = tau.astype(np.float32)
            cov = 1 - np.exp(-tau * (0.8 + contrast))
            above = np.cumsum(tau, axis=0) / max(1.0, h * 0.04)
            above = cv2.GaussianBlur(above, (0, 0), max(1.0, r0 * 0.5))
            lit = np.exp(-above * (0.4 + 0.8 * contrast))
            col = shade + (color * 1.08 - shade) * (
                0.35 + 0.85 * lit)[..., None]
        vis = np.clip((far - t) * 20 / (1 + 5 * spread) + 0.5, 0, 1)
        vis = vis * vis * (3 - 2 * vis)
        if not soft_vol:
            rim = np.exp(-(dy / (sf * 1.5 + 2)) ** 2) * (dy > -sf)
            # Au fond, pas de liseré clair ni de bord net : sinon une ligne
            # seule traverse la mer de brume.
            fade = float(np.clip((0.7 - t) / 0.3, 0, 1))
            rim = up((rim * (1 - spread * t) * cv * fade).astype(np.float32))
            # Contraste : dessus éclairé, corps plus sombre, pour lire la
            # forme des bancs même sur une photo claire.
            lo = 0.7 - 0.45 * contrast
            col = shade + (color * 1.08 - shade) * (lo + (1.15 - lo) * rim)[
                ..., None]
            # Occlusion : le corps s'assombrit en descendant sous le bord,
            # là où le banc de devant le cache ; couches bien lisibles.
            occ = 1 - np.exp(-np.maximum(dy, 0) / (h * 0.06 * (1.1 - t)))
            col = col * up((1 - 0.5 * contrast * occ).astype(
                np.float32))[..., None]
        if _VOLUME and not soft_vol:
            # Bancs éclairés comme le volume : soleil, phase, powder.
            lt = _volume_light(np.clip(cov, 0, 1).astype(np.float32),
                               max(2.0, h * 0.03 * (1.1 - t)), contrast)
            lt = up(lt.astype(np.float32))[..., None]
            col = shade + (color * 1.08 - shade) * np.clip(
                0.25 + 0.8 * lt, 0, 1.4)
        if hf is not None:
            # Relief par la forme : chaque sphère éclairée selon sa
            # normale, creux entre sphères assombris.
            col = col * _puff_shade(hf, r0, contrast,
                                    np.clip(1 - dy / (r0 * 1.5), 0, 1)
                                    )[..., None]
        # Près de la caméra, la brume reste un voile translucide.
        al = np.clip(amount * thick * 0.85 * cov * vis * hw
                     * (1 - 0.5 * spread * t) * (0.45 + 0.55 * t), 0, cap)
        al = al.astype(np.float32)
        k = np.clip(al * 4.0 * distort, 0, 1)
        keep = (1 - k) * (1 - al)
        A = A * keep
        B = (B * (1 - k) + k) * (1 - al)
        C = C * keep[..., None] + col * al[..., None]
    if fresh:
        # ponytail: 3 géométries (aperçu de glisser, aperçu, export) ;
        # ~40 Mo chacune à 960 px.
        if len(_banks_cache) >= 3:
            _banks_cache.pop(next(iter(_banks_cache)))
        _banks_cache[gkey] = geo
    if s >= 1:
        return out * A[..., None] + blur * B[..., None] + C
    res = (out * up_(A)[..., None] + blur * up_(B)[..., None]
           + up_(C.astype(np.float32)))
    if s < 1:
        # Objets fins plus proches que leur voisinage (clocher) : perdus
        # en basse résolution, la brume les traversait. On les garde
        # devant d'après la profondeur pleine résolution.
        occ = np.clip((up_(far) - far_full - 0.04) / 0.08, 0, 1)
        res = res + (out - res) * occ[..., None]
    return res


def _sun_shadow(far, sx, sy, fov=60.0):
    """Ombres projetées en 3D depuis un soleil vu au pixel (sx, sy) de
    la grille `far` (soleil à l'infini dans cette direction). La scène
    est rétro-projetée comme pour height_map ; chaque point marche vers
    le soleil et est à l'ombre si un relief plus proche le coupe.
    Retourne (surf, vol) 0..1 : surface éclairée, et part éclairée de
    l'air entre l'appareil et le point (faisceaux d'ombre volumétriques).
    ponytail: tests à l'écran (rien hors cadre ne fait d'ombre), 10x10
    échantillons ; plus si les ombres paraissent crénelées."""
    sh, sw = far.shape
    z = np.exp(far * math.log(80.0))
    foc = 0.5 * sw / math.tan(math.radians(fov) / 2)
    yy, xx = np.mgrid[0:sh, 0:sw].astype(np.float32)
    X = (xx - sw / 2) / foc * z
    Y = (yy - sh / 2) / foc * z
    L = np.array([(sx - sw / 2) / foc, (sy - sh / 2) / foc, 1.0])
    L /= np.linalg.norm(L)
    zmax = float(z.max())
    zsky = math.exp(0.95 * math.log(80.0))

    def lit(px, py, pz):
        ok = np.ones(px.shape, np.float32)
        for t in np.geomspace(0.02, 0.6, 10) * zmax:
            qx, qy, qz = px + L[0] * t, py + L[1] * t, pz + L[2] * t
            qz = np.maximum(qz, 1e-3)
            u = (foc * qx / qz + sw / 2).astype(np.int32)
            v = (foc * qy / qz + sh / 2).astype(np.int32)
            inside = (u >= 0) & (u < sw) & (v >= 0) & (v < sh)
            zs = z[np.clip(v, 0, sh - 1), np.clip(u, 0, sw - 1)]
            # Le ciel n'est pas un mur : il ne fait pas d'ombre.
            hit = inside & (zs < qz * 0.97) & (qz - zs < qz * 0.35) \
                & (zs < zsky)
            ok = np.where(hit, 0.0, ok)
        return ok

    sky = far > 0.97
    surf = lit(X, Y, z)
    surf[sky] = 1.0
    vol = np.zeros_like(z)
    for s in np.linspace(0.1, 1.0, 10):
        vol += lit(X * s, Y * s, z * s)
    vol /= 10
    blur = max(1.0, sw / 200.0)
    return (cv2.GaussianBlur(surf, (0, 0), blur),
            cv2.GaussianBlur(vol, (0, 0), blur * 2))


def add_sunrays(pil_img, x, y, length, intensity, warmth, threshold,
                sun_size, influence=0.5, depth=0.0, precise=False,
                rays=1.0, count=40, ray_width=1.0, shadows=0.0,
                parallel=False, show_depth=False, diffuse=0.0,
                volume=1, azimuth=0.0, elevation=20.0):
    """Rayons de soleil depuis (x, y) en %, hors cadre permis (-50..150).
    La lumière traverse les zones claires de la photo et bute sur les
    sombres (influence 0-1, feuillages, silhouettes) ; depth 0-1 réserve
    les rayons à l'arrière-plan (le sujet proche les masque)."""
    img = np.asarray(pil_img.convert("RGB"), np.float32) / 255.0
    h, w = img.shape[:2]
    scale = min(1.0, 480.0 / max(h, w))
    sw, sh = max(1, int(w * scale)), max(1, int(h * scale))
    small = cv2.resize(img, (sw, sh), interpolation=cv2.INTER_AREA)
    far = None
    if show_depth or depth > 0 or shadows > 0:
        dm = depth_map(img, precise)
        if show_depth:
            return _depth_view(dm)
    if int(volume) >= 2:
        dm = depth_map(img, precise)
        lit = _sunrays_volume(dm, azimuth, elevation, length,
                              max(shadows, 0.6), rays, precise, sun_size,
                              _luma(img), threshold, influence)
        col = np.array([1.0, 0.92 - 0.12 * warmth,
                        0.8 - 0.35 * warmth], np.float32)
        return _rays_finish(img, lit, intensity, col)
    if depth > 0:
        far = cv2.resize(_depth_weight(dm, depth),
                         (sw, sh), interpolation=cv2.INTER_AREA)
    surf = vol = None
    if shadows > 0:
        # Ombres projetées par le relief réel (île, arbres, crêtes).
        k2 = min(1.0, 220.0 / max(sw, sh))
        fs = cv2.resize(dm, (max(8, int(sw * k2)), max(8, int(sh * k2))),
                        interpolation=cv2.INTER_AREA)
        sx = x / 100.0 * fs.shape[1]
        sy = y / 100.0 * fs.shape[0]
        if parallel:  # direction lointaine : soleil bien derrière
            sx = fs.shape[1] / 2 + (sx - fs.shape[1] / 2) * 3
            sy = fs.shape[0] / 2 + (sy - fs.shape[0] / 2) * 3
        vol = _sun_shadow(fs, sx, sy)[1]
    # Toile élargie pour un soleil hors cadre (inutile en parallèle :
    # seule la direction soleil → centre compte).
    cx, cy = x / 100.0 * sw, y / 100.0 * sh
    dx, dy = sw / 2 - cx, sh / 2 - cy
    dn = max(1e-3, math.hypot(dx, dy))
    dx, dy = dx / dn, dy / dn
    if parallel:
        pl = pr = pt = pb = 4
    else:
        pl = int(max(0, -cx) + 4)
        pr = int(max(0, cx - sw) + 4)
        pt = int(max(0, -cy) + 4)
        pb = int(max(0, cy - sh) + 4)
    luma = cv2.copyMakeBorder(_luma(small), pt, pb, pl, pr,
                              cv2.BORDER_REPLICATE)
    ch, cw = luma.shape
    cx, cy = cx + pl, cy + pt
    yy, xx = np.mgrid[0:ch, 0:cw].astype(np.float32)
    rad = max(1.0, sun_size / 100.0 * min(sw, sh))
    disc = np.exp(-(((xx - cx) ** 2 + (yy - cy) ** 2) / (2 * rad ** 2)))
    # Masque de passage (comme Luminar) : seuls les clairs de l'image
    # émettent ; les sombres (feuillages, toits) coupent la lumière et
    # laissent des faisceaux d'ombre derrière eux.
    tr = threshold * 0.85
    trans = np.clip((luma - tr) / max(1e-3, 1 - tr), 0, 1)
    trans = cv2.GaussianBlur(trans * trans * (3 - 2 * trans), (0, 0), 0.8)
    if far is not None:
        f = cv2.copyMakeBorder(far, pt, pb, pl, pr, cv2.BORDER_REPLICATE)
        trans = trans * f
    # Faisceaux : `count` lobes angulaires de largeurs variées (des
    # larges et des fins), graine fixe pour un motif stable.
    rng = np.random.default_rng(7)
    count = max(1, int(count))
    nb = 1440
    theta = np.arange(nb, dtype=np.float32) / nb * 2 * np.pi
    bins = np.zeros(nb, np.float32)
    step = 2 * np.pi / count
    for k in range(count):
        c = (k + rng.uniform(-0.4, 0.4)) * step
        sig = step * 0.18 * ray_width * rng.uniform(0.25, 1.8)
        dd = np.angle(np.exp(1j * (theta - c))).astype(np.float32)
        bins = np.maximum(bins, rng.uniform(0.45, 1.0)
                          * np.exp(-dd ** 2 / (2 * sig ** 2)))
    if parallel:
        # Bandes perpendiculaires à la direction de la lumière.
        diag = math.hypot(sw, sh)
        perp = (-(xx - cx) * dy + (yy - cy) * dx) / (diag * 1.5)
        ang = np.mod(perp, 1.0) * (nb - 1)
    else:
        ang = (np.arctan2(yy - cy, xx - cx) + np.pi) / (2 * np.pi) \
            * (nb - 1)
    # Plus de faisceaux = traits plus contrastés, moins aplatis.
    streak = 0.04 + 0.96 * bins[ang.astype(np.int32)] ** (1 + 1.5 * rays)
    flat = influence * 0.6 * (1 - rays)
    streak = streak * (1 - flat) + flat
    # Faisceaux et lumière diffuse se dosent séparément ; la diffuse
    # reste douce pour ne pas tout illuminer.
    # Faisceaux à 0 = halo uniforme, à 1 = traits seuls.
    streak = (1 - rays) * 0.7 + rays * 1.4 * streak
    # Halo large, qui atteint l'image même avec un soleil hors cadre.
    if parallel:
        # Distance comptée depuis le bord côté soleil.
        dist = (xx - cx) * dx + (yy - cy) * dy
        dist = dist - dist[pt:pt + sh, pl:pl + sw].min()
        disc = np.zeros_like(disc)
    else:
        dist = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)
    reach = rad * 3 + 0.5 * math.hypot(sw, sh) * length / 100.0
    glow = np.exp(-dist / max(1.0, reach)) * 0.9
    free = np.maximum(glow * streak, disc)
    src = free * ((1 - influence) + influence * trans)
    col = np.array([1.0, 0.92 - 0.12 * warmth, 0.8 - 0.35 * warmth],
                   np.float32)
    # Deux canaux : lumière occultée / libre ; l'écart donne les
    # faisceaux d'ombre qui partent du sujet, à l'opposé du soleil.
    both = np.dstack([src, free]).astype(np.float32)
    acc = np.zeros_like(both)
    steps = 96 if parallel else 48
    span = length / 100.0 * 0.95
    for i in range(steps):
        if parallel:  # glisse dans la direction de la lumière
            t = span * i / steps * math.hypot(sw, sh)
            mat = np.float32([[1, 0, dx * t], [0, 1, dy * t]])
        else:
            s = 1.0 + 2.0 * span * i / steps  # étire depuis le soleil
            mat = np.float32([[s, 0, cx * (1 - s)],
                              [0, s, cy * (1 - s)]])
        warped = cv2.warpAffine(both, mat, (cw, ch),
                                flags=cv2.INTER_LINEAR,
                                borderMode=cv2.BORDER_CONSTANT)
        acc += warped * (1.0 - i / steps)
    acc /= steps * 0.5
    acc = cv2.GaussianBlur(acc, (0, 0), 1.5)
    acc = acc[pt:pt + sh, pl:pl + sw]
    lit, unlit = acc[..., 0], acc[..., 1]
    # Compense la lumière perdue derrière les obstacles.
    lit = lit * (1 + 1.6 * influence)
    if far is not None:
        lit = lit * far
    if vol is not None:
        v = cv2.resize(vol, (sw, sh), interpolation=cv2.INTER_LINEAR)
        # Ombres dans le volume seulement : rien n'est peint au sol.
        # Calé sur l'air le plus éclairé : les ombres creusent les
        # faisceaux sans éteindre l'ensemble.
        v = np.clip(v / max(1e-3, float(np.percentile(v, 95))), 0, 1)
        lit = lit * ((1 - shadows) + shadows * v ** 2)
    return _rays_finish(img, lit, intensity, col)


def _sunrays_volume(dm, azimuth, elevation, length, shadows, rays,
                    precise, sun_size=5.0, luma=None, threshold=0.5,
                    influence=0.5):
    """Rayons en volume : scène 3D tirée de la profondeur, soleil placé
    par rapport au sol estimé (azimut autour de la scène, hauteur),
    air éclairé intégré le long de chaque rayon caméra, ombré par le
    relief (ombres en espace écran)."""
    n_px = 320 if precise else 160
    k = n_px / max(dm.shape)
    h, w = max(8, int(dm.shape[0] * k)), max(8, int(dm.shape[1] * k))
    # ponytail: échelle de profondeur arbitraire (1..5), focale 60°.
    z = 1.0 + 4.0 * cv2.resize(dm, (w, h), interpolation=cv2.INTER_AREA)
    f = w / (2 * math.tan(math.radians(30)))
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    u, v = (xx - w / 2) / f, (yy - h / 2) / f
    pts = np.dstack([u * z, v * z, z]).reshape(-1, 3)
    ground = pts[z.reshape(-1) < 4.8]  # sans le ciel
    up = np.array([0, -1, 0], np.float32)
    if len(ground) > 50:
        c = ground - ground.mean(0)
        nrm = np.linalg.svd(c[::max(1, len(c) // 4000)],
                            full_matrices=False)[2][2]
        up = nrm if nrm @ up > 0 else -nrm
    sky = z > 4.8
    if sky[0].mean() > 0.5:
        # Horizon visible : il fixe l'inclinaison (plus fiable que le
        # plan, l'échelle de profondeur étant arbitraire).
        hr = float(np.median(np.argmin(sky, axis=0)))
        th = math.atan(-(hr - h / 2) / f)
        up = np.array([0, -math.cos(th), -math.sin(th)], np.float32)
    right = np.array([1, 0, 0], np.float32)
    right = right - (right @ up) * up
    right /= max(1e-6, np.linalg.norm(right))
    fwd = np.cross(right, up)
    if fwd[2] < 0:
        fwd = -fwd
    az, el = math.radians(azimuth), math.radians(elevation)
    L = (math.cos(el) * (math.cos(az) * fwd + math.sin(az) * right)
         + math.sin(el) * up).astype(np.float32)
    view = np.dstack([u, v, np.ones_like(u)])
    view /= np.linalg.norm(view, axis=2, keepdims=True)
    cos = view @ L
    g = 0.6  # Henyey-Greenstein : halo vers le soleil
    phase = (1 - g * g) / (1 + g * g - 2 * g * cos) ** 1.5
    n_s, n_k = (40, 16) if precise else (24, 10)
    reach = 0.3 + 3.0 * length / 100.0
    acc = np.zeros((h, w), np.float32)
    free = np.zeros((h, w), np.float32)
    # Décalage aléatoire par pixel : sans lui, les pas fixes de la
    # marche vers le soleil recopient l'obstacle en bandes.
    jit = np.random.default_rng(3).random((h, w)).astype(np.float32)
    lift = up * 0.06  # biais : le sol ne s'ombre pas lui-même
    # Composantes x, y, z séparées (pas de tableau (h, w, 3) dans la
    # boucle) : mêmes calculs dans le même ordre, 1,7x plus rapide.
    px, py, pz = (pts[:, c].reshape(h, w) for c in range(3))
    for i in range(n_s):
        t = (i + 0.5) / n_s
        # Point sur le rayon caméra.
        qx, qy, qz = px * t + lift[0], py * t + lift[1], pz * t + lift[2]
        vis = np.ones((h, w), np.float32)
        for j in range(n_k):
            s_ = reach * (j + jit) / n_k
            rz0 = qz + L[2] * s_
            rz = np.maximum(rz0, 0.05)
            mx = ((qx + L[0] * s_) / rz * f + w / 2).astype(np.float32)
            my = ((qy + L[1] * s_) / rz * f + h / 2).astype(np.float32)
            sz = cv2.remap(z, mx, my, cv2.INTER_LINEAR,
                           borderMode=cv2.BORDER_CONSTANT, borderValue=99)
            vis[(rz > sz + 0.02 + 0.03 * rz) & (rz < sz + 0.8)
                & (rz0 > 0.05)] = 0
        e = np.exp(-0.25 * t * z)
        acc += vis * e
        free += e
    # Part d'air éclairé (0..1) : les ombres du relief creusent les
    # faisceaux ; le halo suit l'angle au soleil.
    ratio = cv2.GaussianBlur(acc / np.maximum(free, 1e-6), (0, 0),
                             max(1.0, w * 0.008))
    if luma is not None and influence > 0:
        # Ombres de la photo (comme le mode Écran) : les sombres
        # bloquent la lumière, étirés à l'opposé du soleil (direction
        # donnée par la boussole, projetée à l'écran).
        lm = cv2.resize(luma, (w, h), interpolation=cv2.INTER_AREA)
        tr = threshold * 0.85
        tm = np.clip((lm - tr) / max(1e-3, 1 - tr), 0, 1)
        s_ = L if L[2] > 0.05 else -L
        sz_ = max(0.05, abs(float(s_[2])))
        spx = s_[0] / sz_ * f + w / 2
        spy = s_[1] / sz_ * f + h / 2
        ddx, ddy = spx - xx, spy - yy
        if L[2] <= 0.05:  # soleil derrière : vers l'anti-soleil inversé
            ddx, ddy = -ddx, -ddy
        dn = np.maximum(np.hypot(ddx, ddy), 1e-3)
        ddx, ddy = ddx / dn, ddy / dn
        span = (0.05 + 0.5 * length / 100.0) * math.hypot(w, h)
        n_m = 32 if precise else 20
        sm = np.zeros((h, w), np.float32)
        for j in range(n_m):
            d_ = span * (j + jit) / n_m
            sm += cv2.remap(tm, (xx + ddx * d_).astype(np.float32),
                            (yy + ddy * d_).astype(np.float32),
                            cv2.INTER_LINEAR,
                            borderMode=cv2.BORDER_REPLICATE)
        sm = cv2.GaussianBlur(sm / n_m, (0, 0), max(1.0, w * 0.006))
        ratio = ratio * ((1 - influence) + influence * sm)
    ph = phase / max(1e-6, float(phase.max()))
    glow = (0.5 - 0.4 * rays) + (0.5 + 0.4 * rays) * ph
    lit = 0.8 * glow * ratio ** (1 + 4 * shadows)
    if L[2] > 0.05:
        # Soleil visible s'il est devant la caméra (même hors cadre :
        # son halo déborde).
        px, py = L[0] / L[2] * f + w / 2, L[1] / L[2] * f + h / 2
        rad = max(1.0, sun_size / 100.0 * min(h, w))
        d2 = (xx - px) ** 2 + (yy - py) ** 2
        lit = np.maximum(lit, 1.6 * np.exp(-d2 / (2 * rad ** 2))
                         + 0.5 * np.exp(-np.sqrt(d2) / (rad * 6)))
    return lit


def _rays_finish(img, lit, intensity, col):
    h, w = img.shape[:2]
    rays = cv2.resize(lit, (w, h), interpolation=cv2.INTER_LINEAR)
    # Ajout en lumière linéaire (comme une exposition) puis épaule douce :
    # la lumière éclaire sans boucher les blancs.
    lin = img ** 2.2 + (rays * intensity * 0.9)[..., None] * col
    knee = 0.8
    hi = lin > knee
    lin = np.where(hi, knee + (1 - knee) * np.tanh(
        (lin - knee) / (1 - knee)), lin)
    out = np.clip(lin, 0, 1) ** (1 / 2.2)

    return _to_pil(out)


def get_date_taken(image):
    """Retourne la date de prise de vue depuis les EXIF, ou None. Reprise
    fidèle de Copyright.py."""
    try:
        exif_data = image._getexif()
        if exif_data:
            for tag_id, value in exif_data.items():
                if TAGS.get(tag_id) == "DateTimeOriginal":
                    # Format EXIF : "YYYY:MM:DD HH:MM:SS"
                    dt = datetime.strptime(value, "%Y:%m:%d %H:%M:%S")
                    MOIS = ["janvier", "février", "mars", "avril", "mai",
                           "juin", "juillet", "août", "septembre",
                           "octobre", "novembre", "décembre"]
                    return f"{dt.day} {MOIS[dt.month - 1]} {dt.year}"
    except Exception:
        pass
    return None


def add_copyright(image, label):
    """Dessine un bandeau de texte centré en bas de l'image (encadré blanc
    translucide). Reprise fidèle de Copyright.py. Mute `image` en place ET
    la retourne — l'appelant doit passer une copie s'il réutilise la
    source ailleurs (ex. cache d'aperçu)."""
    draw = ImageDraw.Draw(image, "RGBA")
    img_w, img_h = image.size

    font_size = round(img_h / 40)  # taille de police proportionnelle
    myFont = ImageFont.truetype(
        str(Path(__file__).resolve().parent.parent / "assets"
            / "Montserrat-Regular.ttf"), font_size)

    # Mesurer le texte
    bbox = draw.textbbox((0, 0), label, font=myFont)
    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]

    padding_x, padding_y = round(img_w / 40), round(img_h / 40)
    margin_bottom = round(img_h / 40)

    # Position centrée en bas
    box_x0 = (img_w - text_w) // 2 - padding_x
    box_y0 = img_h - text_h - padding_y * 2 - margin_bottom
    box_x1 = (img_w + text_w) // 2 + padding_x
    box_y1 = img_h - margin_bottom

    # Encadré blanc translucide
    draw.rounded_rectangle([box_x0, box_y0, box_x1, box_y1], radius=16,
                           fill=(255, 255, 255, 200))

    # Texte centré dans l'encadré
    text_x = (img_w - text_w) // 2
    text_y = box_y0 + padding_y
    draw.text((text_x, text_y), label, font=myFont, fill=(0, 0, 0, 255))

    return image


def preview_max_px(widget_px, floor_px, ceiling_px,
                   supersampling=None):
    """Résolution de rendu d'un aperçu, en px (côté le plus long).

    Flet dimensionne les contrôles en pixels LOGIQUES ; l'affichage les rend
    en pixels physiques, 2 à 3 fois plus nombreux sur un écran HDPI/Retina.
    Un aperçu rendu par PIL à une taille fixe y est donc étiré, et netteté,
    grain et bruit se jugent alors sur une image ré-échantillonnée.

    On rend à `widget_px * supersampling`, borné par `floor_px` (jamais plus
    grossier qu'avant ce calcul) et `ceiling_px` (au-delà, l'aperçu live
    devient plus lent que le geste qu'il accompagne).

    Partagé par `Recadrage manuel.pyw` et `Retouche photo.pyw`, qui
    passent leurs propres bornes — le grain pellicule du second demande un
    proxy plus généreux que le cadrage du premier.
    """
    if supersampling is None:
        supersampling = CONSTANTS.PREVIEW_SUPERSAMPLING
    wanted = max(0, widget_px or 0) * supersampling
    return int(max(floor_px, min(wanted, ceiling_px)))


# ── Redressement guidé (onglet Redresser de Retouche photo) ─────────────
# Lignes tracées par l'utilisateur, en fractions (0..1) de la largeur et
# de la hauteur : ((x0, y0), (x1, y1)). Plus horizontale que verticale →
# doit devenir horizontale, sinon verticale (comme Guided Upright).

def _upright_matrix(params, w, h):
    """Homographie pixel → pixel : rotation + cisaillement + perspective
    autour du centre, en coordonnées normalisées (indépendantes de la
    taille). Le cisaillement redresse des verticales penchées toutes du
    même côté quand les horizontales sont déjà droites."""
    theta, p1, p2, shear = params
    f = max(w, h)
    t = np.array([[1 / f, 0, -w / 2 / f], [0, 1 / f, -h / 2 / f],
                  [0, 0, 1]])
    c, s = np.cos(theta), np.sin(theta)
    rot = np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])
    persp = np.array([[1, shear, 0], [0, 1, 0], [p1, p2, 1]])
    return np.linalg.inv(t) @ persp @ rot @ t


def _project(m, pts):
    pts = np.asarray(pts, dtype=float)
    hom = np.c_[pts, np.ones(len(pts))] @ m.T
    return hom[:, :2] / hom[:, 2:3]


def line_is_horizontal(line):
    (x0, y0), (x1, y1) = line
    return abs(x1 - x0) >= abs(y1 - y0)


def upright_params(lines, w, h):
    """Rotation + perspective qui rendent chaque ligne horizontale ou
    verticale (moindres carrés, Gauss-Newton amorti). Une ligne seule
    donne une rotation pure : la perspective est légèrement pénalisée."""
    if not lines:
        return np.zeros(4)
    segs = [(np.array([[x0 * w, y0 * h], [x1 * w, y1 * h]]),
             line_is_horizontal(((x0, y0), (x1, y1))))
            for (x0, y0), (x1, y1) in lines]

    def residuals(p):
        m = _upright_matrix(p, w, h)
        out = []
        for seg, horiz in segs:
            a, b = _project(m, seg)
            d = b - a
            n = np.hypot(*d) or 1.0
            out.append((d[1] if horiz else d[0]) / n)
        # ponytail: pénalité fixe ; à exposer si des cas réels l'exigent.
        out += [0.01 * p[1], 0.01 * p[2], 0.01 * p[3]]
        return np.array(out)

    p = np.zeros(4)
    lam = 1e-3
    for _ in range(50):
        r = residuals(p)
        jac = np.empty((len(r), 4))
        for i in range(4):
            dp = np.zeros(4)
            dp[i] = 1e-6
            jac[:, i] = (residuals(p + dp) - r) / 1e-6
        step = np.linalg.solve(jac.T @ jac + lam * np.eye(4), -jac.T @ r)
        if np.sum(residuals(p + step) ** 2) < np.sum(r ** 2):
            p, lam = p + step, lam * 0.3
            if np.abs(step).max() < 1e-9:
                break
        else:
            lam *= 10
    return p


def upright_homography(params, w, h, strength=1.0, whole=False):
    """Homographie finale (source w×h → sortie w×h) : correction à
    `strength` (0..1) puis recadrage centré au même ratio, sans bords
    vides, remis à la taille d'origine. `whole` : toute l'image
    redressée est gardée (bords vides), à recadrer ensuite."""
    m = _upright_matrix(np.asarray(params) * strength, w, h)
    quad = _project(m, [(0, 0), (w, 0), (w, h), (0, h)])
    if whole:
        (x0, y0), (x1, y1) = np.min(quad, 0), np.max(quad, 0)
        k = min(w / (x1 - x0), h / (y1 - y0))
        fit = np.array([[k, 0, (w - (x1 - x0) * k) / 2 - x0 * k],
                        [0, k, (h - (y1 - y0) * k) / 2 - y0 * k], [0, 0, 1]])
        return fit @ m
    cx, cy = _project(m, [(w / 2, h / 2)])[0]

    def inside(k):
        rect = [(cx - k * w / 2, cy - k * h / 2), (cx + k * w / 2, cy - k * h / 2),
                (cx + k * w / 2, cy + k * h / 2), (cx - k * w / 2, cy + k * h / 2)]
        for px, py in rect:
            signs = []
            for i in range(4):
                (ax, ay), (bx, by) = quad[i], quad[(i + 1) % 4]
                signs.append((bx - ax) * (py - ay) - (by - ay) * (px - ax))
            if not (all(s >= 0 for s in signs) or all(s <= 0 for s in signs)):
                return False
        return True

    lo, hi = 0.05, 3.0
    for _ in range(40):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if inside(mid) else (lo, mid)
    k = lo
    crop = np.array([[1 / k, 0, -(cx - k * w / 2) / k],
                     [0, 1 / k, -(cy - k * h / 2) / k], [0, 0, 1]])
    return crop @ m


def apply_upright(img, lines, strength=1.0, params=None, whole=False):
    """Image PIL redressée (même taille). `params` évite de refaire
    l'optimisation quand seule la force change."""
    w, h = img.size
    if params is None:
        params = upright_params(lines, w, h)
    m = upright_homography(params, w, h, strength, whole)
    arr = cv2.warpPerspective(np.asarray(img), m, (w, h),
                              flags=cv2.INTER_LANCZOS4,
                              borderMode=(cv2.BORDER_CONSTANT if whole
                                          else cv2.BORDER_REPLICATE))
    return Image.fromarray(arr)


# ── Masques locaux (onglet Masques de Retouche photo) ───────────────────
# Géométrie en fractions de la largeur / hauteur de l'image.
MASK_ADJ_KEYS = ("exposure", "contrast", "highlights", "shadows", "whites",
                 "blacks", "saturation", "vibrance", "white_balance", "hue")


def new_mask(kind):
    m = {"type": kind, "enabled": True, "invert": False, "feather": 50}
    m.update({k: 0 for k in MASK_ADJ_KEYS})
    m["out"] = {k: 0 for k in MASK_ADJ_KEYS}  # réglages hors du masque
    if kind == "radial":
        m.update(cx=0.5, cy=0.5, rx=0.25, ry=0.25)
    elif kind == "depth":
        m.update(near=0, far=40)  # % de la carte : 0 proche, 100 loin
    elif kind == "ia":
        m.update(prompt="", feather=1)  # contour déjà net (retour user)
    else:
        m.update(x0=0.5, y0=0.25, x1=0.5, y1=0.6)
    return m


_src_depth = {}
# Carte NB3 au lieu de la carte locale (réglage « Carte » de la photo,
# posé par le rendu) ; la locale reste le repli.
# ponytail: global partagé par les fils de rendu, une photo à la fois.
depth_nb3 = False
_NB3_DIR = os.path.join(os.path.expanduser("~"), ".cache", "hub_models",
                        "nb3")


def _nb3_thumb(pil_img):
    return np.asarray(pil_img.convert("RGB").resize(
        (16, 16), Image.Resampling.BOX), np.float32) / 255.0


def _nb3_prefix(pil_img, what):
    """Préfixe des fichiers d'une demande pour ces proportions ; la
    photo est reconnue à sa vignette 16x16 (aperçu réduit, plein et
    export partagent la carte, comme _depth_find)."""
    import hashlib
    h = hashlib.sha1(
        f"{what}|{pil_img.width / pil_img.height:.2f}".encode())
    return os.path.join(_NB3_DIR, h.hexdigest()[:16])


def nb3_cached(pil_img, what):
    """Carte NB3 en cache (float 0..1, taille de la carte) ou None.
    Le rendu ne fait jamais d'appel payant : seulement le cache."""
    import glob
    thumb = None
    for npy in glob.glob(_nb3_prefix(pil_img, what) + "_*.npy"):
        if thumb is None:
            thumb = _nb3_thumb(pil_img)
        if float(np.abs(np.load(npy) - thumb).max()) < 0.03:
            return np.asarray(Image.open(npy[:-4] + ".png").convert("L"),
                              np.float32) / 255.0
    return None


def nb3_compute(pil_img, what):
    """Appel NB3 (payant, ~0,05 $) puis mise en cache. what = "depth"
    ou le texte d'une sélection (« la robe »)."""
    import ai_tools
    prompt = (ai_tools.NB3_DEPTH_PROMPT if what == "depth"
              else ai_tools.NB3_MASK_PROMPT.format(what=what))
    out = ai_tools.nb3_map(pil_img, prompt)
    out.thumbnail((2048, 2048))
    os.makedirs(_NB3_DIR, exist_ok=True)
    base = f"{_nb3_prefix(pil_img, what)}_{time.time_ns()}"
    out.save(base + ".png")
    np.save(base + ".npy", _nb3_thumb(pil_img))
    _src_depth.clear()


def source_depth(pil_img, fix=None):
    """Carte de profondeur (0 proche .. 1 loin) de la photo source, pour
    les masques Profondeur ; gardée tant que la source ne change pas.
    Un autre objet de la même photo (proxy refait, aperçu réduit,
    export) ne refait que la mise à la taille : l'inférence est en
    cache par contenu (depth_map). `fix` : traits du pinceau de
    profondeur (depth_fix), seule la correction est recalculée quand
    ils changent."""
    hit = _src_depth.get(id(pil_img))
    if hit is None or hit[0]() is not pil_img or hit[4] != depth_nb3:
        # 1280 px suffisent (masques et zones sont agrandis ensuite) :
        # en pleine définition, 2 Go de mémoire sur le Pi.
        small = pil_img.convert("RGB")
        small.thumbnail((1280, 1280))
        src = np.asarray(small, np.float32) / 255.0
        nb3 = nb3_cached(pil_img, "depth") if depth_nb3 else None
        if nb3 is not None:
            far = 1 - cv2.resize(nb3, small.size,
                                 interpolation=cv2.INTER_AREA)
        else:
            far = _snap(src, _depth_infer(src))
        # ponytail: 3 entrées (aperçu réduit, aperçu plein, export).
        if len(_src_depth) >= 3:
            _src_depth.pop(next(iter(_src_depth)))
        hit = (weakref.ref(pil_img), far, np.asarray(small), {},
               depth_nb3)
        _src_depth[id(pil_img)] = hit
    if not fix:
        return hit[1]
    memo, key = hit[3], repr(fix)
    done = memo.get("fixed")
    if done is None or done[0] != key:
        # Un seul tuple : deux fils (aperçu, carte affichée) ne mêlent
        # jamais la clé de l'un à la carte de l'autre.
        done = memo["fixed"] = (key, depth_fix(hit[1], hit[2], fix, memo))
    return done[1]


# Pinceau de profondeur : un trait = {"p": [[x, y], ...] en 0..1 de la
# photo, "r": rayon en part du grand côté, "v": distance peinte 0..1
# (None = gomme), "e": suit les contours}.
def _fix_alpha(rgb, s):
    """Couverture 0..1 d'un trait sur la carte : (y0, x0, tableau) de la
    zone touchée seulement. Suivi des contours : sous le trait, seul ce
    qui se distingue du fond qui l'entoure est pris (une flèche fine
    peinte large ressort, le ciel autour non), puis filtre guidé sur la
    photo pour coller aux bords."""
    h, w = rgb.shape[:2]
    rp = max(0.7, float(s.get("r", 0.01)) * max(h, w))
    pts = np.float64(s.get("p") or [[0.5, 0.5]]).reshape(-1, 2) * (w, h)
    m = int(rp * 4) + 8
    x0 = max(0, int(pts[:, 0].min()) - m)
    y0 = max(0, int(pts[:, 1].min()) - m)
    x1 = min(w, int(pts[:, 0].max()) + m + 1)
    y1 = min(h, int(pts[:, 1].max()) + m + 1)
    if x1 <= x0 or y1 <= y0:
        return 0, 0, np.zeros((0, 0), np.float32)
    roi = rgb[y0:y1, x0:x1].astype(np.float32) / 255.0
    a = stroke_layer(roi.shape[:2], pts - (x0, y0), rp,
                     (1, 1)).astype(np.float32) / 255.0
    if s.get("v") is None:
        return y0, x0, a  # gomme : le trait tel quel
    g = roi.mean(axis=2)
    if s.get("e", True):
        # Fond = couleurs autour du trait, prolongées dessous
        # (convolution normalisée) ; seuil selon le grain de ce fond.
        out = (cv2.dilate((a > 0.01).astype(np.uint8),
                          np.ones((3, 3), np.uint8)) == 0)
        out = out.astype(np.float32)
        sig = max(2.0, 1.5 * rp)
        den = cv2.GaussianBlur(out, (0, 0), sig) + 1e-6
        bg = cv2.GaussianBlur(roi * out[..., None], (0, 0), sig) \
            / den[..., None]
        diff = ((roi - bg) ** 2).sum(axis=2)
        t = 3 * np.sqrt(cv2.GaussianBlur(diff * out, (0, 0), sig) / den) \
            + 0.02
        fg = np.clip((np.sqrt(diff) - 0.5 * t) / t, 0, 1)
        a = np.clip(_guided(g, a * fg, 3, 1e-4), 0, 1) * a
    else:
        a = np.clip(_guided(g, a, max(3, int(rp)) | 1, 1e-3), 0, 1)
    return y0, x0, a.astype(np.float32)


def depth_fix(far, rgb, strokes, memo=None):
    """Carte `far` corrigée par les traits du pinceau, dans l'ordre :
    d = d * (1 - m) + v * m. `rgb` : la photo (uint8) à la taille de
    la carte. `memo` garde la couverture de chaque trait : un nouveau
    trait ne recalcule que le sien."""
    cache = {} if memo is None else memo.setdefault("alpha", {})
    if len(cache) > 400:
        cache.clear()
    cover = np.zeros(far.shape, np.float32)
    val = np.zeros(far.shape, np.float32)  # valeur × couverture
    for s in strokes:
        k = repr(s)
        if k not in cache:
            cache[k] = _fix_alpha(rgb, s)
        y0, x0, a = cache[k]
        if not a.size:
            continue
        sl = (slice(y0, y0 + a.shape[0]), slice(x0, x0 + a.shape[1]))
        val[sl] *= 1 - a
        cover[sl] *= 1 - a
        if s.get("v") is not None:
            val[sl] += float(s["v"]) * a
            cover[sl] += a
    return np.clip(far * (1 - cover) + val, 0, 1).astype(np.float32)


def mask_array(m, w, h, depth=None, src=None):
    """Masque float32 (h, w) dans [0, 1] : 1 = effet complet. Calculé
    à 1024 px au plus puis agrandi (masque lisse : rien ne se perd, et
    pas de grilles de 100 Mo sur un plein format)."""
    k = min(1.0, 1024 / max(w, h))
    if k < 1:
        small = mask_array(m, max(1, round(w * k)), max(1, round(h * k)),
                           depth, src)
        return cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)
    if m["type"] == "ia":
        a = (nb3_cached(src, m["prompt"])
             if src is not None and m.get("prompt") else None)
        if a is None:
            return np.zeros((h, w), np.float32)
        a = cv2.resize(a, (w, h), interpolation=cv2.INTER_AREA)
        r = int(max(w, h) * m.get("feather", 0) / 2000) * 2 + 1
        if r > 1:
            a = cv2.GaussianBlur(a, (r, r), 0)
        return 1 - a if m.get("invert") else a
    if m["type"] == "depth":
        if depth is None:
            return np.zeros((h, w), np.float32)
        d = cv2.resize(depth.astype(np.float32), (w, h),
                       interpolation=cv2.INTER_LINEAR)
        f = max(m.get("feather", 50), 1) / 200
        t = np.clip(np.minimum(d - m["near"] / 100,
                               m["far"] / 100 - d) / f + 1, 0, 1)
        t = t * t * (3 - 2 * t)
        return 1 - t if m.get("invert") else t
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
    xs = (xs + 0.5) / w
    ys = (ys + 0.5) / h
    if m["type"] == "radial":
        d = np.hypot((xs - m["cx"]) / max(m["rx"], 1e-3),
                     (ys - m["cy"]) / max(m["ry"], 1e-3))
        f = max(m.get("feather", 50), 1) / 100
        t = np.clip((1 - d) / f, 0, 1)
    else:
        # Effet plein du côté de (x0, y0), nul au-delà de (x1, y1) ;
        # distances en pixels pour rester perpendiculaires à l'écran.
        vx, vy = (m["x1"] - m["x0"]) * w, (m["y1"] - m["y0"]) * h
        n2 = vx * vx + vy * vy or 1.0
        t = 1 - np.clip(((xs - m["x0"]) * w * vx
                         + (ys - m["y0"]) * h * vy) / n2, 0, 1)
    t = t * t * (3 - 2 * t)  # smoothstep : transition douce
    return 1 - t if m.get("invert") else t


# Mélangeur de couleurs : centres de teinte (degrés) des 8 pastilles.
HSL_BANDS = {"rouge": 0, "orange": 30, "jaune": 60, "vert": 120,
             "cyan": 180, "bleu": 220, "violet": 270, "magenta": 310}


def _hsl_weights(hue):
    """Poids (somme = 1) de chaque bande pour des teintes en degrés —
    fondu gaussien circulaire entre bandes voisines."""
    raw = {}
    for name, centre in HSL_BANDS.items():
        d = np.abs((hue - centre + 180) % 360 - 180)
        raw[name] = np.exp(-0.5 * (d / 22.0) ** 2)
    total = sum(raw.values()) + 1e-6
    return {k: v / total for k, v in raw.items()}


def nearest_hsl_band(rgb):
    """Pastille la plus proche d'une couleur (r, g, b) 0..255 — pipette.
    Couleur presque grise : « autres »."""
    px = np.uint8([[list(rgb)]])
    h, s, _ = cv2.cvtColor(px, cv2.COLOR_RGB2HSV_FULL)[0, 0]
    if s < 25:
        return "autres"
    w = _hsl_weights(np.float32(h) * 360 / 256)
    return max(w, key=lambda k: float(w[k]))


def _range_weight(hue, start, end, soft=15.0):
    """Poids 0..1 d'une plage de teintes de `start` à `end` (degrés, sens
    croissant, passe par 0 si end < start), bords fondus sur `soft`°."""
    span = (end - start) % 360 or 360
    pos = (hue - start) % 360
    inside = np.minimum(pos, span - pos)
    out = np.minimum(np.abs(pos - span), 360 - pos)
    return np.where(pos <= span, np.clip(inside / soft + 0.5, 0, 1),
                    np.clip(0.5 - out / soft, 0, 1))


def hsl_mixer(image, bands):
    """Teinte / saturation / luminosité par couleur. `bands` :
    {nom: {"h", "s", "l"}} en -100..100, « autres » couvrant tout ce
    qu'aucune bande touchée ne couvre. Gris protégés (faible
    saturation d'origine), tons chair protégés de « autres »."""
    touched = {k: v for k, v in bands.items()
               if any(v.get(c, 0) for c in "hsl")}
    if not touched:
        return image
    rgb = np.asarray(image.convert("RGB"), np.float32) / 255
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    # Poids calculés sur une version lissée : dans les zones presque
    # grises (brume, ciel) la teinte pixel par pixel n'est que du bruit
    # et ferait basculer chaque pixel d'une bande à l'autre (grain).
    sigma = max(1.5, min(rgb.shape[:2]) / 400)
    soft = cv2.cvtColor(cv2.GaussianBlur(rgb, (0, 0), sigma),
                        cv2.COLOR_RGB2HSV)
    hb, sb = soft[..., 0], soft[..., 1]
    weights = _hsl_weights(hb)
    pl = touched.get("plage")
    if pl:
        weights["plage"] = _range_weight(hb, pl.get("from", 0),
                                         pl.get("to", 120))
    other = np.clip(1 - sum(w for k, w in weights.items()
                            if k in touched), 0, 1)
    # Chair : teinte ~10-45°, saturation moyenne.
    skin = (np.exp(-0.5 * (((hb - 25 + 180) % 360 - 180) / 14) ** 2)
            * np.clip((sb - 0.1) / 0.15, 0, 1) * np.clip((0.75 - sb) / 0.2,
                                                       0, 1))
    other = other * (1 - 0.8 * skin)
    weights["autres"] = other
    dh = np.zeros_like(h)
    ds = np.zeros_like(h)
    dl = np.zeros_like(h)
    for k, adj in touched.items():
        w = weights.get(k)
        if w is None:
            continue
        dh += w * adj.get("h", 0)
        ds += w * adj.get("s", 0)
        dl += w * adj.get("l", 0)
    guard = np.clip((sb - 0.04) / 0.16, 0, 1)
    dh, ds, dl = (cv2.GaussianBlur(m, (0, 0), sigma) for m in (dh, ds, dl))
    dh, ds, dl = dh * guard / 100, ds * guard / 100, dl * guard / 100
    h = (h + dh * 30) % 360
    s = np.where(ds > 0, s + (1 - s) * s * ds, s * (1 + ds))
    v = v * np.exp2(dl * 0.8)
    hsv = np.dstack([h, np.clip(s, 0, 1), np.clip(v, 0, 1)])
    out = cv2.cvtColor(hsv.astype(np.float32), cv2.COLOR_HSV2RGB)
    return Image.fromarray((np.clip(out, 0, 1) * 255 + 0.5
                            ).astype(np.uint8))


def _disc(r):
    r = max(1, int(round(r)))
    k = np.zeros((2 * r + 1, 2 * r + 1), np.float32)
    cv2.circle(k, (r, r), r, 1.0, -1, cv2.LINE_AA)
    return k / k.sum()


def add_bokeh(pil_img, amount=30, focus=0.2, dof=10, highlights=50,
              depth=None, soft=40):
    """Flou d'objectif selon la profondeur : net autour de `focus`
    (0 proche .. 1 loin) sur `dof` %, disques de bokeh au-delà.
    amount : rayon max en ‰ du grand côté ; highlights : éclat des
    points lumineux ; soft : largeur (%) du dégradé net → flou. Flous calculés à 1500 px au plus (assez pour du
    flou), la zone nette garde la pleine résolution."""
    if depth is None or amount <= 0:
        return pil_img
    img = np.asarray(pil_img.convert("RGB"), np.float32) / 255.0
    h, w = img.shape[:2]
    d = cv2.resize(depth.astype(np.float32), (w, h),
                   interpolation=cv2.INTER_LINEAR)
    half = dof / 200.0
    # Dégradé progressif (retour user) : pas de saut net/flou.
    t = np.clip((np.abs(d - focus) - half) / max(0.02, soft / 100), 0, 1)
    t = t * t * (3 - 2 * t)
    k = min(1.0, 1500 / max(h, w))
    sw, sh = max(8, int(w * k)), max(8, int(h * k))
    small = cv2.resize(img, (sw, sh), interpolation=cv2.INTER_AREA)
    lin = small ** 2.2  # flou en lumière linéaire : vrais disques
    lum = lin.mean(axis=2, keepdims=True)
    lin = lin * (1 + highlights / 25 * np.clip(lum - 0.6, 0, 1) / 0.4)
    rmax = amount / 1000 * max(sw, sh)
    levels = 5
    ts = cv2.resize(t, (sw, sh), interpolation=cv2.INTER_AREA) * levels
    layers = [small]
    for i in range(1, levels + 1):
        # Convolution normalisée : seuls les pixels au moins aussi flous
        # que ce niveau y contribuent, le sujet net ne bave pas en halo
        # sur le fond.
        m = np.clip(ts - (i - 1), 0, 1)
        k_ = _disc(rmax * i / levels)
        b = cv2.filter2D(lin * m[..., None], -1, k_)
        n = cv2.filter2D(m, -1, k_)[..., None]
        b = np.where(n > 1e-3, b / np.maximum(n, 1e-3), lin)
        layers.append(np.clip(b, 0, 1) ** (1 / 2.2))
    layers = [cv2.resize(x, (w, h), interpolation=cv2.INTER_LINEAR)
              for x in layers]
    layers[0] = img
    idx = t * levels
    out = np.zeros_like(img)
    for i, layer in enumerate(layers):
        wgt = np.clip(1 - np.abs(idx - i), 0, 1)[..., None]
        out += layer * wgt
    return Image.fromarray(np.clip(out * 255 + 0.5, 0, 255).astype(np.uint8))
