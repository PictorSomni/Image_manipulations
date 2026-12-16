"""Toasts : messages de Hub en petites cartes animées en haut à droite
(en bas, ils masquaient les boutons Envoyer/OK des dialogues),
à la place du terminal qui s'ouvrait à chaque ligne."""
import asyncio
import random
import re
import time

import flet as ft

import CONSTANTS

_DUR = ft.Animation(220, ft.AnimationCurve.EASE_OUT)
_MAX = 4          # cartes visibles en même temps
_FUN = (
    "Je monte la DeLorean à 88 miles à l'heure…",
    "Je cherche 1,21 gigowatts…",
    "Ta princesse est dans un autre château…",
    "Je ramasse les pièces dans le tuyau vert…",
    "C'est dangereux d'y aller seul, je prends l'épée…",
    "Je fouille les buissons à la recherche de rubis…",
    "Je règle les boucliers déflecteurs…",
    "Distorsion 5, Monsieur Sulu…",
    "Je téléporte tes fichiers, Scotty s'en occupe…",
    "Je calibre le convecteur temporel…",
    "Je souffle dans la cartouche…",
    "Je fais le Konami code…",
    "Je cherche le dernier fragment de Triforce…",
    "Je passe en vitesse lumière…",
    "Je demande conseil au Maître Jedi…",
    "Je vise la sortie, pas le trou de ver…",
    "Je ramasse les champignons, pas les rouges à pois…",
    "Je fais une sauvegarde avant le boss…",
    "J'insère une pièce pour continuer…",
    "Je réveille HAL, il est un peu grognon…",
    "Je débranche Skynet, par précaution…",
    "Je suis le lapin blanc…",
)
_LIFE = 4.5       # secondes (erreurs : x2)

_KINDS = {  # type -> (couleur, icône)
    "ok": (CONSTANTS.COLOR_GREEN, ft.Icons.CHECK_CIRCLE),
    "err": (CONSTANTS.COLOR_RED, ft.Icons.ERROR),
    "warn": (CONSTANTS.COLOR_YELLOW, ft.Icons.WARNING_ROUNDED),
    "info": (CONSTANTS.COLOR_BLUE, ft.Icons.INFO),
}


def kind_of(message, color=None):
    m = message.upper()
    if "[ERREUR]" in m or "ERREUR" in m[:12] or color == CONSTANTS.COLOR_RED:
        return "err"
    if "[OK]" in m or "✅" in message or color == CONSTANTS.COLOR_GREEN:
        return "ok"
    if "[ATTENTION]" in m or "⚠" in message:
        return "warn"
    return "info"


