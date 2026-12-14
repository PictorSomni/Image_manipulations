"""Thème de Hub : « Classique » (défaut) ou « Mobile », proche de Hub
mobile (Mobile/index.html, html.cine).

Lu une seule fois, au démarrage, AVANT que Hub et ses modules ne lisent
les couleurs de CONSTANTS : changer de thème demande de relancer Hub.
En Classique rien n'est touché (apparence identique à avant).
"""
import asyncio

import flet as ft

import CONSTANTS

THEMES = ("Classique", "Mobile")
_FILE = CONSTANTS.state_file(".hub_settings.json")


def load():
    """Thème de Hub : Mobile seul depuis 2026-12-13 (Classique masqué,
    code gardé ; rendre le réglage pour le réactiver)."""
    return "Mobile"


def save(name):
    """Enregistre le thème (appliqué au prochain lancement)."""
    data = CONSTANTS.load_json(_FILE, {})
    data["theme"] = name
    return CONSTANTS.save_json(_FILE, data)


THEME = load()
# Vrai seulement une fois apply() appelé, par Hub : les autres applis
# (Retouche photo, borne…) qui partagent ui_helpers restent en Classique.
MOBILE = False

# ── Palette Mobile, tirée des variables CSS de html.cine ─────────────────
# Fond #0d1118, tuiles rgba(26, 31, 41, .82) + 10 % de --k #8a95a8,
# texte #F7F9FC, gris #C8D0DC, accent bleu #45C3FF, violet #C49BFF.
# Les couleurs de zone (--k) sont déjà celles de Hub : inchangées.
MOBILE_PALETTE = {
    "COLOR_LIGHT_GREY": "#C8D0DC",
    "COLOR_WHITE": "#F7F9FC",
    "COLOR_BLUE": "#45C3FF",
    "COLOR_VIOLET": "#C49BFF",
}
# Teintes sans constante dédiée (codées en dur avant le thème).
_HEX = {
    "#1a1e26": "#141924",   # base des états actifs (teinte foncée)
    "#1E222A": "#2A2D33",   # fond des segmentés et du tri : gris foncé
    "#2A2E36": "#1D232E",   # onglet inactif
    "#232833": "#1A202B",   # base des événements d'agenda
    "#7A84A0": "#3A4458",   # reflet des miniatures en chargement
    "#B4BAC6": "#C8D0DC",   # gris clair (texte secondaire)
    "#C8CDD6": "#C8D0DC",   # texte des segments inactifs
}
RADIUS = 10
# Liseré clair des tuiles : rgba(200, 215, 240, .1).
TILE_LINE = "#1AC8D7F0"
# Contour des champs : rgba(214, 236, 255, .28).
INPUT_LINE = "#47D6ECFF"


def hex_(classique):
    """Couleur codée en dur : telle quelle en Classique, sa variante
    Mobile sinon."""
    if MOBILE:
        return _HEX.get(classique, classique)
    return classique


def apply():
    """Remplace la palette de CONSTANTS (Mobile seulement). À appeler
    avant tout module qui lit CONSTANTS.COLOR_* à l'import."""
    global MOBILE
    if THEME != "Mobile":
        return
    MOBILE = True
    for name, value in MOBILE_PALETTE.items():
        setattr(CONSTANTS, name, value)
    CONSTANTS.ICON_ACTION = CONSTANTS.COLOR_BLUE
    CONSTANTS.input_border = _input_border
    _patch_containers()


def _input_border(color, width=1, radius=None):
    """Champs à contour clair et arrondi de 10, focus bleu lumineux
    (comme html.cine input)."""
    neutral = color == CONSTANTS.COLOR_GREY
    line = INPUT_LINE if neutral else color
    focus = CONSTANTS.COLOR_BLUE if neutral else color
    r = RADIUS if radius is None else radius
    return {ft.ControlState.DEFAULT: ft.OutlineInputBorder(
                side=ft.BorderSide(width, line), border_radius=r),
            ft.ControlState.FOCUSED: ft.OutlineInputBorder(
                side=ft.BorderSide(width + 1, focus), border_radius=r)}


def tile_shadow():
    """Ombre portée des tuiles : 0 2px 6px rgba(0, 0, 0, .45)."""
    return ft.BoxShadow(blur_radius=6, offset=ft.Offset(0, 2),
                        color="#73000000")


def tile(k):
    """Tuile « lisible » (t2) de Hub mobile, teintée par sa couleur de
    zone k : 10 % de k sur la tuile, liseré 30 % de k, petite lueur."""
    mix = _mix
    return {"bgcolor": mix(k, CONSTANTS.COLOR_GREY, 0.10),
            "border": ft.Border.all(1, ft.Colors.with_opacity(0.3, k)),
            "shadow": [ft.BoxShadow(blur_radius=10, spread_radius=-2,
                                    color=ft.Colors.with_opacity(0.14, k)),
                       ft.BoxShadow(blur_radius=12, offset=ft.Offset(0, 4),
                                    color="#59000000")]}


def _mix(c1, c2, t):
    a = [int(c1.lstrip("#")[-6:][i:i + 2], 16) for i in (0, 2, 4)]
    b = [int(c2.lstrip("#")[-6:][i:i + 2], 16) for i in (0, 2, 4)]
    return "#" + "".join(f"{round(x * t + y * (1 - t)):02X}"
                         for x, y in zip(a, b))


