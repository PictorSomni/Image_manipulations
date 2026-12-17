"""Fenêtre mail unique de Hub : réponse, nouveau mail, « commande prête ».

Toute modification ici vaut partout (briefing, tâches, Kanban).
La webapp a son équivalent dans Mobile/mail.js.
"""

import base64
import datetime
import json
import os

import flet as ft

import CONSTANTS
import hub_sync

# Adresses déjà écrites / reçues : copie locale du cache du Pi, lue au
# démarrage, rafraîchie une fois par session.
_CONTACTS_FILE = os.path.join(os.path.expanduser("~"), ".hub_contacts.json")
try:
    with open(_CONTACTS_FILE, encoding="utf-8") as _f:
        _contacts = json.load(_f)
except (OSError, ValueError):
    _contacts = []
_fresh = {"done": False}


def _save_contacts(out):
    try:
        with open(_CONTACTS_FILE + ".tmp", "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False)
        os.replace(_CONTACTS_FILE + ".tmp", _CONTACTS_FILE)
    except OSError:
        pass

TONES = [("professionnel et chaleureux", "Chaleureux"),
         ("professionnel et sobre", "Sobre"), ("très bref", "Bref")]


_JOURS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi",
          "dimanche")


def _when(iso):
    """« vendredi 20/11 · 14:43 » d'après la date ISO du mail."""
    try:
        d = datetime.datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return ""
    return f"{_JOURS[d.weekday()]} {d:%d/%m} · {d:%H:%M}"


