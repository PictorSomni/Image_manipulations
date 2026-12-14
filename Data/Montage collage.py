# -*- coding: utf-8 -*-
"""
Prépare un montage photo (mosaïque à tailles variables, façon scrapbook)
sur un canevas à la taille finale demandée par le client, à partir de
toutes les images d'un dossier.

Répartit les photos par un partage récursif de l'aire du canevas
proportionnel au poids (COLLAGE_SIZE_VARIATION) de chacune — garantit par
construction que les tuiles couvrent TOUT le canevas, sans trou ni
recouvrement entre elles (le seul chevauchement volontaire vient de la
photo centrale, cf. plus bas). Une légère rotation
(COLLAGE_ROTATION_VARIATION) peut ensuite être appliquée à chaque tuile, à
taille pleine (pas rétrécie) : elle déborde donc légèrement sur ses
voisines à ses coins, comme un vrai tas de photos posées. Une marge de
sécurité (COLLAGE_SAFE_MARGIN_CM) tient la mosaïque éloignée du bord réel
du canevas, pour limiter le risque de détail important coupé au massicot.
Une photo peut être désignée comme centrale (COLLAGE_CENTER_FILE,
agrandie, posée au milieu, jamais pivotée) et d'autres comme mises en
avant (COLLAGE_FEATURED_FILES, agrandies).

Produit un fichier .psd avec chaque photo sur son propre calque déjà
placé (calque complet, sous un masque rectangulaire déplaçable pour
révéler ce que le cadrage automatique avait coupé) — reste à retoucher
les bords (flou, ombre) et poser le fond dans Affinity. Si pytoshop
n'est pas installé, un aperçu PNG à taille réelle (``Montage/apercu.png``,
fond transparent) est produit à la place.

Variables d'environnement :
  FOLDER_PATH              — dossier source (défaut : répertoire du script).
  SELECTED_FILES           — liste de noms séparés par ``|`` (filtre optionnel).
  COLLAGE_WIDTH_CM         — largeur du canevas final, en cm.
  COLLAGE_HEIGHT_CM        — hauteur du canevas final, en cm.
  COLLAGE_DPI              — résolution en ppp (défaut CONSTANTS.DPI).
  COLLAGE_SIZE_VARIATION   — 0-100, écart de taille entre photos (défaut CONSTANTS.COLLAGE_SIZE_VARIATION_DEFAULT).
  COLLAGE_ROTATION_VARIATION — 0-100, amplitude de rotation (défaut CONSTANTS.COLLAGE_ROTATION_VARIATION_DEFAULT).
  COLLAGE_SAFE_MARGIN_CM   — marge de sécurité près des bords, en cm (défaut CONSTANTS.COLLAGE_SAFE_MARGIN_CM_DEFAULT).
  COLLAGE_CENTER_FILE      — nom d'une photo à poser au centre, agrandie (optionnel).
  COLLAGE_FEATURED_FILES   — noms de photos à mettre en avant, séparés par ``|`` (optionnel).
  COLLAGE_SEED             — graine aléatoire (optionnel, pour reproduire un tirage).
  COLLAGE_GRID_MAX_PER_SHEET — mode grille : nb max de photos par feuille (2/4/8/9, 0 = toutes sur une seule feuille).

Dépendances : Pillow, numpy (déjà requis par image_ops), pytoshop, six
  (pour le .psd — sans pytoshop, seul l'aperçu PNG est produit).
"""


#############################################################
#                          IMPORTS                          #
#############################################################
import math
import os
import re
import random
import sys
from pathlib import Path

from PIL import Image, ImageOps

sys.path.insert(0, str(Path(__file__).resolve().parent))
import CONSTANTS
import image_ops

#############################################################
#                           PATH                            #
#############################################################
PATH = Path(os.environ.get("FOLDER_PATH", str(Path(__file__).resolve().parent)))

# Une photo mise en avant (mais pas centrale) reçoit un poids ~60% plus
# élevé dans le partage de l'aire (cf. _squarify) — assez pour se voir
# nettement dans le tas sans écraser le reste (pas exposé en réglage : un
# multiplicateur de plus n'apporterait rien que la case à cocher ne dise
# déjà, cf. retour user).
FEATURED_SCALE_BOOST = 1.6

# "Cover" (cf. fit_and_rotate) peut, avec une case d'aspect très différent
# de la photo, recadrer une part écrasante de l'image — "certaines images
# sont bien tronquées" (retour user, même après _squarify qui limite mais
# n'élimine pas totalement les cases très allongées, ex. un seul item
# restant après un tirage de poids très inégal). Ce plafond limite la
# perte à MAX_CROP_FRACTION du côté le plus recadré : au-delà, mieux vaut
# un peu d'espace vide sur le côté opposé qu'une photo méconnaissable.
MAX_CROP_FRACTION = 0.5

#############################################################
#                          LAYOUT                            #
#############################################################

def _row_worst_ratio(row, side, total_weight, total_area):
    """Pire ratio largeur/hauteur qu'aurait un item de `row` (liste de
    (poids, clé)) si cette rangée partageait `side` (le plus petit côté
    du rectangle courant) — plus ce ratio est proche de 1, plus les items
    de la rangée seraient carrés. Utilisé par _squarify pour décider
    combien d'items regrouper dans une même rangée."""
    row_weight = sum(wt for wt, _ in row)
    if row_weight <= 0 or side <= 0 or total_weight <= 0:
        return float("inf")
    row_len = total_area * (row_weight / total_weight) / side
    if row_len <= 0:
        return float("inf")
    worst = 0.0
    for wt, _ in row:
        item_side = total_area * (wt / total_weight) / row_len
        if item_side <= 0:
            return float("inf")
        worst = max(worst, row_len / item_side, item_side / row_len)
    return worst


