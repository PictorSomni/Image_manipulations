"""
Widgets d'interface partagés entre les apps Flet du dossier Data/ (Hub,
Recadrage manuel, etc.), extraits de Hub.pyw où ces motifs étaient
répétés dans plusieurs dialogues quasi identiques, pour que les autres
outils puissent les réutiliser sans dupliquer le code : pavé numérique
tactile, dialogue "un champ texte", dialogue de confirmation à deux
boutons.

Convention commune à toutes les fonctions de ce module : `colors` est
un dict {"dark", "red", "grey", "green", "white"} — chaque app définit
ses propres couleurs depuis CONSTANTS et les passe ici plutôt que ce
module les importe en dur (les valeurs diffèrent d'un thème d'app à
l'autre).
"""


import asyncio
import json
import os
import random
import threading
import time

import flet as ft

TEXT_SIZE_DEFAULT = 13  # = CONSTANTS.TEXT_SM au moment de l'écriture


def numeric_keypad(page, fields, colors, on_confirm=None,
                    allow_decimal=False):
    """Pavé numérique tactile réutilisable, attaché à un ou plusieurs
    champs texte (retour user : le clavier virtuel de l'OS n'apparaît
    pas toujours de façon fiable sur un poste tactile). Écrit
    directement dans le champ actif (celui qui a le focus) — pas de
    champ d'affichage intermédiaire (retour user : contre-intuitif,
    "je pensais que ce serait un overlay par-dessus l'interface").

    - page : l'objet ft.Page de l'app appelante (pour .update()).
    - fields : un ft.TextField, ou une liste de plusieurs — avec
      plusieurs champs, le pavé agit sur celui qui a le focus (premier
      champ par défaut).
    - colors : dict avec les clés "dark", "red", "grey", "green",
      "white" — chaque app définit ses propres couleurs depuis
      CONSTANTS, on les reçoit ici plutôt que ce module les importe en
      dur (les valeurs diffèrent d'un thème d'app à l'autre).
    - on_confirm : callback optionnel, appelé en plus de la validation
      elle-même (ex. fermer un dialogue). Le bouton ✓ (Valider) est
      toujours affiché — utile pour déclencher on_blur (ex. Recadrage
      manuel.pyw redessine le canevas) même sans on_confirm.
    - allow_decimal : ajoute une touche "." — utile pour des
      dimensions en mm/px qui acceptent les décimales, pas pour un
      compteur entier (ex. nombre d'impressions).
    """
    field_list = ([fields] if isinstance(fields, ft.TextField)
                  else list(fields))
    active = {"field": field_list[0]}
    # Un champ pré-rempli (valeur par défaut, ex. "100") doit s'effacer
    # au premier chiffre tapé plutôt que de s'y voir accolé ("1001") —
    # retour user. On ne vide pas .value dès le départ pour autant : du
    # code ailleurs (ex. Recadrage manuel.pyw) lit cette valeur par
    # défaut avant que l'utilisateur n'ait rien tapé. "fresh" ne marque
    # donc que l'INTENTION de tout effacer au prochain chiffre — remis à
    # True à chaque focus.
    fresh = {id(f): True for f in field_list}

    def _track_focus(target_field):
        previous = target_field.on_focus

        def _on_focus(event, _prev=previous, _f=target_field):
            active["field"] = _f
            fresh[id(_f)] = True
            if _prev:
                _prev(event)
        target_field.on_focus = _on_focus

    for f in field_list:
        _track_focus(f)

    def _append(text):
        def _on_click(event):
            fld = active["field"]
            if fresh[id(active["field"])]:
                current = ""
                fresh[id(active["field"])] = False
            else:
                current = "" if fld.value in (None, "0") else fld.value
            if text == "." and "." in (current or ""):
                return  # un seul point décimal par nombre
            fld.value = (current or "") + text
            page.update()
        return _on_click

    def _backspace_for(fld):
        def _on_click(event):
            active["field"] = fld
            fresh[id(fld)] = False
            fld.value = (fld.value or "")[:-1]
            page.update()
        return _on_click

    # Retour user : backspace collé à droite du champ, pas dans le pavé.
    for f in field_list:
        f.suffix = ft.IconButton(
            ft.Icons.BACKSPACE_OUTLINED, icon_color=colors["red"],
            icon_size=20, on_click=_backspace_for(f))

    def _validate(event):
        fld = active["field"]
        # Le focus reste sur `fld` tant qu'on tape dans le pavé — un
        # on_blur posé par l'appelant pour réagir au changement (ex.
        # Recadrage manuel.pyw, redessine le canevas) ne se
        # déclencherait donc jamais tout seul : on l'appelle
        # explicitement ici, la validation étant le même événement
        # métier ("valeur changée, terminé").
        if fld.on_blur:
            fld.on_blur(event)
        if on_confirm is not None:
            on_confirm(event)

    def _key_btn(label):
        return ft.Button(
            label, width=56, height=56, on_click=_append(label),
            style=ft.ButtonStyle(bgcolor=colors["dark"],
                                 color=colors["white"]))

    last_row = [_key_btn(".") if allow_decimal
                else ft.Container(width=56, height=56),
                _key_btn("0")]
    last_row.append(ft.IconButton(
        ft.Icons.CHECK_CIRCLE_OUTLINE, icon_color=colors["green"],
        icon_size=24,
        style=ft.ButtonStyle(bgcolor=colors["grey"],
                             padding=ft.Padding.all(16)),
        on_click=_validate))

    rows = [
        ft.Row([_key_btn("7"), _key_btn("8"), _key_btn("9")], spacing=8, tight=True),
        ft.Row([_key_btn("4"), _key_btn("5"), _key_btn("6")], spacing=8, tight=True),
        ft.Row([_key_btn("1"), _key_btn("2"), _key_btn("3")], spacing=8, tight=True),
        ft.Row(last_row, spacing=8, tight=True),
    ]
    return ft.Column(rows, spacing=8, tight=True,
                     horizontal_alignment=ft.CrossAxisAlignment.CENTER)