def theme_extras(theme):
    """Complète le ft.Theme de Hub : surfaces Material (dialogues,
    menus, infobulles) aux couleurs de la feuille de Hub mobile."""
    if not MOBILE:
        return theme
    sheet = "#1E2532"   # #sheet : rgba(40, 48, 63, .93) sur le fond
    theme.color_scheme = ft.ColorScheme(
        primary=CONSTANTS.COLOR_BLUE, on_primary="#06121F",
        secondary=CONSTANTS.COLOR_VIOLET, on_secondary="#140A24",
        surface=CONSTANTS.COLOR_BACKGROUND,
        on_surface=CONSTANTS.COLOR_WHITE,
        on_surface_variant=CONSTANTS.COLOR_LIGHT_GREY,
        surface_container=sheet, surface_container_high=sheet,
        surface_container_highest="#262E3C",
        surface_container_low=CONSTANTS.COLOR_GREY,
        outline=INPUT_LINE, outline_variant=TILE_LINE)
    theme.dialog_theme = ft.DialogTheme(bgcolor=sheet)
    theme.popup_menu_theme = ft.PopupMenuTheme(
        color="#33363D", shape=ft.RoundedRectangleBorder(
            radius=RADIUS, side=ft.BorderSide(1, "#3845C3FF")))
    theme.tooltip_theme = ft.TooltipTheme(
        decoration=ft.BoxDecoration(
            bgcolor="#262E3C", border_radius=8,
            border=ft.Border.all(1, TILE_LINE)),
        text_style=ft.TextStyle(color=CONSTANTS.COLOR_WHITE, size=12))
    theme.divider_color = TILE_LINE
    return theme


def backdrop(page):
    """Mobile : le reste de l'interface garde le gris classique."""


def files_gradient():
    """Halo du bleu des icônes (#45C3FF à 30 % de luminosité), réservé au fond des vignettes (Mobile)."""
    # ponytail: gris neutre demandé (le bleu fausse la lecture des
    # photos) ; halo gardé ci-dessous, désactivé.
    if True:
        return None
    return ft.RadialGradient(
        center=ft.Alignment(0, -0.2), radius=1.1,
        colors=["#1F2C3E", "#232A36", "#26292F"],
        stops=[0, 0.5, 1])


def _patch_containers():
    """Mobile : tout ft.Container prend les traits des tuiles de Hub
    mobile, sans toucher au code de chaque écran.
    - arrondi des tuiles unifié à 10 px (petits arrondis 5-14 px) ;
    - tuile neutre (fond COLOR_GREY) : liseré clair + ombre portée ;
    - cliquable : transitions douces (fond, bord, ombre) et lueur au
      survol, teintée par le liseré de la tuile."""
    init = ft.Container.__init__
    grey = CONSTANTS.COLOR_GREY

    def _init(self, *args, **kwargs):
        r = kwargs.get("border_radius")
        if isinstance(r, (int, float)) and 5 <= r <= 14:
            kwargs["border_radius"] = RADIUS
        if kwargs.get("bgcolor") == grey:
            kwargs.setdefault("border", ft.Border.all(1, TILE_LINE))
            kwargs.setdefault("shadow", tile_shadow())
        if (kwargs.get("on_click") is not None
                and kwargs.get("on_hover") is None):
            kwargs.setdefault("animate", ft.Animation(
                180, ft.AnimationCurve.EASE_OUT))
            kwargs["on_hover"] = _hover_glow
            kwargs.setdefault("animate_scale", ft.Animation(
                110, ft.AnimationCurve.EASE_OUT))
            kwargs["on_click"] = _press(self, kwargs["on_click"])
        init(self, *args, **kwargs)
    ft.Container.__init__ = _init


# Lueur de survol : bleu franc (moins turquoise que #45C3FF).
GLOW_BLUE = "#111D2A"
_GLOW = {}


def _press(ctrl, cb):
    """Clic : la tuile s'enfonce (0,96) puis revient, avant l'action."""
    def _down():
        ctrl.scale = 0.96
        try:
            ctrl.update()
            ctrl.page.run_task(_up)
        except Exception:   # animation seulement
            pass

    async def _up():
        await asyncio.sleep(0.09)
        ctrl.scale = 1
        try:
            ctrl.update()
        except Exception:
            pass

    if asyncio.iscoroutinefunction(cb):
        async def _aclick(e):
            _down()
            return await cb(e)
        return _aclick

    def _click(e):
        _down()
        return cb(e)
    return _click   # id(conteneur) -> (lueur posée, ombre d'avant)


def _hover_glow(e):
    """Survol : lueur de la couleur du liseré (bleu à défaut), retirée à
    la sortie si personne n'a changé l'ombre entre-temps."""
    c = e.control
    on = e.data in (True, "true", "True")
    glow, prev = _GLOW.get(id(c), (None, None))
    if on:
        if glow is not None and c.shadow is glow:
            return
        k = GLOW_BLUE
        side = getattr(c.border, "top", None)
        if (side is not None and isinstance(side.color, str)
                and side.color != TILE_LINE):
            k = side.color.split(",")[0]
        if not k.startswith("#"):
            k = GLOW_BLUE
        glow = ft.BoxShadow(blur_radius=14, spread_radius=0,
                            color=ft.Colors.with_opacity(
                                0.35, "#" + k.lstrip("#")[-6:]))
        _GLOW[id(c)] = (glow, c.shadow)
        c.shadow = glow
    elif glow is not None and c.shadow is glow:
        c.shadow = prev
        _GLOW.pop(id(c), None)
    else:
        return
    try:
        c.update()
    except Exception:
        pass