def _squarify(items, x, y, w, h):
    """Treemap « squarified » (Bruls, Huizing, van Wijk 1999) : partitionne
    (x, y, w, h) en autant de sous-rectangles que d'`items` (liste de
    (poids, clé)), chacun proportionnel à son poids. Construit une rangée
    à la fois le long du plus petit côté courant, en y ajoutant des items
    tant que ça n'aggrave pas le pire ratio largeur/hauteur de la rangée
    (cf. _row_worst_ratio) — contrairement à une coupe binaire simple qui
    peut créer des bandes très allongées avec un fort écart de poids
    (retour user : "certaines images sont bien tronquées" — une case
    beaucoup trop large ou haute force un recadrage très agressif de la
    photo qui doit la remplir), ça garde les cases proches du carré.

    L'union des rectangles renvoyés couvre EXACTEMENT (x, y, w, h), sans
    trou ni recouvrement entre eux — la garantie "jamais de fond visible,
    jamais deux photos qui se chevauchent" reste intacte.

    Renvoie une liste de (clé, x, y, w, h)."""
    remaining = sorted(items, key=lambda t: -t[0])
    result = []
    rx, ry, rw, rh = x, y, w, h
    while remaining:
        if len(remaining) == 1:
            result.append((remaining[0][1], rx, ry, rw, rh))
            break
        total = sum(wt for wt, _ in remaining)
        side = min(rw, rh)
        row = [remaining[0]]
        best = _row_worst_ratio(row, side, total, rw * rh)
        i = 1
        while i < len(remaining):
            trial = row + [remaining[i]]
            trial_worst = _row_worst_ratio(trial, side, total, rw * rh)
            if trial_worst > best:
                break
            row, best = trial, trial_worst
            i += 1
        remaining = remaining[len(row):]
        row_weight = sum(wt for wt, _ in row)
        last_row = not remaining
        if rw >= rh:
            # Dernière rangée : consomme tout ce qu'il reste (évite qu'une
            # dérive d'arrondi cumulée sur les rangées précédentes laisse
            # un reliquat de largeur non attribué).
            row_len = rw if last_row else min(rw - 1, max(1, round(rw * row_weight / total)))
            cy, cum = ry, 0.0
            for idx, (wt, key) in enumerate(row):
                cum += wt
                next_cy = ry + rh if idx == len(row) - 1 else ry + round(rh * cum / row_weight)
                result.append((key, rx, cy, row_len, next_cy - cy))
                cy = next_cy
            rx, rw = rx + row_len, rw - row_len
        else:
            row_len = rh if last_row else min(rh - 1, max(1, round(rh * row_weight / total)))
            cx, cum = rx, 0.0
            for idx, (wt, key) in enumerate(row):
                cum += wt
                next_cx = rx + rw if idx == len(row) - 1 else rx + round(rw * cum / row_weight)
                result.append((key, cx, ry, next_cx - cx, row_len))
                cx = next_cx
            ry, rh = ry + row_len, rh - row_len
    return result


def _distribute_into_regions(items, regions):
    """Répartit `items` (liste de (poids, clé)) entre les `regions`
    (liste de (x, y, w, h)) en visant, pour chacune, une part de poids
    proportionnelle à son aire — glouton (du plus gros item au plus
    petit, chacun assigné à la région la plus en retard sur sa part
    cible) : pas besoin de l'optimal, juste d'une répartition qui garde
    une densité de photos comparable dans chaque région. Renvoie une
    liste (même ordre que `regions`) de listes d'items."""
    total_area = sum(w * h for _, _, w, h in regions) or 1
    total_weight = sum(wt for wt, _ in items) or 1
    targets = [total_weight * (rw * rh / total_area) for _, _, rw, rh in regions]
    assigned = [0.0] * len(regions)
    result = [[] for _ in regions]
    for wt, key in sorted(items, key=lambda t: -t[0]):
        idx = min(range(len(regions)), key=lambda i: assigned[i] - targets[i])
        result[idx].append((wt, key))
        assigned[idx] += wt
    return result


def compute_layout(photo_keys, canvas_w, canvas_h, size_variation,
                   rotation_variation, seed=None, margin_px=0,
                   center_key=None, featured_keys=frozenset()):
    """Place chaque clé de `photo_keys` sur le canevas (moins `margin_px`
    de marge sur chaque bord) par un partage récursif de l'aire disponible
    proportionnel au poids de chacune (cf. _squarify) — les tuiles
    couvrent ainsi TOUJOURS tout le canevas, sans trou ni recouvrement de
    base entre elles, quel que soit le nombre de photos. `size_variation`
    (0-100) pilote l'écart entre les poids : 0 = tous égaux (mosaïque
    régulière), 100 = certaines tuiles nettement plus grandes que
    d'autres. Une rotation (`rotation_variation`, 0-100) peut ensuite être
    appliquée à chaque tuile, À TAILLE PLEINE (pas rétrécie) : une tuile
    pivotée déborde donc légèrement sur ses voisines à ses coins, comme
    un vrai tas de photos posées — préféré à un rétrécissement (retour
    user : "quand je modifie la rotation, la taille des images est
    réduite, laissant apparaître plus de vide" — rétrécir pour ne jamais
    déborder allait à l'encontre du remplissage maximal). Le débordement
    reste borné (angle max ±28°, cf. plus bas) et localisé aux tuiles
    immédiatement voisines — jamais le chevauchement quasi total que
    provoquait l'ancien curseur Position (supprimé).

    `center_key`, si présent dans `photo_keys`, obtient une case agrandie
    au milieu du canevas, jamais pivotée — mais reste une case du MÊME
    partage que les autres : sa place est réservée au centre puis les
    autres photos sont mosaïquées tout autour (haut/bas/gauche/droite),
    toujours sans trou ni recouvrement (retour user : la centrale ne doit
    plus être collée par-dessus un montage déjà complet une fois celui-ci
    construit sans elle — ça cachait les photos en dessous, "pas
    vraiment ce qui est recherché"). Les clés de `featured_keys`
    reçoivent un poids plus élevé dans le partage — donc une case
    proportionnellement plus grande.

    Renvoie une liste de (center_x, center_y, box_w, box_h, angle_deg)
    dans le MÊME ORDRE que `photo_keys` (donc aussi l'ordre d'empilement,
    la centrale mise à part — toujours dessinée en dernier, cf.
    render_montage)."""
    rng = random.Random(seed)
    usable_w = max(1, canvas_w - 2 * margin_px)
    usable_h = max(1, canvas_h - 2 * margin_px)

    others = [k for k in photo_keys if k != center_key]
    size_t = max(0.0, min(1.0, size_variation / 100)) ** 0.6
    rotation_t = max(0.0, min(1.0, rotation_variation / 100))

    weights = []
    for key in others:
        # Asymétrique (-0.7 à +2.2) plutôt que centré sur 1 : quelques
        # photos nettement plus grandes que la moyenne, comme un vrai
        # scrapbook composé à la main plutôt qu'une mosaïque uniformément
        # redimensionnée. Plage élargie (retour user : "augmenter les
        # différences de taille quand on pousse le slider" — mesuré,
        # ratio d'aire moyen max/min entre tuiles : x3.1 à 100% avant
        # cet élargissement, x6 après, pour un vide qui reste comparable
        # ~5% grâce à la mosaïque garantie sans trou, cf. _squarify).
        weight = max(0.2, 1 + rng.uniform(-0.7, 2.2) * size_t)
        if key in featured_keys:
            weight *= FEATURED_SCALE_BOOST
        weights.append((weight, key))
    # Mélange avant le partage récursif (qui trie par poids en interne) :
    # sans ça, deux photos consécutives dans `photo_keys` finiraient
    # presque toujours voisines sur le canevas.
    rng.shuffle(weights)

    has_center = center_key is not None and center_key in photo_keys
    placed = {}

    # _squarify trie ses items par poids décroissant en interne (utile à
    # l'algorithme, cf. sa docstring) : les photos les plus lourdes
    # (mises en avant) tombent donc TOUJOURS dans la première rangée
    # traitée, donc toujours dans le même coin du canevas — le mélange
    # de `weights` ci-dessus n'a aucun effet là-dessus puisque _squarify
    # re-trie de toute façon (retour user : "à part être mis en haut à
    # gauche, le fait de mettre des images en avant ne change rien").
    # Un miroir horizontal/vertical aléatoire, appliqué UNE FOIS à tout
    # le tirage, casse ce biais sans toucher à la qualité du pavage
    # (une réflexion d'un pavage sans trou/recouvrement reste un pavage
    # sans trou/recouvrement).
    flip_x = rng.random() < 0.5
    flip_y = rng.random() < 0.5

    def _place_group(group, rx, ry, rw, rh):
        for key, x, y, w, h in _squarify(group, rx, ry, rw, rh):
            if flip_x:
                x = margin_px + (usable_w - (x - margin_px) - w)
            if flip_y:
                y = margin_px + (usable_h - (y - margin_px) - h)
            angle = rng.uniform(-28, 28) * rotation_t
            placed[key] = (x + w / 2, y + h / 2, w, h, angle)

    if has_center:
        # Taille "nominale" de référence : l'aire moyenne qu'aurait une
        # tuile si le canevas était partagé également entre toutes les
        # autres photos, à l'aspect ratio du canevas — sert juste à faire
        # ressortir la centrale un peu au-dessus de cette moyenne, sans
        # écraser le reste de la mosaïque (retour user : "elle peut être
        # légèrement plus grande mais pas prendre toute la place" — x2.2
        # en linéaire, donc presque x5 en aire, était bien trop agressif).
        count = max(1, len(others))
        nominal_w = usable_w / math.sqrt(count)
        nominal_h = usable_h / math.sqrt(count)
        center_w = min(usable_w * 0.6, nominal_w * 1.4)
        center_h = min(usable_h * 0.6, nominal_h * 1.4)
        placed[center_key] = (canvas_w / 2, canvas_h / 2, center_w, center_h, 0.0)

    if others:
        if not has_center:
            _place_group(weights, margin_px, margin_px, usable_w, usable_h)
        else:
            # Réserve la case centrale (ci-dessus) comme un vrai TROU dans
            # la mosaïque plutôt que de construire le montage sans elle
            # puis de la recoller par-dessus à la fin (retour user :
            # "vient le recoller au-dessus de tout ensuite, ce qui n'est
            # pas vraiment ce qui est recherché" — ça cachait les photos
            # en dessous). Les autres photos mosaïquent les 4 bandes
            # (haut/bas/gauche/droite) qui encadrent ce trou — union des
            # 5 rectangles = tout le canevas, sans trou ni recouvrement.
            cx0 = margin_px + (usable_w - center_w) / 2
            cy0 = margin_px + (usable_h - center_h) / 2
            top_h = cy0 - margin_px
            bottom_y = cy0 + center_h
            bottom_h = (margin_px + usable_h) - bottom_y
            left_w = cx0 - margin_px
            right_x = cx0 + center_w
            right_w = (margin_px + usable_w) - right_x
            regions = [
                (margin_px, margin_px, usable_w, top_h),
                (margin_px, bottom_y, usable_w, bottom_h),
                (margin_px, cy0, left_w, center_h),
                (right_x, cy0, right_w, center_h),
            ]
            regions = [r for r in regions if r[2] > 0 and r[3] > 0]
            if regions:
                for region, group in zip(regions, _distribute_into_regions(weights, regions)):
                    if group:
                        _place_group(group, *region)
            else:
                # La centrale occupe déjà (quasi) tout l'espace utile :
                # pas de place pour un cadre autour, filet de sécurité
                # plutôt que de perdre des photos (posées par-dessus,
                # comme avant).
                _place_group(weights, margin_px, margin_px, usable_w, usable_h)

    return [placed[k] for k in photo_keys]