async def _focus_soon(field):
    # autofocus=True sur un TextField de dialogue ne marche pas de façon
    # fiable (le contrôle n'est pas encore monté côté client quand
    # page.update() rend la main) — délai court avant .focus() en
    # remède, comme Hub.pyw:_focus_dialog_field.
    try:
        await asyncio.sleep(0.15)
        await field.focus()
    except Exception:
        pass


def text_prompt_dialog(page, title, on_confirm, colors, label=None,
                       hint_text=None, value="", confirm_label="Confirmer",
                       cancel_label="Annuler", text_size=TEXT_SIZE_DEFAULT,
                       width=280):
    """Dialogue générique "un champ texte + Annuler/Confirmer" — ex.
    demander un nom de dossier/fichier, ou une valeur à passer à un
    outil externe.

    - on_confirm(value) : appelé avec le texte saisi (déjà .strip()) à
      la confirmation — que la chaîne soit vide ou non, c'est à
      l'appelant de décider quoi en faire (valeur par défaut, refus...).
    - label / hint_text : label flottant et texte d'exemple grisé,
      indépendants (les deux peuvent être fournis, ou aucun des deux).
    - value : texte pré-rempli (vide par défaut).

    Retourne le ft.AlertDialog (rarement utile à l'appelant, mais
    cohérent avec confirm_dialog).
    """
    field = ft.TextField(
        label=label, hint_text=hint_text, value=value, autofocus=True,
        width=width, bgcolor=colors["dark"],
        border=ft.OutlineInputBorder(
            side=ft.BorderSide(1, colors["grey"])),
        color=colors["white"])

    fired = {"done": False}

    def _cancel(event):
        dlg.open = False
        page.update()

    def _confirm(event):
        if fired["done"]:
            return
        fired["done"] = True
        value_out = (field.value or "").strip()
        dlg.open = False
        page.update()
        on_confirm(value_out)

    field.on_submit = _confirm
    dlg = ft.AlertDialog(
        title=ft.Text(title, size=text_size, color=colors["white"]),
        content=field,
        actions=[ft.TextButton(cancel_label, on_click=_cancel),
                 ft.TextButton(confirm_label, on_click=_confirm)],
    )
    show_dialog(page, dlg)
    page.run_task(_focus_soon, field)
    return dlg