def build(ui, bg, show, close, seg, field, dock=None):
    """Renvoie open_mail(...) branché sur les outils de hub_mails."""
    page = ui.page
    WHITE, LIGHT_GREY, GREY = ui.WHITE, ui.LIGHT_GREY, ui.GREY

    def _card(label, color, controls):
        """Bloc encadré (message reçu / réponse), liseré de couleur."""
        return ft.Container(
            ft.Column([ft.Text(label, size=14, weight=ft.FontWeight.BOLD,
                               color=color), *controls],
                      tight=True, spacing=8),
            bgcolor=ft.Colors.with_opacity(0.06, WHITE), border_radius=8,
            padding=12, border=ft.Border(
                left=ft.BorderSide(4, color)))

    def open_mail(to="", subject="", text=None, text_tu=None, reply=None,
                  header=None, extra_actions=(), on_sent=None, files=()):
        """reply : mail auquel on répond (adresse et objet imposés).
        text_tu : variante tutoyée du texte, appliquée au choix « Tu »
        tant que le texte n'a pas été retouché.
        header : contrôles affichés au-dessus (pièces du mail reçu…)."""
        o = {"tu": False, "tone": TONES[0][0], "touched": False}
        sugg = ft.Row(wrap=True, spacing=6, run_spacing=6)

        def _pick(addr):
            to_f.value = addr
            sugg.controls.clear()
            page.update()

        def _suggest(e=None):
            q = (to_f.value or "").strip().lower()
            sugg.controls = [
                ft.Button(f"{c['n']} · {c['a']}" if c["n"] else c["a"],
                          bgcolor=ui.BLUE, color="#10141a",
                          on_click=lambda e, a=c["a"]: _pick(a))
                for c in _contacts
                if len(q) >= 2 and q in (c["a"] + " " + c["n"]).lower()
            ][:6]
            page.update()

        def _loaded(out):
            if isinstance(out, list) and out:
                _contacts[:] = out
                _save_contacts(out)
                _suggest()

        def _typed(e):
            if not _fresh["done"]:
                _fresh["done"] = True
                bg(lambda: hub_sync.mail("contacts"), _loaded)
            _suggest()

        to_f = field(label="À", value=reply["from"] if reply else to,
                     read_only=bool(reply), autofocus=not (to or reply),
                     visible=not reply, on_change=_typed)
        subj_f = field(label="Objet", value=subject,
                       visible=not reply)
        hint = field(hint_text="Consignes", multiline=True, min_lines=1,
                     max_lines=3)
        if text is None:
            text = (reply.get("draft") or "") if reply else "Bonjour,\n\n"
        body = field(label="Message", multiline=True, min_lines=10,
                     max_lines=16, value=text,
                     on_change=lambda e: o.update(touched=True))
        status = ft.Text("", size=13, color=WHITE)
        joined = list(files)
        names = ft.Row([], wrap=True, spacing=6, run_spacing=4)

        def _render():
            # Une puce par pièce jointe, avec une croix pour la retirer
            # (retour user).
            names.controls = [ft.Container(
                ft.Row([ft.Icon(ft.Icons.ATTACH_FILE, size=14, color=WHITE),
                        ft.Text(os.path.basename(p), size=13, color=WHITE),
                        ft.IconButton(ft.Icons.CLOSE, icon_size=14,
                                      icon_color=WHITE, tooltip="Retirer",
                                      on_click=lambda e, p=p: _remove(p))],
                       spacing=2, tight=True),
                bgcolor=GREY, border_radius=12,
                padding=ft.Padding(8, 0, 0, 0)) for p in joined]

        def _remove(p):
            joined.remove(p)
            _render()
            page.update()
        _render()

        def _tu(v):
            o["tu"] = v
            if text_tu and not o["touched"]:
                body.value = text_tu if v else text
                body.update()

        async def _join(e):
            picked = await ft.FilePicker().pick_files(
                dialog_title="Joindre des fichiers", allow_multiple=True,
                initial_directory=ui.state["folder"] or None)
            joined.extend(f.path for f in picked or [] if f.path)
            _render()
            page.update()

        def _add(paths):
            joined.extend(p for p in paths if p not in joined)
            _render()
            page.update()

        def _dropped(e):
            # Photos glissées depuis Fichiers : la sélection entière si la
            # tuile en fait partie (même règle que les autres dépôts).
            path = e.src.data
            sel = list(getattr(ui, "selected", []))
            paths = sel if path in sel else [path]
            _add([p for p in paths if os.path.isfile(p)])

        def _files():
            out = []
            for p in joined:
                with open(p, "rb") as f:
                    out.append({"name": os.path.basename(p), "data":
                                base64.b64encode(f.read()).decode()})
            return out

        def _draft(e):
            status.value = "Rédaction…"
            page.update()
            if reply:
                work = lambda: hub_sync.mail(  # noqa: E731
                    "draft", id=reply["message_id"], tu=o["tu"],
                    tone=o["tone"], hint=hint.value or "")
            else:
                work = lambda: hub_sync.mail(  # noqa: E731
                    "compose", to=to_f.value, subject=subj_f.value,
                    tu=o["tu"], tone=o["tone"], hint=hint.value or "")
            bg(work, _drafted)

        def _drafted(out):
            if isinstance(out, Exception):
                status.value = f"Erreur : {out}"
            else:
                status.value, body.value = "", out
                o["touched"] = True
            # Sans ça, le texte n'apparaissait qu'en changeant d'onglet.
            page.update()

        def _send(e):
            if not (body.value or "").strip() or o.get("sending"):
                return
            o["sending"] = True  # double clic = double envoi (audit)
            status.value = "Envoi…"
            page.update()
            if reply:
                work = lambda: hub_sync.mail(  # noqa: E731
                    "reply", id=reply["message_id"], text=body.value,
                    files=_files())
            else:
                work = lambda: hub_sync.mail(  # noqa: E731
                    "new", to=to_f.value, subject=subj_f.value,
                    text=body.value, files=_files())
            bg(work, _sent)

        def _proof(e, mode="proof"):
            if not (body.value or "").strip():
                return
            status.value = "Relecture…" if mode == "proof" else "Réécriture…"
            page.update()
            text = body.value
            bg(lambda: hub_sync.ask_claude(  # noqa: E731
                hub_sync.claude_prompt(text, mode),
                skill="copywriting" if mode == hub_sync.MAIL_REWRITE
                else hub_sync.mode_skill(mode)), _drafted)

        def _sent(out):
            o["sending"] = False
            if isinstance(out, Exception):
                status.value = f"Erreur : {out}"
                return
            close(dlg)
            if on_sent:
                on_sent()

        received = ([ft.Row([
            ft.Text(reply["from"], size=13, color=LIGHT_GREY,
                    selectable=True, expand=True),
            ft.Text(_when(reply.get("date")), size=13, color=WHITE)])]
            if reply else []) \
            + list(header or [])
        title = (reply.get("subject") or "(sans sujet)") if reply \
            else "Mail"
        title_row = ft.Row([
            ft.Text(title, expand=True, size=16, color=WHITE,
                    weight=ft.FontWeight.BOLD),
            ft.IconButton(ft.Icons.CLOSE, icon_color=LIGHT_GREY,
                          tooltip="Fermer",
                          on_click=lambda e: close(dlg))])
        content = ft.Column([
            *([_card("Message reçu", LIGHT_GREY, received)]
              if received else []),
            *([to_f, sugg, subj_f] if not reply else []),
            ft.DragTarget(
                group="files", on_accept=_dropped,
                content=_card("Réponse" if reply else "Message", ui.BLUE,
                              [body, names, status]))],
            tight=True, spacing=14, scroll=ft.ScrollMode.AUTO)
        def _ai(e):
            # Rédaction IA masquée : petite fenêtre à la demande (retour
            # user).
            def _go(e):
                close(pop)
                _draft(e)
            hint.width = None
            o.update(tu=False, tone=TONES[0][0])  # = choix affichés
            pop = ui._dialog(
                title=ft.Text("Rédaction IA"), bar_color=ui.VIOLET,
                content=ft.Column([
                    seg([(False, "Vous"), (True, "Tu")], _tu),
                    seg(TONES, lambda v: o.update(tone=v)), hint],
                    tight=True, spacing=14, width=440,
                    horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
                actions=[ui._dlg_btn("Annuler",
                                     on_click=lambda e: close(pop)),
                         ui._dlg_btn("Rédiger", color=ui.VIOLET,
                                     on_click=_go)])
            show(pop)

        actions = [*extra_actions,
                   ui._dlg_btn("Joindre", color=CONSTANTS.COLOR_MINT,
                               on_click=_join),
                   ui._dlg_btn("Rédaction IA", color=ui.VIOLET,
                               on_click=_ai),
                   ui._dlg_btn("Relecture", color=ui.VIOLET,
                               on_click=_proof),
                   ui._dlg_btn("Réécrire", color=ui.VIOLET,
                               on_click=lambda e: _proof(
                                   e, hub_sync.MAIL_REWRITE)),
                   ui._dlg_btn("Envoyer", "primary", on_click=_send)]
        if dock:
            # Pleine largeur : reçu + consignes à gauche, réponse à droite.
            for f in (to_f, subj_f, hint, body):
                f.width = None
            left = ft.Column(content.controls[:-1], spacing=14,
                             expand=True, scroll=ft.ScrollMode.AUTO,
                             horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
            right = ft.Column(content.controls[-1:], expand=True, spacing=14,
                              scroll=ft.ScrollMode.AUTO,
                              horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
            for c in content.controls:
                c = getattr(c, "content", c) if isinstance(
                    c, ft.DragTarget) else c
                if isinstance(c, ft.Container):
                    c.content.horizontal_alignment = \
                        ft.CrossAxisAlignment.STRETCH
                    for x in c.content.controls:
                        if hasattr(x, "width"):
                            x.width = None
            # Joindre/Envoyer sous la réponse, Retirer/Tâche centrés en
            # haut, à côté du sujet (retour user).
            right = ft.Column([right, ft.Row(
                actions[-3:], alignment=ft.MainAxisAlignment.END)],
                expand=True, spacing=8)
            if extra_actions:
                t = title_row.controls[0]
                t.expand = 1
                title_row.controls = [
                    t, ft.Row(list(extra_actions), tight=True),
                    ft.Container(expand=1), title_row.controls[1]]
            row = ft.Row([left, right], spacing=16, expand=True,
                         vertical_alignment=ft.CrossAxisAlignment.START)
            dlg = dock(title_row, row, [], add=_add)
            return dlg
        content.width = 600
        content.height = max(300, min(680, (page.height or 900) - 220))
        dlg = ui._dialog(title=title_row, content=content, actions=actions,
                         inset_padding=ft.Padding(20, 40, 20, 40))
        show(dlg)
        return dlg

    return open_mail