def compute_grid_layout(count, canvas_w, canvas_h, margin_px=0, gap_px=0):
    """Découpe le canevas en une grille rows x cols de cases TOUTES
    identiques (retour user : "j'aurais divisé la surface en 3 parties
    égales", pas des bandes inégales) — seuls les couples (rows, cols)
    qui multiplient exactement à `count` sont considérés, sans case vide
    ni recouvrement ; le couple le plus proche du ratio du canevas est
    choisi (ex. 9 → 3x3, 3 → 1x3 ou 3x1 selon l'orientation, 5 (premier)
    → 1x5/5x1, seules factorisations exactes possibles).

    `gap_px` sépare les cases voisines ; `margin_px` sépare la grille du
    bord de la feuille — les deux écarts sont pleins (pas la moitié
    chacun) pour rester visuellement identiques (retour user : le bord
    de la feuille paraissait plus épais que l'écart entre les photos,
    car l'ancien calcul ajoutait margin_px PUIS la moitié du gap par
    case, cumulant les deux au bord). Renvoie une liste de (x, y, w, h)
    dans l'ordre 0..count-1."""
    def _usable(cols, rows):
        return (max(1, canvas_w - 2 * margin_px - (cols - 1) * gap_px),
               max(1, canvas_h - 2 * margin_px - (rows - 1) * gap_px))

    best = None
    for rows in range(1, count + 1):
        if count % rows:
            continue
        cols = count // rows
        usable_w, usable_h = _usable(cols, rows)
        mismatch = abs(math.log((usable_w / cols) / (usable_h / rows)))
        if best is None or mismatch < best[0]:
            best = (mismatch, rows, cols)
    _, rows, cols = best
    usable_w, usable_h = _usable(cols, rows)
    cell_w, cell_h = usable_w / cols, usable_h / rows
    cells = []
    for i in range(count):
        row, col = divmod(i, cols)
        x = margin_px + col * (cell_w + gap_px)
        y = margin_px + row * (cell_h + gap_px)
        cells.append((x, y, max(1, cell_w), max(1, cell_h)))
    return cells


def _contain_resize(image, box_w, box_h):
    """Redimensionne `image` pour tenir ENTIÈREMENT dans box_w x box_h
    (« contain » — préserve les proportions, pas de recadrage) ; l'appelant
    (render_grid_montage) centre le résultat sur fond blanc."""
    box_w, box_h = max(1, round(box_w)), max(1, round(box_h))
    ratio = min(box_w / image.width, box_h / image.height)
    new_size = (max(1, round(image.width * ratio)),
               max(1, round(image.height * ratio)))
    return image.resize(new_size, Image.Resampling.LANCZOS)