def confirm_dialog(page, title, on_confirm, colors, message=None,
                   confirm_label="Confirmer", cancel_label="Annuler",
                   confirm_color=None, on_cancel=None,
                   text_size=TEXT_SIZE_DEFAULT):
    """Dialogue générique de confirmation à deux boutons — pas de champ
    de saisie. Couvre aussi bien "Annuler/Supprimer" (on_cancel omis,
    ne fait que fermer) que "Conserver/Supprimer" où les deux boutons
    déclenchent une vraie action (on_cancel fourni).

    - on_confirm() : appelé sans argument au clic sur confirm_label.
    - on_cancel() : optionnel, appelé sans argument au clic sur
      cancel_label (sinon ce bouton ne fait que fermer le dialogue).
    - message : texte optionnel sous le titre (ex. liste de fichiers
      concernés) ; omis, le dialogue n'a qu'un titre.
    - confirm_color : couleur du bouton de confirmation (ex. RED pour
      une suppression) — None garde la couleur par défaut du thème.
    """
    fired = {"done": False}

    def _make_handler(callback):
        def _handler(event):
            if fired["done"]:
                return
            fired["done"] = True
            dlg.open = False
            page.update()
            if callback:
                callback()
        return _handler

    dlg = ft.AlertDialog(
        title=ft.Text(title, size=text_size, color=colors["white"]),
        content=(ft.Text(message, size=text_size, color=colors["white"])
                 if message else None),
        actions=[
            ft.TextButton(cancel_label, on_click=_make_handler(on_cancel)),
            ft.TextButton(
                confirm_label, on_click=_make_handler(on_confirm),
                style=(ft.ButtonStyle(color=confirm_color)
                      if confirm_color else None)),
        ],
    )
    show_dialog(page, dlg)
    return dlg


def _load_phrases():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "phrases_attente.json")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f) or ["Chargement…"]
    except (OSError, ValueError):
        return ["Que la Force soit avec ce chargement…"]


# Phrases culture pop partagées avec Claude Pi et Hub mobile.
PHRASES = _load_phrases()
FUN_PERIOD = 9  # s entre deux phrases


def busy_veil(message, accent, *, spinner=None, blur=14, opacity=0.7):
    """Voile bloquant à poser en dernier dans un ft.Stack, par-dessus la
    zone à geler pendant une opération (synchro, chargement…) : fond
    flouté + assombri, animation, texte blanc et barre de progression
    infinie. Absorbe clics et glisser-déposer tant qu'il est visible.

    `spinner` : n'importe quel contrôle d'animation (ft.Image d'un GIF,
    icône…) à la place de la roue par défaut. Afficher/masquer avec
    `set_busy_veil(veil, True/False)` puis `update()` : fondu entrée/sortie."""
    anim = None if spinner else _dots_ripple(accent)
    veil = ft.Container(
        content=ft.Column([
            spinner or anim[0],
            ft.Text(message, size=18, color=ft.Colors.WHITE,
                    weight=ft.FontWeight.W_600),
            ft.ProgressBar(width=260, color=accent,
                           bgcolor=ft.Colors.with_opacity(0.2, accent)),
            # Phrase fun sous le vrai message, tourne tant que visible
            ft.Text(random.choice(PHRASES), size=14, italic=True,
                    color=ft.Colors.with_opacity(0.85, ft.Colors.WHITE),
                    text_align=ft.TextAlign.CENTER),
        ], tight=True, spacing=18,
            horizontal_alignment=ft.CrossAxisAlignment.CENTER),
        alignment=ft.Alignment(0, 0), opacity=0, ignore_interactions=True,
        animate_opacity=ft.Animation(350, ft.AnimationCurve.EASE_IN_OUT),
        left=0, top=0, right=0, bottom=0, blur=blur,
        bgcolor=ft.Colors.with_opacity(opacity, ft.Colors.BLACK),
        on_click=lambda e: None)
    veil._anim = anim
    return veil


