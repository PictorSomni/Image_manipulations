"""Hub : briefing du matin, réponses aux mails et « commande prête ».

Tout passe par le Pi (hub_sync.mail → Data/mail_reply.py) ; rien n'est
envoyé sans clic sur « Envoyer ».
"""
import datetime
import os
import re
import tempfile
import threading
import time
import urllib.parse
import webbrowser

import flet as ft

import CONSTANTS
import hub_theme
import hub_sync
import mail_compose
import thumb_cache
import ui_helpers

# Le message de Charles, mot pour mot (+ le prix s'il est connu).
READY = ("Bonjour,\n\nVotre commande est prête, vous pouvez venir la "
         "chercher au magasin.{prix}\n\nA bientôt,\nStudio C")
READY_TU = ("Bonjour,\n\nTa commande est prête, tu peux venir la "
            "chercher au magasin.{prix}\n\nA bientôt,\nStudio C")


def build(ui):
    page = ui.page
    DARK, WHITE, GREY = ui.DARK, ui.WHITE, ui.GREY
    LIGHT_GREY, RED, BLUE = ui.LIGHT_GREY, ui.RED, ui.BLUE
    YELLOW, GREEN = CONSTANTS.COLOR_YELLOW, CONSTANTS.COLOR_GREEN
    _dialog, _dlg_btn, _run_task = ui._dialog, ui._dlg_btn, ui._run_task
    # Rempli par Hub une fois l'onglet Fichiers prêt (open_folder).
    hooks = {}

    def _bg(work, done):
        """work() dans un fil, puis done(résultat ou exception) dans l'UI."""
        def _run():
            try:
                out = work()
            except Exception as exc:  # Pi injoignable, envoi refusé…
                out = exc

            async def _apply():
                # Une erreur dans done() ne doit pas bloquer l'affichage
                # (interface figée après un envoi, retour user).
                try:
                    done(out)
                except Exception:
                    import traceback
                    traceback.print_exc()
                finally:
                    page.update()
            _run_task(_apply)
        threading.Thread(target=_run, daemon=True).start()

    def _show(dlg):
        ui_helpers.show_dialog(page, dlg)

    def _close(dlg):
        if dlg is _DOCK:
            _dock_close()
            return
        # Pas de retrait de page.overlay dans la même mise à jour : le
        # client ne voit jamais open=False et le dialogue reste orphelin.
        dlg.open = False
        page.update()

    def _seg(options, on_pick):
        texts = [ft.Text(label, size=11) for _v, label in options]
        return ft.CupertinoSlidingSegmentedButton(
            selected_index=0, controls=texts, thumb_color=BLUE, width=560,
            on_change=lambda e: on_pick(
                options[e.control.selected_index][0]))

    def _field(**kw):
        return ft.TextField(width=560, bgcolor=DARK, color=WHITE,
                            border=CONSTANTS.input_border(GREY), **kw)

    # Bandeau Mails à part (retour user) : la rédaction survit aux
    # changements d'onglet, terminal au-dessous.
    _DOCK = object()
    mails_body = ft.Container(expand=True, padding=ft.Padding(12, 6, 12, 8),
                              alignment=ft.Alignment.TOP_LEFT)
    _MAILS_MIN, _MAILS_MAX = 160, 900

    def _on_mails_resize(e):
        mails_panel.height = max(_MAILS_MIN, min(
            _MAILS_MAX, mails_panel.height - e.local_delta.y))
        mails_panel.update()
        hooks.get("sync_btn", lambda: None)()

    mails_panel = ft.Container(
        content=ft.Column([
            ft.GestureDetector(
                content=ft.Container(height=6, bgcolor=BLUE),
                mouse_cursor=ft.MouseCursor.RESIZE_UP_DOWN,
                on_pan_update=_on_mails_resize),
            mails_body], spacing=0, expand=True),
        bgcolor=DARK, height=480, visible=False)

    _cur = {"add": None}

    def _dock(title_row, content, actions, add=None):
        _cur["add"] = add
        content.expand = True
        mails_body.content = ft.Column([
            title_row, content,
            *([ft.Row(actions, alignment=ft.MainAxisAlignment.END,
                      wrap=True)] if actions else [])],
            spacing=8, expand=True)
        # Ouvert depuis une fiche (tâche…) : on la ferme pour voir le
        # bandeau au lieu de le laisser sous le voile (retour user).
        for c in page.overlay:
            if isinstance(c, ft.AlertDialog) and c.open:
                c.open = False
        mails_panel.visible = True
        hooks.get("sync_btn", lambda: None)()
        page.update()
        return _DOCK

    def _dock_close():
        _cur["add"] = None
        _idle_fill()
        hooks.get("sync_btn", lambda: None)()
        page.update()

    _last = {"b": None}

    _MAILS_CACHE = CONSTANTS.state_file(".mails_cache.json")
    _recent = {"list": ui._load_json(_MAILS_CACHE, None), "todo": False,
               "loading": False}

    def _mail_tiles():
        """Tous les mails triés (sans spams), récents d'abord : à traiter
        en bleu, répondus en vert, retirés en gris (retour user)."""
        lst = _recent["list"]
        if lst is None:
            return [ft.Text("Chargement…", color=LIGHT_GREY)]

        def _done(m):
            m["done"] = m["replied"] = True
            _recent_load()
            if _last["b"] and not isinstance(_last["b"], Exception):
                b = _last["b"]
                b["mails"] = [x for x in b["mails"]
                              if x["message_id"] != m["message_id"]]
                _briefing_fill(b)

        def _dismiss(m):
            m["done"] = True
            _bg(lambda: hub_sync.mail("done", id=m["message_id"]),
                lambda out: _recent_load())

        def _tile(m):
            if not m.get("done"):
                color, icon = BLUE, ft.Icons.MAIL_OUTLINE
            elif m.get("replied"):
                color, icon = GREEN, ft.Icons.REPLY
            else:
                color, icon = GREY, ft.Icons.DRAFTS_OUTLINED
            todo = not m.get("done")
            # Clic droit : marquer comme lu sans ouvrir (retour user).
            box = _tile_box(m, color, icon, todo)
            if not todo:  # sans handler, GestureDetector plante
                return box
            return ft.GestureDetector(
                on_secondary_tap=lambda e: _dismiss(m), content=box)

        def _tile_box(m, color, icon, todo):
            return ft.Container(ft.ListTile(
                leading=ft.Icon(icon, color=color),
                title=ft.Text(m.get("name") or m["from"],
                              color=WHITE if todo else LIGHT_GREY,
                              weight=ft.FontWeight.BOLD if todo else None),
                subtitle=ft.Text(m.get("summary") or m.get("subject", ""),
                                 color=LIGHT_GREY, max_lines=1),
                trailing=ft.Text(mail_compose._when(m.get("date")), size=12,
                                 color=WHITE if todo else LIGHT_GREY),
                on_click=lambda e: open_reply(
                    m, _done, _dismiss if todo else None)),
                border=ft.Border(left=ft.BorderSide(4, color)))
        return [_tile(m) for m in lst
                if not (_recent["todo"] and m.get("done"))]

    def _recent_load():
        # Copie locale affichée tout de suite ; le Pi ne renvoie en
        # entier que les mails absents du cache (retour user).
        cache = {m["message_id"]: m for m in _recent["list"] or ()
                 if m.get("message_id")}
        _recent["loading"] = True

        def _got(out):
            _recent["loading"] = False
            if not isinstance(out, Exception):
                lst = []
                for m in out:
                    old = cache.get(m.get("message_id"))
                    lst.append({**old, **m} if old else m)
                _recent["list"] = lst
                ui._save_json(_MAILS_CACHE, lst)
            if mails_panel.visible and _idle():
                _idle_fill()
                page.update()
        _bg(lambda: hub_sync.mail("recent", limit=80, known=list(cache)),
            _got)

    def _fetch(e):
        # Relève tout de suite la boîte (sinon toutes les 15 min).
        _recent["loading"] = True
        _idle_fill()
        page.update()
        _bg(lambda: hub_sync.mail("fetch"), lambda out: _recent_load())

    def _idle():
        return mails_body.content is None or \
            getattr(mails_body.content, "data", None) == "idle"

    def _toggle_todo(e):
        _recent["todo"] = not _recent["todo"]
        _idle_fill()
        page.update()

    def _idle_fill():
        mails_body.content = ft.Column(data="idle", expand=True, controls=[
            ft.Row([
                ft.Text("Mails", color=BLUE, size=16,
                        weight=ft.FontWeight.BOLD),
                ft.Row([ft.ProgressRing(width=14, height=14,
                                        stroke_width=2, color=BLUE),
                        ft.Text("Nouveaux mails…", size=12,
                                color=LIGHT_GREY)],
                       spacing=6, visible=_recent["loading"]),
                ft.Container(expand=True),
                ft.IconButton(
                    ft.Icons.MARK_EMAIL_UNREAD, tooltip="À traiter",
                    icon_color=DARK if _recent["todo"] else BLUE,
                    bgcolor=BLUE if _recent["todo"] else None,
                    on_click=_toggle_todo),
                ft.IconButton(ft.Icons.REFRESH, icon_color=BLUE,
                              tooltip="Rafraîchir", on_click=_fetch,
                              disabled=_recent["loading"]),
                ft.IconButton(ft.Icons.SEARCH, icon_color=BLUE,
                              tooltip="Rechercher", on_click=search_mails),
                ft.IconButton(ft.Icons.EDIT, icon_color=BLUE,
                              tooltip="Nouveau mail",
                              on_click=lambda e: new_mail())]),
            ft.ListView(_mail_tiles(), expand=True)])

    def toggle_mails(e=None):
        if _idle():
            _recent_load()
            _idle_fill()
        mails_panel.visible = not mails_panel.visible
        hooks.get("sync_btn", lambda: None)()
        page.update()

    open_mail = mail_compose.build(ui, _bg, _show, _close, _seg, _field,
                                   dock=_dock)

    VIEWER_EXTS = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp",
                   ".tif", ".tiff", ".pdf")

    def _mail_files(m):
        """Pièces jointes du mail : un bouton par fichier (ouvert dans
        l'application par défaut) et « Enregistrer » dans un dossier."""
        fid = m["files_id"]
        files = ft.Row([], wrap=True, spacing=6)
        temp = os.path.join(tempfile.gettempdir(), "hub_mail_files", fid)
        status = ft.Text("", size=11, color=LIGHT_GREY)

        def _download(folder, names):
            os.makedirs(folder, exist_ok=True)
            for n in names:
                with open(os.path.join(folder, n), "wb") as f:
                    f.write(hub_sync.file_req("GET", fid, n))
            return folder

        def _open(n):
            # Images/PDF : le mail se ferme et la pièce jointe s'affiche
            # en plein écran dans la visionneuse (retour user).
            def _shown(out):
                if isinstance(out, Exception):
                    return
                path = os.path.join(out, n)
                if os.path.splitext(n)[1].lower() not in VIEWER_EXTS:
                    ui._open_file_default(path)
                    return
                for c in page.overlay:
                    if isinstance(c, ft.AlertDialog):
                        c.open = False
                page.update()
                ui._open_viewer(path)
            _bg(lambda: _download(temp, [n]), _shown)

        def _preview(names):
            """Aperçu sous le message (retour user) : images et 1re page
            des PDF, rendues via thumb_cache comme dans Fichiers."""
            out = []
            for n in names:
                if os.path.splitext(n)[1].lower() in VIEWER_EXTS:
                    _download(temp, [n])
                    data = thumb_cache.get_or_generate(
                        os.path.join(temp, n), size_px=1600)
                    if data:
                        out.append((n, data))
            return out

        def _previewed(out):
            if isinstance(out, Exception):
                return
            previews.controls = [ft.GestureDetector(
                ft.Image(src=data, width=560, fit=ft.BoxFit.CONTAIN,
                         border_radius=CONSTANTS.BUTTON_RADIUS),
                mouse_cursor=ft.MouseCursor.CLICK,
                on_tap=lambda e, n=n: _open(n)) for n, data in out]

        def _saved(out):
            if isinstance(out, Exception):
                status.value = f"Erreur : {out}"
                return
            status.value = f"Enregistré dans {out}"
            if out == ui.state["folder"]:
                ui._refresh_folder()
            elif "open_folder" in hooks:
                # Autre dossier : on l'ouvre dans Fichiers (retour user).
                open_btn.data = out
                _open_in_hub(None)
                return
            open_btn.data = out
            open_btn.visible = "open_folder" in hooks

        def _open_in_hub(e):
            for c in page.overlay:
                if isinstance(c, ft.AlertDialog):
                    c.open = False
            hooks["open_folder"](open_btn.data)

        async def _save(e):
            # Sélecteur ouvert sur le dossier de l'onglet (retour user).
            folder = await ft.FilePicker().get_directory_path(
                dialog_title="Enregistrer les pièces jointes dans",
                initial_directory=ui.state["folder"] or None)
            if folder:
                status.value = "Téléchargement…"
                page.update()
                names = [c.data for c in files.controls]
                _bg(lambda: _download(folder, names), _saved)

        def _listed(names):
            if isinstance(names, Exception):
                status.value = f"Pièces jointes indisponibles : {names}"
                names = []
            elif not names:
                status.value = "Pièces jointes pas encore récupérées"
            actions.visible = bool(names)
            files.controls = [ft.TextButton(
                n, icon=ft.Icons.ATTACH_FILE, data=n,
                on_click=lambda e, n=n: _open(n)) for n in names]
            _bg(lambda: _preview(names), _previewed)
        previews = ft.Column(spacing=8, tight=True)
        _bg(lambda: hub_sync.list_files(fid), _listed)
        open_btn = ft.TextButton("Ouvrir dans Hub",
                                 icon=ft.Icons.FOLDER_OPEN_OUTLINED,
                                 visible=False, on_click=_open_in_hub)
        def _save_here(e):
            folder = ui.state["folder"]
            if not folder:
                return
            status.value = "Téléchargement…"
            page.update()
            names = [c.data for c in files.controls]
            _bg(lambda: _download(folder, names), _saved)

        def _save_temp(e):
            # TEMP/AAAA-MM-JJ/NN/ comme Transfert vers TEMP (retour user).
            day = os.path.join(CONSTANTS.TEMP_FOLDER,
                               datetime.date.today().isoformat())
            n = 1
            while os.path.exists(os.path.join(day, f"{n:02d}")):
                n += 1
            folder = os.path.join(day, f"{n:02d}")
            status.value = "Téléchargement…"
            page.update()
            names = [c.data for c in files.controls]
            _bg(lambda: _download(folder, names), _saved)

        actions = ft.Row([
            ft.TextButton("TEMP", icon=ft.Icons.DOWNLOAD_FOR_OFFLINE,
                          on_click=_save_temp),
            ft.TextButton("Enregistrer dans le dossier en cours",
                          icon=ft.Icons.DOWNLOAD, on_click=_save_here),
            ft.TextButton("Enregistrer sous…",
                          icon=ft.Icons.DRIVE_FOLDER_UPLOAD_OUTLINED,
                          on_click=_save),
            open_btn], spacing=6, wrap=True, visible=False)
        return ft.Column([previews, files, actions, status],
            spacing=4, tight=True)

    # ── Réponse à un mail (fenêtre commune : mail_compose) ───────────────
    def mail_to_task(m):
        """Fiche « nouvelle tâche » préremplie d'après le mail."""
        sender = m.get("from", "")
        mail = re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", sender)
        name = sender.split("<")[0].strip().strip('"')
        body = m.get("body", "")
        tel = re.search(r"(?:\+|00)?\d[\d ./-]{7,}\d", body)
        task = {
            "demande": " – ".join(
                x for x in (name, m.get("subject", "")) if x),
            "email": mail.group(0) if mail else "",
            "telephone": tel.group(0) if tel else "",
            "notes": body,
            "files_id": m.get("files_id", "")}
        # Commande MonObjet : vrai client, prix, déjà payé.
        client = re.search(r"client suivant : (.+?) \(([^)\s]+@[^)\s]+)\)",
                           body)
        if client:
            total = re.search(r"Total payé\s+([\d.,]+)", body)
            num = re.search(r"Nouvelle commande : (#\d+)",
                            m.get("subject", ""))
            tel = re.search(r"<br />(\+?\d[\d ./-]{7,}\d)", body)
            task.update(
                telephone=tel.group(1) if tel else "",
                demande=f"{client.group(1)} – MonObjet "
                        f"{num.group(1) if num else ''}".strip(),
                email=client.group(2), paye="Payé",
                prix=total.group(1).replace(",", ".") if total else "")
        hooks["new_task"](task)

    def open_reply(m, on_done=None, on_dismiss=None):
        box = {}

        def _retire(e):
            _close(box["dlg"])
            on_dismiss(m)

        def _to_task(e):
            # Mail laissé ouvert : on y relit numéro, adresse… pendant
            # qu'on remplit la tâche (retour user).
            mail_to_task(m)

        # Dernier message précédent du fil (reçu ou envoyé), d'office.
        history = ft.Column([], spacing=6)

        def _thread_fill(out):
            if isinstance(out, Exception) or not out:
                return
            x = out[-1]
            history.controls = [ft.Container(ft.Column([
                ft.Row([ft.Icon(ft.Icons.SEND if x["sent"]
                                else ft.Icons.MAIL_OUTLINE,
                                color=YELLOW, size=16),
                        ft.Text(x["date"], color=YELLOW, size=12,
                                weight=ft.FontWeight.BOLD)], spacing=6),
                ft.Text(x["body"], color=WHITE, selectable=True)],
                spacing=4), padding=10, border_radius=8,
                bgcolor=ft.Colors.with_opacity(0.12, YELLOW),
                border=ft.Border.all(1.5, YELLOW))]

        _bg(lambda: hub_sync.mail("thread", addr=m.get("from", ""),
                                  subject=m.get("subject", ""),
                                  exclude=m.get("message_id", "")),
            _thread_fill)

        box["dlg"] = open_mail(
            reply=m,
            header=[*([ft.Container(ft.Column([
                ft.Text(f"• {x}", color=WHITE, selectable=True)
                for x in m["points"]], spacing=2), bgcolor=ft.Colors
                .with_opacity(0.18, BLUE), border_radius=8, padding=10)]
                if m.get("points") else []),
                    ft.Text(m.get("body", ""), color=WHITE,
                            selectable=True),
                    *([_mail_files(m)] if m.get("files_id") else []),
                    history],
            extra_actions=[
                *([_dlg_btn("Marquer comme lu", color=GREEN, on_click=_retire)]
                  if on_dismiss else []),
                *([_dlg_btn("Tâche", color=ui.ORANGE, on_click=_to_task)]
                  if "new_task" in hooks else [])],
            on_sent=(lambda: on_done(m)) if on_done else None)

    # ── Recherche dans toute la boîte (reçus + envoyés) ──────────────────
    def search_mails(e=None):
        box = {}
        results = ft.ListView(spacing=0, height=480, width=380)
        status = ft.Text("", color=LIGHT_GREY)
        # Mail ouvert à côté de la liste : on compare sans fermer.
        preview = ft.Column([], width=560, height=480,
                            scroll=ft.ScrollMode.AUTO, spacing=6)

        def _reply(m):
            _close(box["dlg"])
            open_reply(m)

        def _task(m):
            _close(box["dlg"])
            mail_to_task(m)

        def _pick(m):
            for t in results.controls:
                t.bgcolor = (ft.Colors.with_opacity(0.2, BLUE)
                             if t.data is m else None)
            preview.controls = [
                ft.Text(m["subject"] or "(sans objet)", color=WHITE,
                        size=CONSTANTS.TEXT_LG, selectable=True),
                ft.Text(f"{m['date']} · "
                        + ("À : " if m["sent"] else "De : ") + m["from"],
                        color=LIGHT_GREY, selectable=True),
                ft.Row([
                    _dlg_btn("Répondre", on_click=lambda e: _reply(m)),
                    *([_dlg_btn("Tâche", color=ui.ORANGE,
                                on_click=lambda e: _task(m))]
                      if "new_task" in hooks else [])]),
                ft.Text(m["body"], color=WHITE, selectable=True),
                *([_mail_files(m)] if m.get("files_id") else [])]
            page.update()

        def _done(out):
            if isinstance(out, Exception):
                status.value = f"Erreur : {out}"
                return
            status.value = "" if out else "Aucun mail"
            results.controls = [ft.ListTile(
                data=m,
                leading=ft.Icon(ft.Icons.SEND if m["sent"]
                                else ft.Icons.MAIL_OUTLINE, color=BLUE),
                title=ft.Text(m["name"], color=WHITE),
                subtitle=ft.Text(f"{m['date'][:10]} · {m['subject']}",
                                 color=LIGHT_GREY),
                trailing=ft.Icon(ft.Icons.ATTACH_FILE, color=LIGHT_GREY,
                                 size=16) if m.get("files_id") else None,
                on_click=lambda e, m=m: _pick(m)) for m in out]
            if out:
                _pick(out[0])

        def _go(e):
            q = field.value.strip()
            if not q:
                return
            status.value = "Recherche…"
            results.controls = []
            preview.controls = []
            page.update()
            _bg(lambda: hub_sync.mail("search", q=q), _done)

        field = _field(hint_text="Nom, adresse, objet…", autofocus=True,
                       on_submit=_go)
        box["dlg"] = _dialog(
            title=ft.Text("Rechercher un mail"), bar_color=BLUE,
            content=ft.Column([field, status, ft.Row(
                [results, ft.VerticalDivider(width=1, color=GREY), preview],
                vertical_alignment=ft.CrossAxisAlignment.START)],
                tight=True),
            actions=[_dlg_btn("Chercher", on_click=_go),
                     _dlg_btn("Fermer",
                              on_click=lambda e: _close(box["dlg"]))])
        _show(box["dlg"])

    # ── Briefing du matin : onglet de Hub, une carte par section ─────────
    accent = ui.SURFACE_ACCENT["briefing"]
    # Couleur par section, d'après son titre (Échéances en rouge…).
    # Palette froide et variée (retour user : trop de rouge/orange,
    # agressif). Le rouge reste réservé aux alertes du Pi.
    section_colors = [("chéance", CONSTANTS.COLOR_PINK), ("mail", BLUE),
                      ("tâche", ui.VIOLET), ("liste", ui.PINK),
                      ("agenda", CONSTANTS.COLOR_GREEN),
                      ("rappel", CONSTANTS.COLOR_YELLOW),
                      ("info", CONSTANTS.COLOR_BLUE_LIGHT)]

    def _card(title, color, controls, action=None):
        # Tuile Hub normale, contour fin adouci de
        # la couleur de section, titre éclairci, halo très léger.
        head = ft.Text(title, color=ui_helpers.mix(color, "#FFFFFF", 0.7),
                       size=CONSTANTS.TEXT_LG, weight=ft.FontWeight.W_600)
        if action:
            head = ft.Row([head, action],
                          alignment=ft.MainAxisAlignment.SPACE_BETWEEN)
        return ft.Container(
            ft.Column(([head] if title else []) + controls,
                      spacing=10, tight=True),
            bgcolor=ui_helpers.mix(color, hub_theme.hex_("#1a1e26"),
                                   0.14),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.5, color)),
            shadow=ft.BoxShadow(
                blur_radius=16, spread_radius=0,
                color=ft.Colors.with_opacity(0.25, color)),
            border_radius=CONSTANTS.BUTTON_RADIUS,
            padding=ft.Padding(20, 16, 20, 18),
            col={"xs": 12, "md": 6})

    def _dot(color):
        return ft.Container(width=7, height=7, border_radius=4,
                            bgcolor=color, margin=ft.Margin(0, 9, 4, 0),
                            shadow=ft.BoxShadow(blur_radius=8,
                                                color=color))

    def _bullets(body, color):
        """Puces Markdown → point coloré à halo, comme Hub mobile."""
        out, buf = [], []

        def _flush():
            if "".join(buf).strip():
                out.append(_md("\n".join(buf).strip()))
            buf.clear()
        for line in body.splitlines():
            m = re.match(r"\s*[-*+] (.*)", line)
            if m:
                _flush()
                out.append(ft.Row([_dot(color), ft.Container(
                    _md(m.group(1)), expand=True)], spacing=8,
                    vertical_alignment=ft.CrossAxisAlignment.START))
            else:
                buf.append(line)
        _flush()
        return out

    def _md(text):
        return ft.Markdown(text, selectable=True, md_style_sheet=md_style,
                           extension_set=ft.MarkdownExtensionSet.
                           GITHUB_WEB)

    def _slot(color, title, sub=None, trailing=None, on_click=None):
        """Ligne de tâche : trait coloré à gauche, tuile teintée."""
        text = ft.Column([ft.Text(title, color=WHITE, size=15)] + (
            [ft.Text(sub, color=LIGHT_GREY, size=13, selectable=True)]
            if sub else []), spacing=2, tight=True, expand=True)
        return ft.Container(
            ft.Row([ft.Container(width=3, height=36, border_radius=2,
                                 bgcolor=color), text]
                   + ([trailing] if trailing else []), spacing=10),
            bgcolor=ui_helpers.mix(color, hub_theme.hex_("#1a1e26"),
                                   0.10),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.3, color)),
            border_radius=8, padding=ft.Padding(10, 8, 10, 8),
            ink=True, on_click=on_click)

    md_style = ft.MarkdownStyleSheet(
        p_text_style=ft.TextStyle(color=ui_helpers.CINE_TEXT, size=16),
        list_bullet_text_style=ft.TextStyle(
            color=ui_helpers.CINE_TEXT_2, size=16))

    def _sections(text):
        """Découpe le Markdown du briefing sur les titres « ## »."""
        out, title, lines = [], None, []
        for line in (text or "").splitlines():
            if line.startswith("## "):
                if title or "".join(lines).strip():
                    out.append((title or "Briefing", "\n".join(lines)))
                title, lines = line[3:].strip(), []
            elif not line.startswith("# "):
                lines.append(line)
        if title or "".join(lines).strip():
            out.append((title or "Briefing", "\n".join(lines)))
        return out

    # Symbole Material (Pi) → icône Flet.
    wx_icons = {"sunny": ft.Icons.WB_SUNNY,
                "partly_cloudy_day": ft.Icons.WB_CLOUDY_OUTLINED,
                "cloud": ft.Icons.CLOUD, "foggy": ft.Icons.FOGGY,
                "rainy_light": ft.Icons.GRAIN, "rainy": ft.Icons.UMBRELLA,
                "rainy_heavy": ft.Icons.THUNDERSTORM_OUTLINED,
                "weather_mix": ft.Icons.AC_UNIT,
                "weather_snowy": ft.Icons.AC_UNIT,
                "ac_unit": ft.Icons.AC_UNIT,
                "weather_hail": ft.Icons.AC_UNIT,
                "thunderstorm": ft.Icons.THUNDERSTORM}
    wx_days = ["Lun", "Mar", "Mer", "Jeu", "Ven", "Sam", "Dim"]

    def _wx_icon(name, size):
        # Soleil jaune, nuages gris clair, pluie bleue, neige blanche.
        name = name or ""
        color = (CONSTANTS.COLOR_YELLOW if "sunny" in name
                 else CONSTANTS.COLOR_BLUE_LIGHT if "rain" in name
                 or "thunder" in name
                 else WHITE if "snow" in name or "ac_" in name
                 else LIGHT_GREY)
        return ft.Icon(wx_icons.get(name, ft.Icons.THERMOSTAT),
                       size=size, color=color)

    def _wx_stat(icon, text, color):
        return ft.Row([ft.Icon(icon, size=18, color=color),
                       ft.Text(text, color=WHITE)], spacing=6, tight=True)

    def _weather_card(wx):
        """Grosse icône + températures, détails en pastilles, et les
        trois jours suivants (retour user : carte trop vide)."""
        today = ft.Row([
            _wx_icon(wx.get("icon"), 56),
            ft.Column([
                ft.Text(f"{wx['max']}°", size=34, color=WHITE,
                        weight=ft.FontWeight.W_600),
                ft.Text(f"min {wx['min']}° · {wx['label']}",
                        color=LIGHT_GREY)], spacing=0, tight=True)],
            spacing=14, tight=True)
        stats = ft.Row([
            _wx_stat(ft.Icons.WATER_DROP, f"{wx.get('rain', '–')} %",
                     CONSTANTS.COLOR_BLUE_LIGHT),
            _wx_stat(ft.Icons.AIR, f"{wx['wind']} km/h",
                     CONSTANTS.COLOR_MINT),
            _wx_stat(ft.Icons.WB_TWILIGHT, wx.get("sunrise", "–"),
                     CONSTANTS.COLOR_YELLOW),
            _wx_stat(ft.Icons.NIGHTLIGHT_ROUND, wx.get("sunset", "–"),
                     ui.VIOLET),
            _wx_stat(ft.Icons.LIGHT_MODE, f"UV {wx.get('uv', '–')}",
                     CONSTANTS.COLOR_PINK)], wrap=True, spacing=18)
        days = []
        for n in wx.get("next", []):
            wd = datetime.date.fromisoformat(n["day"]).weekday()
            days.append(ft.Container(ft.Column([
                ft.Text(wx_days[wd], color=LIGHT_GREY, size=12),
                _wx_icon(n["icon"], 26),
                ft.Text(f"{n['max']}° {n['min']}°", color=WHITE,
                        size=12)], spacing=2, tight=True,
                horizontal_alignment=ft.CrossAxisAlignment.CENTER),
                bgcolor=ft.Colors.with_opacity(0.12, WHITE),
                border_radius=10, padding=ft.Padding(12, 6, 12, 6)))
        stats.alignment = ft.MainAxisAlignment.CENTER
        # Trois blocs sur toute la largeur (retour user : tout à gauche).
        return _card("Météo · Leuze", BLUE, [ft.ResponsiveRow([
            ft.Container(today, col={"xs": 12, "md": 3}),
            ft.Container(stats, col={"xs": 12, "md": 6},
                         alignment=ft.Alignment.CENTER),
            ft.Container(ft.Row(days, spacing=8,
                                alignment=ft.MainAxisAlignment.END),
                         col={"xs": 12, "md": 3})],
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
            run_spacing=10)])

    def _quiz_card(q):
        """Question du jour du quiz : un choix révèle réponse et anecdote."""
        yellow = CONSTANTS.COLOR_VIOLET
        result = ft.Column(spacing=4, tight=True)

        def _tint(btn, color, chosen=False):
            # Bouton Cinéma : fond sombre, bord et texte de sa couleur ;
            # choisi = teinte foncée, texte blanc et halo.
            mix = ui_helpers.mix
            btn.border = ft.Border.all(1, color)
            if chosen:
                btn.bgcolor = mix(color, "#0b1220", 0.45)
                btn.content.color = ui_helpers.CINE_TEXT
                btn.shadow = ft.BoxShadow(
                    blur_radius=18, spread_radius=0,
                    color=ft.Colors.with_opacity(0.6, color))
            else:
                btn.bgcolor = ui_helpers.CINE_BTN_BG
                btn.content.color = mix(color, "#FFFFFF", 0.55)

        def _pick(e, i):
            for j, btn in enumerate(buttons):
                btn.on_click = btn.on_hover = None
                if j == q["answer"]:
                    _tint(btn, CONSTANTS.COLOR_GREEN, True)
                elif j == i:
                    _tint(btn, CONSTANTS.COLOR_RED, True)
            ok = i == q["answer"]
            result.controls = [
                ft.Text("Bravo !" if ok else "C'était : "
                        + q["choices"][q["answer"]],
                        color=ui_helpers.CINE_TEXT,
                        weight=ft.FontWeight.W_600),
                ft.Text(q.get("explain", ""),
                        color=ui_helpers.CINE_TEXT_2)]
            page.update()

        def _hover(e):
            on = e.data in (True, "true")
            e.control.bgcolor = (ft.Colors.with_opacity(0.18, yellow) if on
                                 else ui_helpers.CINE_BTN_BG)
            e.control.update()

        buttons = []
        for i, c in enumerate(q["choices"]):
            btn = ft.Container(
                ft.Text(c, size=14, weight=ft.FontWeight.W_600,
                        text_align=ft.TextAlign.CENTER),
                padding=ft.Padding(10, 8, 10, 8),
                border_radius=CONSTANTS.BUTTON_RADIUS, ink=True,
                alignment=ft.Alignment.CENTER,
                animate=ft.Animation(150, ft.AnimationCurve.EASE_OUT),
                on_hover=_hover,
                on_click=lambda e, i=i: _pick(e, i))
            _tint(btn, yellow)
            buttons.append(btn)
        for btn in buttons:
            btn.col = {"xs": 12, "sm": 6}
        # Énoncé à gauche, réponses à droite : toute la largeur sert
        # (retour user).
        # Titre dans la colonne de gauche : réponses alignées sur le
        # bloc entier, pas décalées sous le titre (retour user).
        return _card(None, yellow, [ft.ResponsiveRow([
            ft.Column([ft.Text("Question du jour",
                               color=ui_helpers.mix(yellow, "#FFFFFF", 0.7),
                               size=CONSTANTS.TEXT_LG,
                               weight=ft.FontWeight.W_600),
                       ft.Text(q["q"], color=ui_helpers.CINE_TEXT,
                               size=CONSTANTS.TEXT_LG), result],
                      spacing=8, col={"xs": 12, "md": 7}),
            ft.ResponsiveRow(buttons, spacing=8, run_spacing=8,
                             col={"xs": 12, "md": 5})],
            spacing=16, run_spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.CENTER)])

    def _extra_cards(b):
        """Anecdotes du jour tirées des actus (onglet Actus à part)."""
        cards = []
        digest = b.get("digest") or []
        # Deux cartes côte à côte de deux anecdotes (retour user).
        half = (len(digest) + 1) // 2
        cols = [ft.Column([ft.Container(
            ft.Markdown(d["md"], extension_set=ft.
                        MarkdownExtensionSet.GITHUB_WEB),
            ink=True, border_radius=8, padding=ft.Padding(6, 4, 6, 4),
            on_click=lambda e, u=d["link"]: u and hooks.get(
                "open_news", webbrowser.open)(u))
            for d in part], spacing=4, col={"xs": 12, "md": 6})
            for part in (digest[:half], digest[half:]) if part]
        if cols:
            c = _card("Le saviez-tu ?", CONSTANTS.COLOR_MINT, [
                ft.ResponsiveRow(cols, spacing=16,
                                 vertical_alignment=ft.
                                 CrossAxisAlignment.START)])
            c.col = 12
            cards.append(c)
        return cards

    def _task_cards(refill, b):
        """Pour aujourd'hui, fichiers prêts, à prévenir : clic = fiche."""
        rows = hooks["kanban_rows"]()
        cards = []
        # Terminées, client pas encore prévenu (comme la webapp).
        waiting = [r for r in rows if r["etat"] == "Terminé"
                   and r.get("prevenu") not in ("Prévenu",
                                                "Viendra d'office")]
        green = ui.KANBAN_ETAT_COLORS["Terminé"]

        def _prevenu(row):
            hooks["set_prevenu"](row)
            row["prevenu"] = "Prévenu"
            refill(b, True)

        def _sms(row):
            sms_client(row)
            _prevenu(row)

        def _wait_line(row):
            btns = []
            if row.get("telephone"):
                btns.append(ft.IconButton(
                    ft.Icons.SMS, icon_color=green, tooltip="SMS",
                    on_click=lambda e, r=row: _sms(r)))
            if row.get("email"):
                btns.append(ft.IconButton(
                    ft.Icons.MAIL_OUTLINE, icon_color=BLUE, tooltip="Mail",
                    on_click=lambda e, r=row: notify_client(
                        r, on_sent=lambda: _prevenu(r))))
            btns.append(ft.IconButton(
                ft.Icons.DONE, icon_color=WHITE, tooltip="Prévenu",
                on_click=lambda e, r=row: _prevenu(r)))
            return _slot(green, row["demande"] or "(sans titre)",
                         row.get("telephone") or row.get("email")
                         or "Pas de contact",
                         ft.Row(btns, tight=True, spacing=0),
                         lambda e, r=row: hooks["open_task"](r))
        # Le matin : ce qui part aujourd'hui et ce qui est prêt.
        today = datetime.date.today().isoformat()
        open_ = [r for r in rows if r["etat"] != "Terminé"]
        urgent = [r for r in open_
                  if (r.get("deadline") or "9")[:10] <= today]
        ready = [r for r in open_ if r.get("projet") == "Fichiers prêts"]

        def _plain(row, color):
            return _slot(color, row["demande"] or "(sans titre)",
                         (row.get("deadline") or "")[:10] or None,
                         on_click=lambda e, r=row: hooks["open_task"](r))
        for title, color, lst in (
                ("Pour aujourd'hui", CONSTANTS.COLOR_MAGENTA, urgent),
                ("Fichiers prêts", CONSTANTS.COLOR_BLUE_DARK, ready)):
            if lst:
                cards.append(_card(f"{title} · {len(lst)}", color,
                                   [_plain(r, color) for r in lst[:8]]))
        if waiting:
            cards.append(_card(f"À prévenir · {len(waiting)}", green,
                               [_wait_line(r) for r in waiting]))
        return cards

    def _text_of(ctl):
        """Tout le texte d'un contrôle, pour estimer sa hauteur."""
        out = getattr(ctl, "value", None) or ""
        if not isinstance(out, str):
            out = ""
        for attr in ("content", "title", "subtitle"):
            sub = getattr(ctl, attr, None)
            if sub is not None and not isinstance(sub, str):
                out += " " * 60 + _text_of(sub)
        for sub in getattr(ctl, "controls", None) or []:
            out += " " * 60 + _text_of(sub)
        return out

    def _briefing_controls(b, refill):
        if isinstance(b, Exception):
            return [ft.Text(f"Pi injoignable : {b}", color=RED)]
        cards, top, extra = [], [], []
        if b["pi"]:
            cards.append(_card("Pi", RED, [ft.Text(p, color=WHITE)
                                           for p in b["pi"]]))
        wx = b.get("weather")
        if wx:
            top.append(_weather_card(wx))
        if b.get("quiz"):
            extra.append(_quiz_card(b["quiz"]))
        for title, body in _sections(b["text"]):
            if "mail" in title.lower():  # déjà dans la carte Mails
                continue
            if "tâche" in title.lower() and "kanban_rows" in hooks:
                continue  # remplacé par les cartes interactives
            color = next((c for k, c in section_colors
                          if k in title.lower()), accent)
            cards.append(_card(title, color, _bullets(body, color)))
        if "kanban_rows" in hooks:
            cards += _task_cards(refill, b)
        extra += _extra_cards(b)
        if not cards and not top and not extra:
            cards.append(_card("Briefing", accent, [ft.Text(
                "Pas encore de briefing.", color=LIGHT_GREY)]))
        # Deux colonnes empilées (maçonnerie) : pas de trou sous une carte
        # plus courte que sa voisine. Hauteur estimée sur le texte.
        cols, heights = [[], []], [0, 0]
        for c in cards:
            i = heights.index(min(heights))
            cols[i].append(c)
            heights[i] += 2 + len(_text_of(c)) / 60
        # Bande du haut pleine largeur (météo, question, saviez-tu) :
        # structure et équilibre (retour user), puis la maçonnerie.
        for c in top:
            c.col = {"xs": 12, "md": 12 // len(top)}
        ctl = [ft.ResponsiveRow(
            top, spacing=12, run_spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.START)] if top else []
        ctl += [ft.ResponsiveRow([ft.Column(
            col, spacing=12,
            horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            col={"xs": 12, "md": 6}) for col in cols],
            spacing=12, run_spacing=12,
            vertical_alignment=ft.CrossAxisAlignment.START)]
        # Détente en bas (question, saviez-tu) : le Hub sert d'abord à
        # travailler (retour user), on lit ça quand on a 5 minutes.
        if extra and b.get("quiz"):
            extra[0].col = 12   # la question, pleine largeur
        if extra:
            ctl.append(ft.ResponsiveRow(extra, spacing=12, run_spacing=12))
        if b["at"]:
            when = datetime.datetime.fromtimestamp(b["at"])
            label = when.strftime("Briefing du %d/%m à %H:%M")
            if (datetime.datetime.now() - when).total_seconds() > 12 * 3600:
                # Audit : un briefing de la veille passait pour celui du jour.
                ctl.insert(0, ft.Container(
                    ft.Text(label, size=13, color=DARK,
                            weight=ft.FontWeight.W_600),
                    bgcolor=ui.ORANGE, border_radius=6,
                    padding=ft.Padding(10, 6, 10, 6)))
            else:
                ctl.insert(0, ft.Text(label, size=11, color=LIGHT_GREY))
        return ctl

    briefing_view = ft.ListView(expand=True, spacing=10,
                                padding=ft.Padding(16, 12, 16, 16))

    def _briefing_fill(b, force=False):
        # Même briefing : on garde les tuiles, sinon la cascade d'entrée
        # est écrasée en plein vol (retour user).
        same = (b == _last.get("b") and len(briefing_view.controls) > 1)
        _last["b"] = b
        if same and not force:
            return
        if mails_panel.visible and _idle():
            _idle_fill()
        first = len(briefing_view.controls) <= 1   # « Chargement… »
        briefing_view.controls = _briefing_controls(b, _briefing_fill)
        # 1er chargement : les tuiles arrivent en cascade une fois les
        # données là. Pas de page.update() avant : la cascade cache puis
        # montre, sinon le contenu flashe une fraction de seconde.
        if first and hooks.get("shown", lambda: False)():
            try:
                items = hooks["flat"](briefing_view.controls)
                hooks["cascade"](items)
                threading.Thread(target=_reveal, args=(items,),
                                 daemon=True).start()
                return
            except Exception:   # animation seulement
                pass
        page.update()

    def _reveal(items):
        # Filet : au démarrage, la 2e mise à jour de la cascade se
        # perdait et le briefing restait invisible jusqu'à « Actualiser ».
        # Valeur légèrement différente : force l'envoi au client.
        time.sleep(1.5)
        for c in items:
            c.opacity = 0.999 if c.opacity == 1 else 1
            c.offset = ft.Offset(0, 0)
        page.update()

    def briefing_refresh(event=None):
        if not briefing_view.controls:
            briefing_view.controls = [ft.Text("Chargement…",
                                              color=LIGHT_GREY)]
        _bg(lambda: hub_sync.mail("briefing", timeout=20), _briefing_fill)

    briefing_surface = ft.Column([
        ft.Container(
            content=ft.Row([
                ui._surface_title("Briefing", "briefing"),
                ft.Container(expand=True),
                ft.IconButton(ft.Icons.REFRESH, **ui.SQUARE_BTN,
                              icon_color=accent,
                              icon_size=CONSTANTS.ICON_SM,
                              tooltip="Actualiser",
                              on_click=briefing_refresh),
            ], spacing=12),
            height=ui.TOOLBAR_H, padding=ft.Padding(12, 0, 12, 0),
            alignment=ft.Alignment(-1, 0), bgcolor=ui.BACKGROUND),
        ft.Divider(height=1, color=GREY),
        briefing_view,
    ], expand=True, spacing=0)

    # ── Client prévenu quand c'est prêt ──────────────────────────────────
    def notify_client(row, on_sent=None):
        """Mail « commande prête » ; row = ligne du Kanban de Hub."""
        mail = (row.get("email") or "").strip()
        if not mail:
            return
        p = row.get("prix")
        prix = ("\nCela fera " + f"{p:g}".replace(".", ",") + " €."
                if isinstance(p, (int, float)) and p else "")
        open_mail(to=mail, subject="Votre commande est prête",
                  text=READY.format(prix=prix),
                  text_tu=READY_TU.format(prix=prix), on_sent=on_sent)

    def sms_client(row):
        """SMS « commande prête » (appli SMS du système)."""
        phone = re.sub(r"[^\d+]", "", row.get("telephone") or "")
        if not phone:
            return
        p = row.get("prix")
        prix = ("\nCela fera " + f"{p:g}".replace(".", ",") + " €."
                if isinstance(p, (int, float)) and p else "")
        webbrowser.open(f"sms:{phone}&body="
                        + urllib.parse.quote(READY.format(prix=prix)))

    def new_mail(to_addr="", files=()):
        # Rédaction ouverte dans le bandeau : on y joint les fichiers
        # au lieu d'ouvrir un nouveau mail (retour user).
        if files and not to_addr and _cur["add"] and not _idle():
            _cur["add"](list(files))
            if not mails_panel.visible:
                mails_panel.visible = True
                hooks.get("sync_btn", lambda: None)()
                page.update()
            return
        open_mail(to=to_addr, files=files)

    hooks.update({"notify_client": notify_client,
                  "sms_client": sms_client,
                  "new_mail": new_mail,
                  "briefing_surface": briefing_surface,
                  "briefing_view": briefing_view,
                  "briefing_refresh": briefing_refresh,
                  "mails_panel": mails_panel,
                  "toggle_mails": toggle_mails})
    return hooks