def render_grid_montage(photo_keys, canvas_w, canvas_h, margin_px, gap_px,
                        fit_mode, load_source,
                        log=lambda msg: print(msg, flush=True),
                        auto_rotate=True, slots=None, psd_layers=None,
                        dpi=CONSTANTS.DPI, size_of=None, labels=False):
    """Place chaque photo dans une grille auto-calculée (compute_grid_layout)
    sur fond blanc plein — prêt à imprimer directement, pas de calque PSD.
    `fit_mode` "cover" remplit chaque case (recadre, cf. fit_and_rotate) ;
    "contain" préserve les proportions de la photo (bande blanche dans la
    case, cf. _contain_resize) — les deux options demandées par un client
    (certaines photos ne doivent pas être recadrées).

    `slots` (retour user) : taille de grille demandée (ex. 9), qui peut
    dépasser le nombre de photos disponibles — les cases en trop restent
    blanches plutôt que de retomber sur une grille plus petite calculée sur
    le nombre réel de photos ; défaut (None) = une case par photo, comme
    avant.

    `auto_rotate` (retour user) : pivote la photo de 90° quand son
    orientation (portrait/paysage) ne correspond pas à celle de sa case —
    réduit le recadrage en "cover" et les bandes blanches en "contain".
    Désactivable pour respecter l'orientation d'origine des photos.
    `psd_layers` : liste à remplir (format de write_psd_file) avec un
    calque par case, pour la sortie PSD (retour user).
    `fit_mode` "actual" (100 %, retour user : cartes de visite) : chaque
    photo à sa taille réelle (pixels / ppp source * `dpi`), grille serrée
    centrée, écart `gap_px`. `size_of(key, source)` donne cette taille en
    px de planche (aperçu sur vignettes).
    Renvoie une image RGB."""
    count = slots or len(photo_keys)
    sizes = {}
    if fit_mode == "actual":
        cells = _actual_cells(photo_keys, count, canvas_w, canvas_h,
                              margin_px, gap_px, load_source, auto_rotate,
                              dpi, size_of, sizes)
    else:
        cells = compute_grid_layout(count, canvas_w, canvas_h,
                                    margin_px, gap_px)
    canvas = Image.new("RGB", (canvas_w, canvas_h), (255, 255, 255))
    total = len(photo_keys)
    # Planche contact (retour user) : nom du fichier sous chaque photo,
    # bande prise sur le bas de la case. Corps ~2,5 mm.
    label_h = 0
    if labels:
        from PIL import ImageDraw, ImageFont
        font_px = max(8, round(2.5 / 25.4 * dpi))
        label_h = round(font_px * 1.5)
        font = ImageFont.load_default(size=font_px)
        draw = ImageDraw.Draw(canvas)
    for index, (key, (x, y, w, h)) in enumerate(zip(photo_keys, cells),
                                                start=1):
        log(f"{index} / {total} — {key}")
        try:
            source = load_source(key)
        except Exception as exc:
            log(f"[WARN] {key} ignorée : {exc}")
            continue
        if source is None:
            continue
        box_w, box_h = max(1, round(w)), max(1, round(h) - label_h)
        if label_h:
            name = os.path.basename(str(key))
            while (len(name) > 4
                   and draw.textlength(name, font=font) > box_w):
                name = name[:-5] + "…"
            draw.text((round(x) + box_w / 2, round(y) + box_h
                       + label_h / 2), name, fill=(0, 0, 0), font=font,
                      anchor="mm")
        if auto_rotate and (source.width < source.height) != (box_w < box_h):
            source = source.transpose(Image.Transpose.ROTATE_90)
        if fit_mode == "actual":
            w, h = sizes.get(key, (box_w, box_h))
            if auto_rotate and (source.width < source.height) != (w < h):
                w, h = h, w
            resized = source.resize((max(1, w), max(1, h)),
                                    Image.Resampling.LANCZOS)
            tile = Image.new("RGBA", (box_w, box_h), (255, 255, 255, 255))
            tile.paste(resized, ((box_w - resized.width) // 2,
                                 (box_h - resized.height) // 2), resized)
        elif fit_mode == "contain":
            resized = _contain_resize(source, box_w, box_h)
            tile = Image.new("RGBA", (box_w, box_h), (255, 255, 255, 255))
            tile.paste(resized, ((box_w - resized.width) // 2,
                                 (box_h - resized.height) // 2), resized)
        else:
            # Fill-in = case TOUJOURS pleine, sans plafond de recadrage
            # (retour user : en "Respecter", paysage dans case portrait
            # laissait des bandes blanches) — Fit-in existe pour l'inverse.
            tile = fit_and_rotate(source, box_w, box_h, 0.0, max_crop=None)
        if tile.mode == "RGBA":
            flat = Image.new("RGB", tile.size, (255, 255, 255))
            flat.paste(tile, (0, 0), tile)
            tile = flat
        canvas.paste(tile, (round(x), round(y)))
        if psd_layers is not None:
            # Calque = photo COMPLÈTE (non recadrée), centrée comme sur la
            # planche, sous un masque de la taille de la case : on peut la
            # recaler dans Affinity (retour user), comme en mosaïque.
            full = (resized if fit_mode in ("contain", "actual")
                    else _cover_resize(source, box_w, box_h, None))
            left, top = round(x), round(y)
            psd_layers.append((
                key, full.convert("RGBA"),
                left + (box_w - full.width) // 2,
                top + (box_h - full.height) // 2,
                left, top, left + box_w, top + box_h))
    return canvas


def _native_size(source, dpi):
    """Taille réelle de `source` en px à `dpi` (ppp source, défaut DPI)."""
    src_dpi = source.info.get("dpi", (CONSTANTS.DPI,))[0] or CONSTANTS.DPI
    f = dpi / float(src_dpi)
    return round(source.width * f), round(source.height * f)


def _actual_cells(photo_keys, count, canvas_w, canvas_h, margin_px, gap_px,
                  load_source, auto_rotate, dpi, size_of, sizes):
    """Cases du mode 100 % : taille = plus grande photo, grille la plus
    compacte qui tient sur la planche, centrée."""
    cell_w = cell_h = 1
    for key in dict.fromkeys(photo_keys):
        try:
            source = load_source(key)
        except Exception:
            continue
        if source is None:
            continue
        try:
            w, h = size_of(key, source) if size_of else (None, None)
        except Exception:
            w = h = None
        if w is None:
            w, h = _native_size(source, dpi)
        sizes[key] = (w, h)
        cell_w, cell_h = max(cell_w, w), max(cell_h, h)
    avail_w = canvas_w - 2 * margin_px
    avail_h = canvas_h - 2 * margin_px

    def fits(cols, rows, cw, ch):
        return (cols * cw + (cols - 1) * gap_px <= avail_w
                and rows * ch + (rows - 1) * gap_px <= avail_h)

    best = None
    for cols in range(1, count + 1):
        rows = math.ceil(count / cols)
        for cw, ch in ((cell_w, cell_h), (cell_h, cell_w)):
            if auto_rotate or (cw, ch) == (cell_w, cell_h):
                over = 0 if fits(cols, rows, cw, ch) else 1
                turned = (cw, ch) != (cell_w, cell_h)
                shape = abs(math.log((cols * cw + 1) / (rows * ch + 1))
                            - math.log((avail_w + 1) / (avail_h + 1)))
                score = (over, turned, shape)
                if best is None or score < best[0]:
                    best = (score, cols, rows, cw, ch)
    _, cols, rows, cw, ch = best
    left = (canvas_w - (cols * cw + (cols - 1) * gap_px)) / 2
    top = (canvas_h - (rows * ch + (rows - 1) * gap_px)) / 2
    return [(left + c * (cw + gap_px), top + r * (ch + gap_px), cw, ch)
            for r in range(rows) for c in range(cols)][:count]


def _cover_resize(image, box_w, box_h, max_crop=MAX_CROP_FRACTION):
    """Redimensionne `image` (RGBA) pour REMPLIR box_w x box_h (« cover » —
    l'excédent dépasse le cadre plutôt que de laisser une bande
    transparente), SANS recadrer — factorisé hors de fit_and_rotate pour
    être réutilisé tel quel par render_montage, qui a besoin à la fois de
    la version recadrée (aperçu/canevas) et de la version complète, non
    recadrée (calque PSD sous masque, cf. write_psd_file — retour user :
    "les images sont recadrées, je ne sais pas les déplacer pour refaire
    apparaitre les personnes au bord").

    Cover plutôt que contain (retour user) : même une mosaïque sans le
    moindre trou (cf. compute_layout) laissait de grandes bandes
    transparentes DANS chaque tuile dès que l'aspect ratio de la photo ne
    collait pas à celui de sa case — "les gens paient pour voir leurs
    photos, pas du vide". Plafonné à MAX_CROP_FRACTION du côté le plus
    recadré (retour user : une case d'aspect trop différent de la photo
    tronquait l'essentiel de son contenu) — au-delà du plafond, léger
    espace transparent sur le côté opposé plutôt qu'une photo
    méconnaissable."""
    box_w, box_h = max(1, round(box_w)), max(1, round(box_h))
    cover_ratio = max(box_w / image.width, box_h / image.height)
    contain_ratio = min(box_w / image.width, box_h / image.height)
    # max_crop=None : remplissage pur, sans plafond (mode grille Fill-in).
    ratio = (cover_ratio if max_crop is None
             else min(cover_ratio, contain_ratio / (1 - max_crop)))
    new_size = (max(1, round(image.width * ratio)),
                max(1, round(image.height * ratio)))
    return image.resize(new_size, Image.Resampling.LANCZOS)


def fit_and_rotate(image, box_w, box_h, angle_deg,
                   max_crop=MAX_CROP_FRACTION):
    """Redimensionne `image` pour REMPLIR box_w x box_h (cf. _cover_resize),
    recadre au centre puis pivote — expand=True agrandit le cadre pour ne
    rien couper aux coins. rotate() n'accepte pas LANCZOS (transform
    affine, cf. image_ops.py:488-492) : BICUBIC pour la rotation, LANCZOS
    pour le resize ; `crop()` remplit tout seul l'espace hors image
    source en transparent (cf. Pillow, testé)."""
    box_w, box_h = max(1, round(box_w)), max(1, round(box_h))
    resized = _cover_resize(image, box_w, box_h, max_crop)
    left = (resized.width - box_w) // 2
    top = (resized.height - box_h) // 2
    cropped = resized.crop((left, top, left + box_w, top + box_h))
    if abs(angle_deg) < 0.05:
        return cropped
    return cropped.rotate(angle_deg, expand=True,
                          resample=Image.Resampling.BICUBIC)


def render_montage(photo_keys, canvas_w, canvas_h, size_variation,
                   rotation_variation, margin_px, seed, load_source, *,
                   center_key=None, featured_keys=frozenset(),
                   log=lambda msg: print(msg, flush=True)):
    """Calcule le placement (compute_layout) puis compose tout sur un
    canevas RGBA. `load_source(key)` doit renvoyer une image PIL RGBA (ou
    None pour l'ignorer) — c'est ce qui change entre le rendu final (pleine
    résolution, image_ops.open_srgb) et un aperçu rapide (miniatures
    thumb_cache côté Hub), le placement et le rendu restant identiques.

    Renvoie (canvas, layers) où layers est une liste de (nom, tuile RGBA
    COMPLÈTE (non recadrée), full_left, full_top, mask_left, mask_top,
    mask_right, mask_bottom) — pour l'écriture PSD (cf. write_psd_file :
    la portion (mask_*) est posée comme masque rectangulaire, le reste de
    la tuile déborde sous ce masque, déplaçable dans Affinity), ou pour
    rien si non utilisée. La photo centrale (s'il y en a une) est
    dessinée en dernier, donc toujours au-dessus du reste."""
    order = photo_keys
    if center_key is not None and center_key in photo_keys:
        order = [k for k in photo_keys if k != center_key] + [center_key]
    layout = dict(zip(photo_keys, compute_layout(
        photo_keys, canvas_w, canvas_h, size_variation, rotation_variation,
        seed, margin_px, center_key, featured_keys)))

    canvas = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    layers = []
    total = len(order)
    for index, key in enumerate(order, start=1):
        cx, cy, box_w, box_h, angle = layout[key]
        log(f"{index} / {total} — {key}")
        try:
            source = load_source(key)
        except Exception as exc:
            log(f"[WARN] {key} ignorée : {exc}")
            continue
        if source is None:
            continue
        # Version complète (non recadrée) gardée à part de la version
        # visible : même resize, donc même centre — un crop centré puis
        # une rotation expand=True partagent toujours ce centre, cf.
        # _cover_resize/write_psd_file — le calque PSD peut donc se
        # positionner par rapport au même point que la tuile visible.
        box_w_r, box_h_r = max(1, round(box_w)), max(1, round(box_h))
        resized = _cover_resize(source, box_w_r, box_h_r)
        crop_left = (resized.width - box_w_r) // 2
        crop_top = (resized.height - box_h_r) // 2
        cropped = resized.crop((crop_left, crop_top,
                                crop_left + box_w_r, crop_top + box_h_r))
        # `resized` peut être plus PETIT que la case sur un axe (recadrage
        # plafonné par MAX_CROP_FRACTION, cf. _cover_resize) — `crop()`
        # comble alors l'écart en transparent tout seul pour `cropped`,
        # mais le calque complet doit lui aussi couvrir au moins la case
        # (retour user : le calque doit pouvoir se déplacer SOUS toute la
        # fenêtre du masque) : on pose `resized` sur un canevas transparent
        # au moins aussi grand, centré pareil que le crop ci-dessus.
        full_w = max(resized.width, box_w_r)
        full_h = max(resized.height, box_h_r)
        if (full_w, full_h) != resized.size:
            padded = Image.new("RGBA", (full_w, full_h), (0, 0, 0, 0))
            padded.paste(resized, ((full_w - resized.width) // 2,
                                   (full_h - resized.height) // 2))
            resized = padded
        if abs(angle) < 0.05:
            tile, full_tile = cropped, resized
        else:
            tile = cropped.rotate(angle, expand=True,
                                  resample=Image.Resampling.BICUBIC)
            full_tile = resized.rotate(angle, expand=True,
                                       resample=Image.Resampling.BICUBIC)
        tw, th = tile.size
        left, top = round(cx - tw / 2), round(cy - th / 2)
        if key != center_key:
            # Recale (ne recadre pas) — filet de sécurité pour que la
            # marge tienne même si un futur réglage produisait une tuile
            # plus grande que sa case ; les tuiles de la mosaïque
            # (compute_layout) ne la dépassent normalement jamais.
            left = max(margin_px, min(left, canvas_w - margin_px - tw))
            top = max(margin_px, min(top, canvas_h - margin_px - th))
        clip_left, clip_top = max(left, 0), max(top, 0)
        clip_right = min(left + tw, canvas_w)
        clip_bottom = min(top + th, canvas_h)
        if clip_right <= clip_left or clip_bottom <= clip_top:
            log(f"[WARN] {key} entièrement hors cadre, ignorée.")
            continue
        visible = tile.crop((clip_left - left, clip_top - top,
                             clip_right - left, clip_bottom - top))
        canvas.alpha_composite(visible, (clip_left, clip_top))
        # Calque PSD : la photo COMPLÈTE (full_tile), positionnée pour que
        # sa portion actuellement visible tombe pile sur (left, top,
        # left+tw, top+th) — c'est cette portion que write_psd_file pose
        # comme masque rectangulaire, donc l'aperçu Affinity par défaut
        # est identique à l'aperçu PNG, mais l'utilisateur peut déplacer
        # le calque SOUS le masque pour révéler ce qui était coupé.
        eff_cx, eff_cy = left + tw / 2, top + th / 2
        fw, fh = full_tile.size
        full_left = round(eff_cx - fw / 2)
        full_top = round(eff_cy - fh / 2)
        layers.append((Path(str(key)).stem, full_tile, full_left, full_top,
                      left, top, left + tw, top + th))
    return canvas, layers

#############################################################
#                           MAIN                            #
#############################################################

def pack_stickers(sizes, roll_w, gap_px, margin_px=0):
    """Range des autocollants (w, h) en rangées sur un rouleau de largeur
    roll_w, hauteur libre : gap_px entre images, margin_px (bord perdu)
    seulement autour du rouleau. Renvoie ([(index, x, y, rotated)],
    hauteur). Pivote de 90° ce qui ne passe qu'en travers ; ignore (index
    absent) ce qui ne passe d'aucune façon. Bloc centré horizontalement
    (retour user : mieux trop de bord que trop peu)."""
    # ponytail: rangées simples (shelf), skyline/maxrects si trop de perte
    inner = roll_w - 2 * margin_px
    order = sorted(range(len(sizes)),
                   key=lambda i: -(sizes[i][1] if sizes[i][0] <= inner
                                   else sizes[i][0]))
    placed, x, y, row_h = [], 0, 0, 0
    for i in order:
        w, h = sizes[i]
        rotated = w > inner and h <= inner
        if rotated:
            w, h = h, w
        if w > inner:
            continue
        if x and x + w > inner:
            x, y, row_h = 0, y + row_h + gap_px, 0
        placed.append((i, x, y, rotated))
        x += w + gap_px
        row_h = max(row_h, h)
    used = max((x + (sizes[i][1] if r else sizes[i][0])
                for i, x, _, r in placed), default=0)
    dx = margin_px + max(0, (inner - used) // 2)
    placed = [(i, x + dx, y_ + margin_px, r) for i, x, y_, r in placed]
    return placed, y + row_h + 2 * margin_px


def sticker_count(name):
    """Préfixe NX_ (ex. 12X_logo.png) = nombre d'exemplaires, 1 sinon."""
    head, sep, _ = name.partition("X_")
    return int(head) if sep and head.isdigit() and int(head) > 0 else 1


def render_stickers(paths, roll_w, dpi, gap_px, bleed_px, load_image,
                    scale=1.0):
    """Planche autocollants : taille réelle (pixels + ppp du fichier) *
    scale, NX_ exemplaires, rangés par pack_stickers. load_image(path,
    size) renvoie une image RGBA à cette taille. Renvoie (canvas, calques
    PSD, noms ignorés)."""
    items = []
    for path in paths:
        with Image.open(path) as im:
            w, h = im.size
            src_dpi = float(im.info.get("dpi", (dpi,))[0] or dpi)
        f = dpi / (src_dpi if src_dpi >= 10 else dpi) * scale
        size = (max(1, round(w * f)), max(1, round(h * f)))
        items += [(path, size)] * sticker_count(Path(path).name)
    placed, roll_h = pack_stickers(
        [size for _, size in items], roll_w, gap_px, bleed_px)
    skipped = sorted({Path(items[i][0]).name for i in
                      set(range(len(items))) - {p[0] for p in placed}})
    canvas = Image.new("RGBA", (roll_w, max(1, roll_h)))
    layers, cache = [], {}
    for n, (i, x, y, rotated) in enumerate(placed, start=1):
        path, size = items[i]
        if path not in cache:
            cache[path] = load_image(path, size)
        img = cache[path].rotate(90, expand=True) if rotated else cache[path]
        canvas.alpha_composite(img, (x, y))
        layers.append((f"{n} {Path(path).name}", img, x, y, x, y,
                       x + img.width, y + img.height))
    return canvas, layers, skipped


def main():
    extensions = (".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".tif", ".webp")
    selected_files_str = os.environ.get("SELECTED_FILES", "")
    selected_files_set = (set(selected_files_str.split("|"))
                          if selected_files_str else None)
    if selected_files_set:
        photo_names = sorted(f for f in selected_files_set
                             if (PATH / f).is_file()
                             and Path(f).suffix.lower() in extensions)
    else:
        photo_names = sorted(f.name for f in PATH.iterdir()
                             if f.is_file() and f.suffix.lower() in extensions)
    if not photo_names:
        print("[x] Aucune photo trouvée.", flush=True)
        return

    def env_float(key, default):
        try:
            return float(os.environ.get(key, str(default)))
        except ValueError:
            return default

    width_cm  = env_float("COLLAGE_WIDTH_CM", CONSTANTS.COLLAGE_WIDTH_CM_DEFAULT)
    height_cm = env_float("COLLAGE_HEIGHT_CM", CONSTANTS.COLLAGE_HEIGHT_CM_DEFAULT)
    dpi       = env_float("COLLAGE_DPI", CONSTANTS.DPI)
    size_variation = max(0.0, min(100.0, env_float(
        "COLLAGE_SIZE_VARIATION", CONSTANTS.COLLAGE_SIZE_VARIATION_DEFAULT)))
    rotation_variation = max(0.0, min(100.0, env_float(
        "COLLAGE_ROTATION_VARIATION", CONSTANTS.COLLAGE_ROTATION_VARIATION_DEFAULT)))
    safe_margin_cm = env_float(
        "COLLAGE_SAFE_MARGIN_CM", CONSTANTS.COLLAGE_SAFE_MARGIN_CM_DEFAULT)
    # int comme dans l'aperçu : Random("123") != Random(123) (retour user :
    # PSD final différent de l'aperçu en mosaïque).
    seed = os.environ.get("COLLAGE_SEED") or None
    seed = int(seed) if seed and seed.lstrip("-").isdigit() else seed

    center_file = os.environ.get("COLLAGE_CENTER_FILE", "").strip() or None
    if center_file and center_file not in photo_names:
        center_file = None
    featured_str = os.environ.get("COLLAGE_FEATURED_FILES", "")
    featured_files = frozenset(
        f for f in featured_str.split("|") if f) & frozenset(photo_names)

    canvas_w = round(width_cm / 2.54 * dpi)
    canvas_h = round(height_cm / 2.54 * dpi)
    margin_px = round(safe_margin_cm / 2.54 * dpi)
    out_dir = PATH / "Montage"
    out_dir.mkdir(exist_ok=True)

    def load_source(name):
        return image_ops.open_srgb(PATH / name).convert("RGBA")

    if os.environ.get("COLLAGE_MODE", "").strip().lower() == "stickers":
        # Autocollants (retour user) : chaque fichier à sa taille réelle
        # (pixels + ppp du fichier), NX_ exemplaires, collés sur un
        # rouleau de largeur fixe et hauteur variable, fond transparent.
        gap_px = round(env_float("COLLAGE_GRID_GAP_CM", 0) / 2.54 * dpi)
        bleed_px = round(env_float("COLLAGE_BLEED_CM", 0) / 2.54 * dpi)

        def load_sized(path, size):
            # open_srgb renvoie du RGB : on remet l'alpha d'origine.
            img = image_ops.open_srgb(path).convert("RGBA")
            with Image.open(path) as raw:
                raw = ImageOps.exif_transpose(raw)
                if "A" in raw.getbands() or "transparency" in raw.info:
                    img.putalpha(raw.convert("RGBA").getchannel("A"))
            return (img if img.size == size
                    else img.resize(size, Image.LANCZOS))

        canvas, layers, skipped = render_stickers(
            [PATH / n for n in photo_names], canvas_w, dpi, gap_px,
            bleed_px, load_sized)
        for name in skipped:
            print(f"[WARN] {name} plus large que le rouleau, ignoré.",
                  flush=True)
        print(f"[INFO] Rouleau {canvas_w}x{canvas.height}px "
              f"({width_cm:g}x{canvas.height / dpi * 2.54:.1f}cm), "
              f"{len(layers)} autocollant(s)", flush=True)
        if not write_psd_file(out_dir / "Autocollants.psd", canvas, layers,
                              canvas_w, canvas.height, dpi):
            canvas.save(out_dir / "Autocollants.png", dpi=(dpi, dpi))
        print("[ok] Terminé.", flush=True)
        return

    grid_mode = os.environ.get(
        "COLLAGE_MODE", "").strip().lower() == "grid"
    if grid_mode:
        # Planche N photos égales (retour user : besoin ponctuel d'un
        # tirage multi-photos simple sur une feuille, ex. 3 ou 9 photos
        # sur A4) — grille auto, prête à imprimer directement (JPG),
        # pas de PSD à retoucher.
        grid_fit = os.environ.get(
            "COLLAGE_GRID_FIT", CONSTANTS.COLLAGE_GRID_FIT_DEFAULT).strip().lower()
        gap_cm = env_float(
            "COLLAGE_GRID_GAP_CM", CONSTANTS.COLLAGE_GRID_GAP_CM_DEFAULT)
        gap_px = round(gap_cm / 2.54 * dpi)
        auto_rotate = os.environ.get(
            "COLLAGE_GRID_AUTOROTATE", "1").strip() != "0"
        # Limite un nombre max de photos par feuille (retour user : ex. 4
        # ou 9 par planche plutôt que toutes sur une seule) — 0/absent =
        # toutes sur une seule feuille (comportement historique).
        max_per_sheet = int(env_float("COLLAGE_GRID_MAX_PER_SHEET", 0)) or None
        want_psd = os.environ.get("COLLAGE_GRID_PSD", "0").strip() == "1"
        # Même tirage que l'aperçu (retour user : le dé ne faisait rien en
        # mode grille, qui plaçait toujours les photos dans l'ordre des
        # fichiers) — répartition aléatoire des photos entre les cases/
        # feuilles, reproductible via COLLAGE_SEED comme en mode mosaïque.
        ordered_names = sorted(photo_names, key=lambda n: [
            int(t) if t.isdigit() else t.lower()
            for t in re.split(r"(\d+)", n)])
        if os.environ.get("COLLAGE_GRID_ORDER", "0").strip() != "1":
            random.Random(seed).shuffle(ordered_names)
        # Répéter (retour user : flyer recto/verso, 2× le recto sur une A4
        # puis 2× le verso) : une feuille par image, remplie de copies.
        repeat = os.environ.get("COLLAGE_GRID_REPEAT", "0").strip() == "1"
        if repeat and max_per_sheet:
            sheets = [[n] * max_per_sheet for n in photo_names]
        elif max_per_sheet:
            sheets = [ordered_names[i:i + max_per_sheet]
                      for i in range(0, len(ordered_names), max_per_sheet)]
        else:
            sheets = [ordered_names]
        print(f"[INFO] Grille {canvas_w}x{canvas_h}px "
              f"({width_cm:g}x{height_cm:g}cm @ {dpi:g}ppp), "
              f"{len(photo_names)} photo(s) sur {len(sheets)} feuille(s), "
              f"mode={grid_fit}, rotation_auto={auto_rotate}", flush=True)
        for i, sheet_photos in enumerate(sheets, start=1):
            # Fond blanc en calque du bas : les cases vides et marges
            # restent blanches dans le PSD (sinon transparentes).
            layers = ([("Fond", Image.new("RGBA", (canvas_w, canvas_h),
                                          (255, 255, 255, 255)),
                        0, 0, 0, 0, canvas_w, canvas_h)]
                      if want_psd else None)
            canvas = render_grid_montage(
                sheet_photos, canvas_w, canvas_h, margin_px, gap_px,
                grid_fit, load_source, auto_rotate=auto_rotate,
                slots=max_per_sheet, psd_layers=layers, dpi=dpi,
                labels=os.environ.get("COLLAGE_GRID_LABELS") == "1")
            suffix = "" if len(sheets) == 1 else f" {i}"
            # PSD à la place du JPG ; JPG en secours si pytoshop absent.
            if want_psd and write_psd_file(
                    out_dir / f"Planche{suffix}.psd",
                    canvas.convert("RGBA"), layers, canvas_w, canvas_h,
                    dpi):
                continue
            out_path = out_dir / f"Planche{suffix}.jpg"
            canvas.save(out_path, quality=92)
            print(f"[ok] Planche{suffix} → {out_path.name} "
                  f"({canvas_w}x{canvas_h}px)", flush=True)
        print("[ok] Terminé.", flush=True)
        return

    print(f"[INFO] Canevas {canvas_w}x{canvas_h}px "
          f"({width_cm:g}x{height_cm:g}cm @ {dpi:g}ppp), "
          f"{len(photo_names)} photo(s), taille={size_variation:g} "
          f"rotation={rotation_variation:g} marge={safe_margin_cm:g}cm",
          flush=True)

    canvas, psd_layers = render_montage(
        photo_names, canvas_w, canvas_h, size_variation, rotation_variation,
        margin_px, seed, load_source,
        center_key=center_file, featured_keys=featured_files)

    # Plus de case à cocher (retour user : "supprime le checkbox .psd vu
    # que c'est l'unique option") — le .psd (calque complet + masque
    # déplaçable) est désormais le seul format produit. Pas d'apercu.png
    # à côté : les photos se revérifient de toute façon à la main dans
    # Affinity ensuite, et encoder ce PNG plein format à la résolution
    # d'impression coûte plusieurs secondes pour rien quand le .psd,
    # lui, s'ouvre déjà avec le même rendu par défaut. L'aperçu live du
    # dialogue de création reste (rendu côté Hub, pas ce script). Filet
    # de sécurité : sans pytoshop, write_psd_file ne produit rien —
    # apercu.png prend alors le relais pour que l'outil ne reste jamais
    # sans rien produire.
    if not write_psd_file(out_dir / "Montage.psd", canvas, psd_layers,
                          canvas_w, canvas_h, dpi):
        preview_path = out_dir / "apercu.png"
        canvas.save(preview_path)
        print(f"[ok] Aperçu → {preview_path.name} ({canvas_w}x{canvas_h}px)",
              flush=True)

    print("[ok] Terminé.", flush=True)


def write_psd_file(psd_path, canvas, psd_layers, canvas_w, canvas_h, dpi=300):
    """Écrit un .psd avec un calque par photo — chaque calque contient la
    photo COMPLÈTE (non recadrée, cf. render_montage), sous un masque
    rectangulaire qui ne montre que sa portion actuellement visible :
    l'aperçu par défaut dans Affinity est identique à apercu.png, mais on
    peut déplacer le calque (indépendamment du masque) pour révéler ce
    que le cadrage automatique avait coupé (retour user). Ajoute aussi
    l'image composite requise par le format PSD (sans elle, Pillow/
    certains lecteurs affichent une page blanche — cf. test manuel avant
    intégration).

    Renvoie True si le .psd a été écrit, False si pytoshop est absent
    (main() écrit alors un apercu.png à la place, cf. plus haut)."""
    try:
        import numpy as np
        import pytoshop
        import pytoshop.image_resources
        import struct
        from pytoshop import layers as psd_layer_mod
        from pytoshop.enums import ChannelId, ColorMode, Compression
        from pytoshop.image_data import ImageData
    except ImportError:
        print("[WARN] pytoshop introuvable (pip install pytoshop six) — "
              ".psd non généré, aperçu PNG généré à la place.", flush=True)
        return False

    class _SimpleMask(psd_layer_mod.LayerMask):
        """pytoshop écrit TOUJOURS le bloc long (36 octets) qui annonce un
        2e masque "real user mask", absent ici : Affinity affiche alors
        "Missing mask data" (retour user). Bloc court standard (20
        octets) : rectangle + couleur par défaut + flags + 2 de padding."""

        def length(self, header):
            return 20

        def write(self, fd, header):
            import struct
            fd.write(struct.pack(">IiiiiBBxx", 20, self.top, self.left,
                                 self.bottom, self.right,
                                 255 if self.default_color else 0, 0))

    class _NoMask(psd_layer_mod.LayerMask):
        """Aucun masque : pytoshop écrirait sinon un bloc masque vide,
        qu'Affinity/psd-tools affichent quand même comme masque."""

        def length(self, header):
            return 0

        def write(self, fd, header):
            fd.write(b"\0\0\0\0")

    records = []
    for layer_name, full_img, full_left, full_top, mask_left, mask_top, \
            mask_right, mask_bottom in psd_layers:
        arr = np.array(full_img)
        channels = {
            0: psd_layer_mod.ChannelImageData(image=arr[..., 0], compression=Compression.raw),
            1: psd_layer_mod.ChannelImageData(image=arr[..., 1], compression=Compression.raw),
            2: psd_layer_mod.ChannelImageData(image=arr[..., 2], compression=Compression.raw),
            -1: psd_layer_mod.ChannelImageData(image=arr[..., 3], compression=Compression.raw),
        }
        # Masque rectangulaire plein (255 partout) délimitant la portion
        # actuellement visible — le calque lui-même (full_img) contient
        # TOUTE la photo, qui déborde du masque ; `default_color=False`
        # cache tout ce qui est hors du rectangle du masque, donc
        # l'aperçu Affinity par défaut est identique à apercu.png, mais
        # déplacer le calque (pas le masque) sous ce cadre révèle ce que
        # le cadrage automatique masquait (retour user : "les images sont
        # recadrées, je ne sais pas les déplacer pour refaire apparaitre
        # les personnes au bord"). Coordonnées du masque dans le même
        # repère absolu (canevas) que top/left/bottom/right du calque —
        # vérifié avec psd-tools avant intégration (pytoshop ne documente
        # pas ce point).
        record = psd_layer_mod.LayerRecord(
            channels=channels, top=full_top, left=full_left,
            bottom=full_top + arr.shape[0], right=full_left + arr.shape[1],
            name=layer_name, opacity=255)
        # Masque seulement si la photo déborde du cadre visible (mosaïque,
        # grille Fill-in) — sinon inutile (retour user).
        if (mask_left <= full_left and mask_top <= full_top
                and full_left + arr.shape[1] <= mask_right
                and full_top + arr.shape[0] <= mask_bottom):
            record.mask = _NoMask()
            records.append(record)
            continue
        mask_h = max(1, mask_bottom - mask_top)
        mask_w = max(1, mask_right - mask_left)
        channels[int(ChannelId.user_layer_mask)] = psd_layer_mod.ChannelImageData(
            image=np.full((mask_h, mask_w), 255, dtype=np.uint8),
            compression=Compression.raw)
        record.mask = _SimpleMask(
            top=mask_top, left=mask_left, bottom=mask_bottom,
            right=mask_right, default_color=False)
        records.append(record)

    psd = pytoshop.core.PsdFile(num_channels=4, height=canvas_h,
                                width=canvas_w, color_mode=ColorMode.rgb)
    psd.layer_and_mask_info.layer_info = psd_layer_mod.LayerInfo(
        layer_records=records)
    # ResolutionInfo (0x03ED) : sans lui Affinity ouvre en 72 ppp.
    fixed = round(dpi * 65536)
    psd.image_resources = pytoshop.image_resources.ImageResources(blocks=[
        pytoshop.image_resources.GenericImageResourceBlock(
            resource_id=0x03ED,
            data=struct.pack(">IHHIHH", fixed, 1, 1, fixed, 1, 1))])
    comp = np.array(canvas)
    psd.image_data = ImageData(
        channels=np.stack([comp[..., i] for i in range(4)], axis=0),
        compression=Compression.raw)
    with open(psd_path, "wb") as f:
        psd.write(f)
    print(f"[ok] PSD → {psd_path.name} ({len(records)} calque(s))", flush=True)
    return True


if __name__ == "__main__":
    main()