def _dots_ripple(accent):
    """Trois points qui pulsent tour à tour + ondes concentriques qui
    s'allument vers l'extérieur, comme l'encart de réflexion de Claude
    Pi. Animations implicites Flet (opacité/échelle seulement), pilotées
    par un fil tant que le voile est visible : coût négligeable."""
    fade = ft.Animation(700, ft.AnimationCurve.EASE_OUT)
    rings = [ft.Container(
        width=d, height=d, border_radius=d / 2, opacity=0,
        border=ft.Border.all(2 if d < 90 else 1.5, accent),
        animate_opacity=fade) for d in (54, 88, 124)]
    dots = [ft.Container(
        width=13, height=13, border_radius=7, bgcolor=accent, opacity=0.45,
        shadow=ft.BoxShadow(blur_radius=10,
                            color=ft.Colors.with_opacity(0.8, accent)),
        animate_scale=ft.Animation(380, ft.AnimationCurve.EASE_OUT),
        animate_opacity=ft.Animation(380, ft.AnimationCurve.EASE_OUT))
        for _ in range(3)]
    box = ft.Stack([
        ft.Container(c, alignment=ft.Alignment(0, 0), left=0, top=0,
                     right=0, bottom=0)
        for c in (*rings, ft.Row(dots, spacing=10, tight=True))
    ], width=150, height=130)
    return box, rings, dots


def _run_anim(veil):
    """Boucle des points et des ondes ; s'arrête dès que le voile est
    masqué ou démonté. Un seul fil par voile."""
    anim = getattr(veil, "_anim", None)
    if not anim or getattr(veil, "_anim_on", False):
        return
    veil._anim_on = True
    _box, rings, dots = anim
    # ponytail: onde = anneaux fixes allumés en cascade ; une échelle
    # remise à zéro depuis un fil ne s'affichait pas en Flet 1.1
    peak = (0.85, 0.55, 0.3)

    def loop():
        step = 0
        try:
            while veil.opacity:
                for i, d in enumerate(dots):  # point actif : gros et vif
                    on = i == step % 3
                    d.scale, d.opacity = (1.45, 1) if on else (1, 0.45)
                    d.update()
                k = step % 4  # 3 anneaux puis une pause
                for i, r in enumerate(rings):
                    r.opacity = peak[i] if i == k else 0
                    r.update()
                step += 1
                time.sleep(0.32)
        except Exception:
            pass  # voile démonté
        veil._anim_on = False
    threading.Thread(target=loop, daemon=True).start()


def set_busy_veil(veil, on):
    """Fondu du voile ; transparent, il laisse passer les clics."""
    veil.opacity = 1 if on else 0
    veil.ignore_interactions = not on
    if on:
        _rotate_phrase(veil)
        _run_anim(veil)


def _rotate_phrase(veil):
    """Nouvelle phrase à chaque ouverture, puis toutes les 9 s tant que
    le voile reste visible (un seul minuteur par voile)."""
    try:
        text = veil.content.controls[-1]
    except (AttributeError, IndexError):
        return
    if not isinstance(text, ft.Text) or not text.italic:
        return
    text.value = random.choice(PHRASES)
    if getattr(veil, "_fun_timer", None):
        return

    def tick():
        veil._fun_timer = None
        if not veil.opacity:
            return
        text.value = random.choice(PHRASES)
        try:
            text.update()
        except Exception:
            return  # voile démonté
        _arm()

    def _arm():
        veil._fun_timer = threading.Timer(FUN_PERIOD, tick)
        veil._fun_timer.daemon = True
        veil._fun_timer.start()
    _arm()