class Toasts:
    def __init__(self, page):
        self.page = page
        self.col = ft.Column(spacing=8, right=16, top=120, width=380,
                             horizontal_alignment=ft.CrossAxisAlignment.END)
        page.overlay.append(self.col)
        self.busy = None

    def _card(self, text, kind, progress=False):
        page_run = self.page.run_task
        color, icon = _KINDS[kind]
        text = re.sub(r"^\s*\[(OK|ERREUR|ATTENTION|INFO)\]\s*", "", text)
        label = ft.Text(text, size=13, color=CONSTANTS.COLOR_WHITE)
        # En cours : 3 boules qui sautent au lieu de l'icône, on voit
        # que ça travaille (retour user).
        lead = (ft.Row([ft.Container(
            width=7, height=7, border_radius=4, bgcolor=color,
            animate_offset=ft.Animation(260, ft.AnimationCurve.EASE_IN_OUT))
            for _ in range(3)], spacing=4, tight=True)
            if progress else ft.Icon(icon, color=color, size=20))
        self._lead = lead
        items = [lead,
                 ft.Container(label, expand=True)]
        if kind == "err":
            # Bouton Copier pour envoyer l'erreur à Claude (retour user).
            async def _copy(e, t=text):
                await ft.Clipboard().set(t)
                e.control.icon = ft.Icons.CHECK
                e.control.update()
            items.append(ft.IconButton(
                ft.Icons.CONTENT_COPY, icon_size=16, icon_color=color,
                tooltip="Copier", on_click=_copy))
        row = ft.Row(items, spacing=10,
                     vertical_alignment=ft.CrossAxisAlignment.START)
        bar = ft.ProgressBar(
            color=color, bgcolor=ft.Colors.with_opacity(0.15, color),
            height=3)
        content = (ft.Column([row, bar], spacing=8, tight=True)
                   if progress else row)
        card = ft.Container(
            ft.Stack([
                ft.Container(content, padding=ft.Padding(16, 10, 12, 10)),
                ft.Container(width=4, bgcolor=color, left=0, top=0,
                             bottom=0),
            ]),
            bgcolor=CONSTANTS.COLOR_GREY, border_radius=10, width=380,
            clip_behavior=ft.ClipBehavior.HARD_EDGE,
            border=ft.Border.all(1, ft.Colors.with_opacity(0.35, color)),
            shadow=ft.BoxShadow(blur_radius=18, spread_radius=1,
                                color=ft.Colors.with_opacity(0.45, "#000000")),
            opacity=0, offset=ft.Offset(0.15, 0), scale=0.85,
            animate_opacity=_DUR, animate_offset=_DUR,
            animate_scale=ft.Animation(260, ft.AnimationCurve.EASE_OUT_BACK),
            on_click=lambda e: page_run(self._drop, e.control))
        card.bar = bar
        card.data = label
        return card

    async def _show(self, card):
        self.col.controls.append(card)
        while len(self.col.controls) > _MAX:
            old = next((c for c in self.col.controls if c is not self.busy),
                       None)
            if old is None:
                break
            self.col.controls.remove(old)
        self.page.update(self.col)
        await asyncio.sleep(0.02)
        card.opacity, card.offset, card.scale = 1, ft.Offset(0, 0), 1
        self.page.update(self.col)

    async def _drop(self, card):
        if card not in self.col.controls:
            return
        card.opacity, card.offset = 0, ft.Offset(0.15, 0)
        self.page.update(self.col)
        await asyncio.sleep(0.25)
        if card in self.col.controls:
            self.col.controls.remove(card)
            self.page.update(self.col)

    async def show(self, message, color=None):
        """À appeler dans la boucle Flet (async)."""
        kind = kind_of(message, color)
        if kind == "err" and self.busy is not None:
            self.busy_failed = True
        if self.busy is not None and kind == "info":
            # Pendant une action : la carte « en cours » montre la
            # dernière ligne au lieu d'empiler des cartes.
            self.busy.data.value = message
            self.page.update(self.busy)
            return
        last = getattr(self, "last_info", None)
        if kind == "info" and last is not None and last in self.col.controls:
            # Lignes « image 1, image 2… » hors action : la même carte se
            # met à jour au lieu d'une carte par ligne (retour user).
            last.data.value = message
            last.t = time.monotonic()
            self.page.update(last)
            return
        card = self._card(message, kind)
        card.t = time.monotonic()
        if kind == "info":
            self.last_info = card
        await self._show(card)
        life = _LIFE * (2 if kind == "err" else 1)
        while time.monotonic() - card.t < life:
            await asyncio.sleep(life - (time.monotonic() - card.t))
        await self._drop(card)

    async def busy_start(self, message="En cours…"):
        if self.busy is None:
            self.busy = self._card(message, "info", progress=True)
            self.busy_title = message.rstrip("… .")
            self.busy_t0 = time.monotonic()
            self.busy_failed = False
            await self._show(self.busy)
            self.page.run_task(self._bounce, self.busy, self._lead.controls)

    async def _bounce(self, card, dots):
        # Phrases farfelues tant que l'action n'écrit rien d'autre
        # (retour user, façon Discord / Claude Code).
        fun = random.sample(_FUN, len(_FUN))
        i = 0
        while card is self.busy and card in self.col.controls:
            if i % 14 == 13 and card.data.value in (*_FUN, "En cours…"):
                card.data.value = fun[(i // 14) % len(fun)]
            for j, d in enumerate(dots):
                d.offset = ft.Offset(0, -0.8 if j == i % 3 else 0)
            self.page.update(card)
            i += 1
            await asyncio.sleep(0.18)

    async def busy_progress(self, value, message):
        # Vraie barre (copie) : fraction 0-1 + « 42 % · 3 min restantes ».
        if self.busy is not None:
            self.busy.bar.value = value
            self.busy.data.value = message
            self.page.update(self.busy)

    async def busy_cancel(self, fn):
        # Bouton Annuler sur la carte « en cours » (copie longue).
        for _ in range(40):   # busy_start est planifié juste avant
            if self.busy is not None:
                break
            await asyncio.sleep(0.05)
        else:
            return
        row = self.busy.content.controls[0].content.controls[0]
        row.controls.append(ft.TextButton(
            "Annuler", style=ft.ButtonStyle(color=CONSTANTS.COLOR_RED),
            on_click=lambda e: fn()))
        self.page.update(self.busy)

    async def busy_end(self):
        card, self.busy = self.busy, None
        if card is None:
            return
        await self._drop(card)
        if self.busy_failed:
            return
        # Fin réussie : carte verte qui « saute », titre + durée (retour
        # user : feedback à la fin d'une action).
        secs = time.monotonic() - self.busy_t0
        took = f"{secs:.0f} s" if secs < 90 else f"{secs / 60:.0f} min"
        done = self._card(f"{self.busy_title} · {took}", "ok")
        done.scale = 0.85
        await self._show(done)
        done.scale = 1
        self.page.update(done)
        await asyncio.sleep(2.2)
        await self._drop(done)