class slow_veil:
    """Voile affiché seulement si l'opération dure plus de `delay` s
    (chargement d'image…) — pas de clignotement sur les chargements
    rapides. `with` (code synchrone, thread) ou `async with`.

        with ui_helpers.slow_veil(page, veil):
            img = Image.open(path)
    """

    def __init__(self, page, veil, delay=0.5):
        self.page, self.veil, self.delay = page, veil, delay
        self.active = False

    async def _show_later(self):
        await asyncio.sleep(self.delay)
        if self.active:
            set_busy_veil(self.veil, True)
            self._safe_update()

    def _safe_update(self):
        try:
            self.veil.update()
        except Exception:
            pass  # voile pas (ou plus) monté : rien à afficher

    async def _hide(self):
        if self.veil.opacity:
            set_busy_veil(self.veil, False)
            self._safe_update()

    def _run(self, coro_fn):
        try:
            self.page.run_task(coro_fn)
        except RuntimeError:
            pass  # session fermée

    def __enter__(self):
        self.active = True
        self._run(self._show_later)
        return self

    def __exit__(self, *exc):
        self.active = False
        self._run(self._hide)
        return False

    async def __aenter__(self):
        return self.__enter__()

    async def __aexit__(self, *exc):
        return self.__exit__(*exc)


def centered_slider(slider, color, track=None, inset=8):
    """Habille un ft.Slider dont la plage encadre 0 (ex. -2..2) pour que
    son rail se remplisse depuis le milieu vers le curseur plutôt que
    depuis la borne gauche : bande peinte sous un curseur aux pistes
    transparentes. À appeler APRÈS avoir branché `on_change` (il est
    enveloppé pour suivre le glissé). Renvoie le ft.Stack à placer dans
    la mise en page ; `stack.data()` resynchronise la bande après une
    écriture de `slider.value` par le code."""
    track = track or ft.Colors.with_opacity(0.22, ft.Colors.WHITE)
    lo, hi = slider.min, slider.max
    span = (hi - lo) or 1
    n = int(slider.divisions or 100)
    centre = round((0 - lo) / span * n)
    parts = [ft.Container(height=4, bgcolor=c)
             for c in (track, color, track)]

    def _paint(value):
        k = round((min(hi, max(lo, value)) - lo) / span * n)
        weights = (min(k, centre), abs(k - centre), n - max(k, centre))
        for part, w in zip(parts, weights):
            part.expand = w
            part.visible = w > 0

    slider.active_color = ft.Colors.TRANSPARENT
    slider.inactive_color = ft.Colors.TRANSPARENT
    slider.thumb_color = color
    slider.padding = ft.Padding.symmetric(horizontal=inset)
    _paint(slider.value or 0)
    band = ft.Container(
        content=ft.Row(parts, spacing=0),
        height=4, border_radius=2, clip_behavior=ft.ClipBehavior.HARD_EDGE,
        margin=ft.Margin.symmetric(horizontal=inset))
    user_change = slider.on_change

    def _follow(e):
        _paint(e.control.value)
        band.update()

    if asyncio.iscoroutinefunction(user_change):
        async def _on_change(e):
            _follow(e)
            await user_change(e)
    else:
        def _on_change(e):
            _follow(e)
            if user_change:
                user_change(e)

    def _refresh():
        _paint(slider.value or 0)
        band.update()

    slider.on_change = _on_change
    return ft.Stack([band, slider], alignment=ft.Alignment.CENTER,
                    expand=slider.expand, width=slider.width,
                    data=_refresh)


def seg_grid(labels, index, colors, on_change, cols=2, dark="#1E1E1E",
             light="#FFFFFF", tooltip=None, order=None, border=None):
    """Choix exclusif en grille (cols par ligne) quand un segmenté
    serait trop large. on_change(i) ; état dans grid.data["index"]."""
    cells = []

    def _click(i):
        def handler(_e):
            seg_grid_set(grid, i)
            grid.update()
            on_change(i)
        return handler

    for i, label in enumerate(labels):
        cells.append(ft.Container(
            content=ft.Text(label, size=12, text_align=ft.TextAlign.CENTER),
            alignment=ft.Alignment.CENTER, expand=True, border_radius=7,
            padding=ft.Padding.symmetric(horizontal=2, vertical=5),
            on_click=_click(i)))
    # order : indices dans l'ordre d'affichage (lecture ligne par ligne).
    shown = [cells[i] for i in (order or range(len(cells)))]
    rows = [ft.Row(shown[k:k + cols], spacing=2)
            for k in range(0, len(shown), cols)]
    grid = ft.Container(
        content=ft.Column(rows, spacing=2), bgcolor=dark, border_radius=9,
        padding=4, tooltip=tooltip,
        border=ft.Border.all(1.5, border) if border else None,
        data={"index": index, "colors": colors, "cells": cells,
              "dark": dark, "light": light})
    seg_grid_set(grid, index)
    return grid


def seg_grid_set(grid, index):
    """Sélectionne la case index (sans update ni callback)."""
    d = grid.data
    d["index"] = index
    for i, c in enumerate(d["cells"]):
        on = i == index
        c.bgcolor = d["colors"][i] if on else None
        c.content.color = d["dark"] if on else d["light"]


_TEMP_DIALOGS = []


def show_dialog(page, dlg):
    """Ouvre un dialogue jetable et retire de l'overlay ceux déjà fermés.

    Avant, chaque dialogue restait dans page.overlay après fermeture : les
    page.update() s'alourdissaient au fil de la journée (audit, piste du
    gel après envoi de mail).
    """
    # Comparaisons par identité : == des contrôles Flet est profond.
    closed = {id(d) for d in _TEMP_DIALOGS if not d.open}
    _TEMP_DIALOGS[:] = [d for d in _TEMP_DIALOGS if id(d) not in closed]
    page.overlay[:] = [c for c in page.overlay if id(c) not in closed]
    _TEMP_DIALOGS.append(dlg)
    page.overlay.append(dlg)
    dlg.open = True
    page.update()


# ── Thème Cinéma (repris de Mobile/claude.html, html.cine) ───────────────
CINE_ACCENT = "#4DBBFF"   # bleu électrique (jamais #7FF3FF : vire au vert)
CINE_TEXT = "#F7F9FC"
CINE_TEXT_2 = "#C8D0DC"
CINE_RADIUS = 10
CINE_GLASS = "#8C121826"  # rgba(18, 24, 38, .55)
CINE_BTN_BG = "#D10E1626"  # rgba(14, 22, 38, .82)


def mix(c1, c2, t):
    """Mélange deux couleurs #RRGGBB : t = part de c1 (0..1)."""
    a = [int(c1.lstrip("#")[-6:][i:i + 2], 16) for i in (0, 2, 4)]
    b = [int(c2.lstrip("#")[-6:][i:i + 2], 16) for i in (0, 2, 4)]
    return "#" + "".join(f"{round(x * t + y * (1 - t)):02X}"
                         for x, y in zip(a, b))


def halo(color):
    """Bord fin + ombre teintée (fiches et dialogues) : kwargs de
    Container."""
    return {"border": ft.Border.all(1, ft.Colors.with_opacity(0.6, color)),
            "shadow": [ft.BoxShadow(
                blur_radius=28,
                color=ft.Colors.with_opacity(0.45, color))]}


def seg_cells(labels, width=None):
    """Libellés d'un segmenté, chacun dans une case stylable par
    seg_paint (width = largeur totale du segmenté)."""
    w = (width / len(labels) - 10) if width and labels else None
    return [ft.Container(ft.Text(lbl, size=11), width=w, border_radius=7,
                         alignment=ft.Alignment.CENTER,
                         padding=ft.Padding.symmetric(vertical=4))
            for lbl in labels]


def seg_paint(btn, cells, colors):
    """Case active : fond sombre teinté, liseré léger, petit halo, texte
    presque blanc teinté ; les autres transparentes, texte gris clair."""
    btn.thumb_color = "#00000000"
    for i, c in enumerate(cells):
        on = i == btn.selected_index
        k = colors[i]
        c.bgcolor = mix(k, "#1a1e26", 0.25) if on else None
        c.border = (ft.Border.all(1, ft.Colors.with_opacity(0.6, k))
                    if on else None)
        c.shadow = (ft.BoxShadow(blur_radius=10,
                                 color=ft.Colors.with_opacity(0.35, k))
                    if on else None)
        c.border_radius = 8
        c.content.color = mix(k, "#FFFFFF", 0.45) if on else "#C8CDD6"
        c.content.weight = ft.FontWeight.W_600 if on else None


# Volets type fiche : fonctions qui ferment le leur et renvoient True
# (touche Échap, cf. Hub.pyw).
ESC_CLOSERS = []


def escape_close(page):
    """Échap : ferme la fiche ouverte (comme sa croix)."""
    return any(fn() for fn in ESC_CLOSERS)


def cine_backdrop(content):
    """Fond dégradé vertical statique + 2 halos flous, sous `content`."""
    def blob(color, **pos):
        return ft.Container(width=520, height=520, border_radius=260,
                            gradient=ft.RadialGradient(
                                colors=[color, "#00000000"]), **pos)
    return ft.Stack([
        ft.Container(left=0, top=0, right=0, bottom=0,
                     gradient=ft.LinearGradient(
                         begin=ft.Alignment(0, -1), end=ft.Alignment(0, 1),
                         colors=["#3a4a61", "#2e3a4d", "#1c2130"])),
        blob("#2E7FF3FF", left=-160, top=-120),
        blob("#33A98BFF", right=-180, bottom=-160),
        ft.Container(content, left=0, top=0, right=0, bottom=0),
    ], expand=True)


def cine_glass(content=None, accent=None, blur=True, **kwargs):
    """Panneau verre : fond sombre translucide, bord fin, lueur douce.
    blur=False pour les grandes zones qui défilent (perf sur le Pi)."""
    kwargs.setdefault("border_radius", CINE_RADIUS)
    kwargs.setdefault("bgcolor", CINE_GLASS)
    if accent:
        kwargs.setdefault("border", ft.Border.all(1, accent))
        kwargs.setdefault("shadow", ft.BoxShadow(
            blur_radius=18, spread_radius=0,
            color=ft.Colors.with_opacity(0.35, accent)))
    if blur:
        kwargs.setdefault("blur", 16)
    return ft.Container(content, **kwargs)


def cine_button_style(color, primary=False):
    """Bouton de dialogue, même recette que les cases actives."""
    # Recette « actif discret » : fond sombre teinté, texte presque
    # blanc teinté, liseré léger, petit halo (primaire un peu plus teinté).
    bg = mix(color, "#1a1e26", 0.35 if primary else 0.2)
    fg = mix(color, "#FFFFFF", 0.45)
    return ft.ButtonStyle(
        bgcolor={ft.ControlState.HOVERED: mix("#FFFFFF", bg, 0.10),
                 ft.ControlState.DEFAULT: bg},
        color=fg, shape=ft.RoundedRectangleBorder(radius=CINE_RADIUS),
        text_style=ft.TextStyle(weight=ft.FontWeight.W_600),
        side=ft.BorderSide(1, ft.Colors.with_opacity(0.6, color)),
        elevation=3, shadow_color=ft.Colors.with_opacity(0.5, color))


def bright_button_style(color="#38B6FF"):
    """Unique bouton principal lumineux (fond plein, texte sombre)."""
    return ft.ButtonStyle(
        bgcolor={ft.ControlState.HOVERED: mix("#FFFFFF", color, 0.15),
                 ft.ControlState.DEFAULT: color},
        color="#0E1420", shape=ft.RoundedRectangleBorder(radius=CINE_RADIUS),
        text_style=ft.TextStyle(weight=ft.FontWeight.W_700),
        elevation=4, shadow_color=ft.Colors.with_opacity(0.6, color))


def neon_tab(box, text, on, color="#38B6FF"):
    """Onglet : actif néon (comme le dock de Hub mobile), inactif
    neutre grisé à liseré léger."""
    box.bgcolor = mix(color, "#1a1e26", 0.3) if on else "#2A2E36"
    box.border = ft.Border.all(
        1, ft.Colors.with_opacity(0.7, color) if on
        else ft.Colors.with_opacity(0.10, "#FFFFFF"))
    box.shadow = (ft.BoxShadow(blur_radius=14,
                               color=ft.Colors.with_opacity(0.5, color))
                  if on else None)
    box.border_radius = 10
    text.color = mix(color, "#FFFFFF", 0.4) if on else "#B4BAC6"
    text.weight = ft.FontWeight.W_600 if on else None
