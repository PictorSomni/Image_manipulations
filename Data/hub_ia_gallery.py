# -*- coding: utf-8 -*-
"""Hub — galerie IA (images générées, ~/IA).

Section extraite de Hub.pyw (main) : build(ui) reçoit l'espace de
noms de main (ui) et renvoie les noms utilisés ailleurs dans Hub."""


from PIL import Image as PILImage
from ai_tools import _gemini_generate_image
from ai_tools import _gemini_refine_image_prompt
from ai_tools import NB3_TOOLS, nb3_tool
import base64
import CONSTANTS
import datetime
import hub_sync
import re
import difflib
import flet as ft
import io
import json
import meta_ai
import os
import threading
import time
import uuid
import shutil
import sys


def build(ui):
    BACKGROUND = ui.BACKGROUND
    BLUE = ui.BLUE
    DARK = ui.DARK
    GREEN = ui.GREEN
    GREY = ui.GREY
    RED = ui.RED
    TOOLBAR_H = ui.TOOLBAR_H
    VIOLET = ui.VIOLET
    WHITE = ui.WHITE
    YELLOW = ui.YELLOW
    _ai_attach_image = ui._ai_attach_image
    _ai_remove_image = ui._ai_remove_image
    _ai_load_history = ui._ai_load_history
    _ai_navigate_async = ui._ai_navigate_async
    _run_task = ui._run_task
    ai_attach_row = ui.ai_attach_row
    ai_copy_button = ui.ai_copy_button
    ai_image_quality_dropdown = ui.ai_image_quality_dropdown
    ai_image_size_group = ui.ai_image_size_group
    ai_input_field = ui.ai_input_field
    _open_viewer = ui._open_viewer
    ai_mic_button = ui.ai_mic_button
    ai_model_dropdown = ui.ai_model_dropdown
    ai_pending_images = ui.ai_pending_images
    ai_progress_bar = ui.ai_progress_bar
    ai_send_button = ui.ai_send_button
    ai_speaker_button = ui.ai_speaker_button
    ai_status_text = ui.ai_status_text
    ai_stop_button = ui.ai_stop_button
    ai_to_notepad_button = ui.ai_to_notepad_button
    ai_vasy_button = ui.ai_vasy_button
    page = ui.page
    state = ui.state
    _launch_tool = ui.late__launch_tool
    _log_to_terminal = ui.late__log_to_terminal
    # ─── Galerie IA : N images par demande, sélection → Retouche photo ───
    # Remplace le fil de discussion (retour user : la conversation passe
    # par Claude, l'onglet ne sert plus qu'à générer/retoucher des images).
    ai_gallery = ft.GridView(expand=True, max_extent=280, spacing=8,
                             run_spacing=8, child_aspect_ratio=1.0)
    ai_gal_selected = set()
    ai_count_dropdown = ft.Dropdown(
        value="1", options=[ft.dropdown.Option(str(n), f"×{n}")
                            for n in (1, 2, 3, 4)],
        tooltip="Nombre d'images par demande",
        text_size=CONSTANTS.TEXT_SM, dense=True, color=WHITE, bgcolor=DARK,
        border=CONSTANTS.input_border(GREY),
        content_padding=ft.Padding.symmetric(horizontal=6, vertical=0),
        width=70)

    ai_aspect_dropdown = ft.Dropdown(
        value="Auto", options=[ft.dropdown.Option(v, t) for v, t in (
            ("Auto", "Auto"), ("1:1", "Carré"), ("2:3", "Portrait"),
            ("3:2", "Paysage"))],
        tooltip="Format (Auto = celui de la photo jointe, sinon carré)",
        text_size=CONSTANTS.TEXT_SM, dense=True, color=WHITE, bgcolor=DARK,
        border=CONSTANTS.input_border(GREY),
        content_padding=ft.Padding.symmetric(horizontal=6, vertical=0),
        width=120)

    # Demande d'origine + demande affinée de chaque image générée, pour
    # les retrouver (survol d'une tuile, bouton « Reprendre »).
    _AI_PROMPTS_FILE = CONSTANTS.state_file(".ai_prompts.json")

    def _ai_prompts_load():
        try:
            with open(_AI_PROMPTS_FILE, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}
    ai_prompts = _ai_prompts_load()

    _prompts_lock = threading.Lock()

    def _ai_prompts_save(path, asked, refined):
        # Plusieurs images finissent en même temps, et la webapp écrit
        # le même fichier : verrou, relecture-fusion, écriture atomique.
        with _prompts_lock:
            ai_prompts.update(_ai_prompts_load())
            ai_prompts[os.path.normcase(path)] = {"asked": asked,
                                                  "refined": refined}
            tmp = _AI_PROMPTS_FILE + ".tmp"
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(ai_prompts, f, ensure_ascii=False, indent=1)
                os.replace(tmp, _AI_PROMPTS_FILE)
            except OSError:
                pass

    def _ai_prompt_tooltip(path):
        info = ai_prompts.get(os.path.normcase(path))
        if not info:
            return os.path.basename(path)
        tip = f"{os.path.basename(path)}\n\nDemande : {info['asked']}"
        if info.get("refined") and info["refined"] != info["asked"]:
            tip += f"\n\nAffinée : {info['refined']}"
        return tip

    def _ai_gal_restore_prompt():
        if len(ai_gal_selected) != 1:
            return
        info = ai_prompts.get(os.path.normcase(next(iter(ai_gal_selected))))
        if info:
            if image_mode["i"] is None:
                _image_pick(0)  # Générer : champ actif pour la modifier
            ai_input_field.value = info["asked"]
            ai_input_field.update()
            _log_to_terminal(f"↩ Demande : {info['asked']}", BLUE)
            if info.get("refined") and info["refined"] != info["asked"]:
                _log_to_terminal(f"✍️ Affinée : {info['refined']}", BLUE)

    def _ai_gal_sync_buttons():
        for b in (ai_retouch_button, ai_delete_button,
                  ai_infinity_button):
            b.disabled = not ai_gal_selected
        ai_copy_folder_button.disabled = not (ai_gal_selected
                                              and state["folder"])
        ai_prompt_button.disabled = ai_copy_prompt_button.disabled = not (
            len(ai_gal_selected) == 1 and os.path.normcase(
                next(iter(ai_gal_selected))) in ai_prompts)
        page.update(ai_retouch_button, ai_delete_button,
                    ai_prompt_button, ai_copy_prompt_button,
                    ai_copy_folder_button, ai_infinity_button)

    ai_gal_checks = {}
    ai_gal_anchor = {"path": None}

    def _ai_gal_show(paths):
        for p in paths:
            on = p in ai_gal_selected
            for t in ai_gallery.controls:
                if t.data == p:
                    t.border = ft.Border.all(3, BLUE if on else DARK)
            if p in ai_gal_checks:
                ai_gal_checks[p].value = on
        page.update(ai_gallery)
        _ai_gal_sync_buttons()
        # Cochée = jointe (visible au-dessus du champ, avec celles venues
        # de Fichiers) ; décochée = retirée.
        for p in paths:
            entry = next((e for e in ai_pending_images if e["path"] == p),
                         None)
            if p in ai_gal_selected and not entry:
                _ai_attach_image(p)
            elif p not in ai_gal_selected and entry:
                _ai_remove_image(entry)

    def _ai_gal_toggle(path, on):
        if on:
            ai_gal_selected.add(path)
        else:
            ai_gal_selected.discard(path)
        ai_gal_anchor["path"] = path
        _ai_gal_show([path])

    def _ai_gal_range(path):
        """Clic droit sur la case : toute la série depuis la dernière."""
        order = [t.data for t in ai_gallery.controls]
        anchor = ai_gal_anchor["path"]
        if anchor not in order:
            _ai_gal_toggle(path, True)
            return
        i, j = sorted((order.index(anchor), order.index(path)))
        ai_gal_selected.update(order[i:j + 1])
        ai_gal_anchor["path"] = path
        _ai_gal_show(order[i:j + 1])

    def _ai_gal_delete(event=None):
        """Corbeille du système (send2trash), sinon dossier « _Supprimés »
        à côté de l'image — jamais d'effacement définitif."""
        for p in list(ai_gal_selected):
            try:
                try:
                    from send2trash import send2trash
                    send2trash(p)
                except ImportError:
                    bin_dir = os.path.join(os.path.dirname(p), "_Supprimés")
                    os.makedirs(bin_dir, exist_ok=True)
                    shutil.move(p, os.path.join(bin_dir,
                                                os.path.basename(p)))
            except Exception as exc:
                _log_to_terminal(f"[ERREUR] Suppression {p} : {exc}", RED)
                continue
            ai_gallery.controls = [t for t in ai_gallery.controls
                                   if t.data != p]
            # Supprimée = plus jointe à la prochaine demande (retour user).
            entry = next((e for e in ai_pending_images if e["path"] == p),
                         None)
            if entry:
                _ai_remove_image(entry)
        ai_gal_selected.clear()
        page.update(ai_gallery)
        _ai_gal_sync_buttons()

    def _ai_gal_copy(event=None):
        folder = state["folder"]
        if not folder:
            return
        for p in sorted(ai_gal_selected):
            try:
                shutil.copy2(p, os.path.join(folder, os.path.basename(p)))
            except OSError as exc:
                _log_to_terminal(f"[ERREUR] Copie {p} : {exc}", RED)
        _log_to_terminal(f"📋 {len(ai_gal_selected)} image(s) copiée(s) "
                         f"dans {folder}", GREEN)
        _ai_gal_clear_selection()
        _run_task(_ai_navigate_async, folder)

    def _ai_gal_clear_selection():
        old = list(ai_gal_selected)
        ai_gal_selected.clear()
        _ai_gal_show(old)

    def _ai_gal_add(path):
        check = ft.Checkbox(
            value=False, active_color=BLUE,
            scale=CONSTANTS.HUB_TILE_CHECKBOX_SCALE,
            on_change=lambda e, p=path: _ai_gal_toggle(
                p, e.control.value))
        ai_gal_checks[path] = check
        tile = ft.Container(
            ft.Stack([
                ft.Container(ft.Image(src=path, fit=ft.BoxFit.CONTAIN),
                             alignment=ft.Alignment(0, 0),
                             left=0, top=0, right=0, bottom=0),
                ft.GestureDetector(
                    content=check, left=2, top=2,
                    on_secondary_tap_up=lambda e, p=path: _ai_gal_range(p)),
            ], expand=True),
            border=ft.Border.all(3, DARK), border_radius=6, bgcolor=DARK,
            tooltip=_ai_prompt_tooltip(path), data=path)
        tile.on_click = lambda e, p=path: _open_viewer(
            p, [t.data for t in ai_gallery.controls],
            sel=(lambda q: q in ai_gal_selected, _ai_gal_toggle))
        ai_gallery.controls.insert(0, tile)
        if state["surface"] == "ia":
            page.update(ai_gallery)

    _AI_DIR = os.path.join(os.path.expanduser("~"), "IA")
    try:
        _ai_old = sorted(
            (os.path.join(_AI_DIR, f) for f in os.listdir(_AI_DIR)
             if f.lower().endswith((".png", ".jpg", ".jpeg", ".webp",
                                     ".svg"))),
            key=os.path.getmtime)[-60:]
    except OSError:
        _ai_old = []
    for _p in _ai_old:
        _ai_gal_add(_p)

    def _ai_generate(prompt, refine=True):
        """Lance N générations (ou retouches de la 1re image jointe) en
        parallèle ; chaque résultat arrive dans la galerie."""
        n = int(ai_count_dropdown.value or 1)
        # Toutes les pièces jointes, à la taille du bouton 1024/REEL
        # (b64 préparé au moment de joindre).
        src_bytes = [base64.b64decode(e["b64"]) for e in ai_pending_images]
        src_path = (ai_pending_images[0]["path"] if ai_pending_images
                    else None)
        aspect = "1:1"
        try:  # une source SVG n'a pas de taille lisible par PIL
            with PILImage.open(io.BytesIO(src_bytes[0])) as im:
                aspect = f"{im.width}:{im.height}"  # ramené au plus proche
        except (IndexError, OSError):
            pass
        if ai_aspect_dropdown.value != "Auto":
            aspect = ai_aspect_dropdown.value
        use_muse = (ai_model_dropdown.value or "").startswith("muse")
        gen = meta_ai.generate_image if use_muse else _gemini_generate_image
        model = (meta_ai.IMAGE_MODEL if use_muse
                 else "gemini-nano-banana-3")
        # Dossier IA à part (comme l'app mobile) : les ratés ne polluent
        # plus le dossier ouvert ; « Copier dans le dossier » au besoin.
        dest = _AI_DIR
        os.makedirs(dest, exist_ok=True)
        stamp = (f"{datetime.datetime.now():%Y%m%d_%H%M%S}_"
                 f"{uuid.uuid4().hex[:4]}")
        kind = "edited" if src_bytes else "generated"
        pending = {"n": n}
        asked = prompt

        def _one(i):
            t0 = time.time()  # traces : où ça bloque (retour user)
            _log_to_terminal(f"→ Image {i + 1} envoyée à {model}", BLUE)
            try:
                text, img = gen(prompt, input_image_bytes=src_bytes,
                                aspect_ratio=aspect,
                                resolution=ai_image_quality_dropdown.value
                                or "1K", model=model)
            except Exception as exc:
                text, img = str(exc), None
            _log_to_terminal(f"← Image {i + 1} : réponse en "
                             f"{time.time() - t0:.0f} s", BLUE)
            try:
                if img:
                    path = os.path.join(dest, f"{kind}_{stamp}_{i + 1}.png")
                    with open(path, "wb") as f:
                        f.write(img)
                    _ai_prompts_save(path, asked, prompt)
                    _ai_gal_add(path)
                else:
                    _log_to_terminal(f"[ERREUR] Image {i + 1} : {text}",
                                     RED)
                    ai_status_text.value = f"Échec : {text[:150]}"
                    page.update(ai_status_text)
            except Exception as exc:
                _log_to_terminal(f"[ERREUR] Image {i + 1} : {exc}", RED)
            with _prompts_lock:
                pending["n"] -= 1
                last = pending["n"] == 0
            if last:
                ai_progress_bar.visible = False
                if not ai_status_text.value.startswith("Échec"):
                    ai_status_text.value = ""
                page.update(ai_progress_bar, ai_status_text)

        def _start():
            try:
                _start_inner()
            except Exception as exc:
                _log_to_terminal(f"[ERREUR] IA : {exc!r}", RED)
                ai_progress_bar.visible = False
                page.update(ai_progress_bar)

        def _start_inner():
            nonlocal prompt
            # Affinage du texte (retour user : sa demande brute est
            # rarement assez précise) — une fois pour les N images.
            # Modes préréglés : prompt déjà écrit, pas d'affinage.
            if refine and not use_muse and ai_refine_switch.value:
                ai_status_text.value = "✍️ Affinage de la demande…"
                page.update(ai_status_text)
                try:
                    prompt = _gemini_refine_image_prompt(
                        intent_prompt=prompt, user_request=prompt,
                        mode="edit_image" if src_bytes else "generate_image",
                        source_filename=os.path.basename(src_path or ""),
                        model=CONSTANTS.AI_IMAGE_REFINER_MODEL)
                except Exception:
                    pass
                _log_to_terminal(f"✍️ Demande affinée : {prompt}", BLUE)
            ai_status_text.value = (f"🎨 {n} image(s) en cours"
                                    + (f" depuis {os.path.basename(src_path)}"
                                       if src_path else "") + "…")
            page.update(ai_status_text)
            for i in range(n):
                threading.Thread(target=_one, args=(i,),
                                 daemon=True).start()

        ai_progress_bar.visible = True
        page.update(ai_progress_bar)
        threading.Thread(target=_start, daemon=True).start()

    def _ai_open_retouch(event=None):
        if not ai_gal_selected:
            return
        folders = {os.path.dirname(p) for p in ai_gal_selected}
        folder = folders.pop()  # ponytail: même dossier (1 génération)
        _launch_tool("Retouche photo.pyw", extra_env={
            "FOLDER_PATH": folder,
            "SELECTED_FILES": "|".join(os.path.basename(p)
                                       for p in ai_gal_selected
                                       if os.path.dirname(p) == folder)})

    def _side_btn(label, icon, color, on_click, disabled=True):
        return ft.Button(
            label, icon=icon, icon_color=color, disabled=disabled,
            on_click=on_click, width=190, height=CONSTANTS.HUB_TOOLBAR_H,
            style=ft.ButtonStyle(
                bgcolor=GREY, color=WHITE, alignment=ft.Alignment(-1, 0),
                shape=ft.RoundedRectangleBorder(
                    radius=CONSTANTS.BUTTON_RADIUS)))

    ai_retouch_button = _side_btn("Retouche photo", ft.Icons.TUNE, YELLOW,
                                  _ai_open_retouch)
    ai_copy_folder_button = _side_btn(
        "Copier au dossier", ft.Icons.DRIVE_FILE_MOVE_OUTLINE, GREEN,
        _ai_gal_copy)
    async def _ai_gal_copy_prompt(event):
        if len(ai_gal_selected) != 1:
            return
        info = ai_prompts.get(os.path.normcase(next(iter(ai_gal_selected))))
        if info:
            await ft.Clipboard().set(info.get("refined") or info["asked"])
            ai_status_text.value = "✓ Demande affinée copiée"
            page.update()

    ai_copy_prompt_button = _side_btn(
        "Copier la demande", ft.Icons.CONTENT_COPY, BLUE,
        _ai_gal_copy_prompt)
    ai_prompt_button = _side_btn(
        "Reprendre la demande", ft.Icons.HISTORY, BLUE,
        lambda e: _ai_gal_restore_prompt())
    # Affinage de la demande par Gemini avant génération (retour user :
    # désactivable pour envoyer le texte tel quel).
    ai_refine_switch = ft.Switch(
        label="Affiner", value=True, active_color=YELLOW,
        label_text_style=ft.TextStyle(size=CONSTANTS.TEXT_SM, color=WHITE),
        tooltip="Affiner la demande avant de générer")
    def _ai_gal_affinity(event=None):
        prog = next((p for p in ui._load_open_with_programs()
                     if "affinity" in p["label"].lower()), None)
        if prog is None:
            _log_to_terminal("Affinity n'est pas dans « Ouvrir avec »",
                             YELLOW)
            return
        if ai_gal_selected:
            ui._open_files_with(prog, sorted(ai_gal_selected))

    ai_infinity_button = _side_btn("Ouvrir dans Affinity",
                                   ft.Icons.OPEN_IN_NEW, BLUE,
                                   _ai_gal_affinity)
    ai_delete_button = _side_btn("Supprimer", ft.Icons.DELETE_OUTLINE, RED,
                                 _ai_gal_delete)

    def _nb3_run(kind):
        paths = sorted(ai_gal_selected)
        if not paths:
            _log_to_terminal("Coche d'abord une image dans la galerie",
                             YELLOW)
            return
        label = NB3_TOOLS[kind][0]

        def _work():
            for src in paths:
                _log_to_terminal(f"→ NB3 {label} : "
                                 f"{os.path.basename(src)}", BLUE)
                try:
                    with open(src, "rb") as f:
                        results = nb3_tool(kind, f.read())
                except Exception as exc:
                    _log_to_terminal(f"[ERREUR] NB3 {label} : {exc}", RED)
                    continue
                base = os.path.splitext(os.path.basename(src))[0]
                for i, (data, ext) in enumerate(results):
                    out = os.path.join(_AI_DIR, f"{base}_{kind}_{i}{ext}")
                    with open(out, "wb") as f:
                        f.write(data)
                    _ai_gal_add(out)
                _log_to_terminal(f"✓ NB3 {label} : {len(results)} "
                                 f"fichier(s)", GREEN)
        threading.Thread(target=_work, daemon=True).start()

    # Outils NB3 regroupés dans un menu (règle maison : actions dans ⋮).
    ai_nb3_button = ft.PopupMenuButton(
        content=ft.Container(
            ft.Row([ft.Icon(ft.Icons.AUTO_FIX_HIGH, color=VIOLET, size=18),
                    ft.Text("Nano Banana 3", color=WHITE)], spacing=8),
            width=190, height=CONSTANTS.HUB_TOOLBAR_H, bgcolor=GREY,
            padding=ft.Padding(16, 0, 8, 0),
            border_radius=CONSTANTS.BUTTON_RADIUS),
        items=[ft.PopupMenuItem(content=ft.Text(v[0]),
                                on_click=lambda e, k=k: _nb3_run(k))
               for k, v in NB3_TOOLS.items()])

    # ── Claude (sur le Pi, via hub_sync) : réponses texte et relecture.
    # Sous-fenêtre à droite, avec son propre champ de saisie.
    claude_md = ft.Markdown(
        "", selectable=True,
        extension_set=ft.MarkdownExtensionSet.GITHUB_FLAVORED)
    claude_diff = ft.Text(selectable=True, size=CONSTANTS.TEXT_SM + 2,
                          color=WHITE, visible=False)
    claude_last = {"text": "", "source": ""}
    # Taille réglée par le curseur de la barre d'état (_apply_font_size).
    claude_md.md_style_sheet = ft.MarkdownStyleSheet(
        p_text_style=ft.TextStyle(size=state["font_size"] + 3,
                                  color=WHITE))
    claude_diff.size = state["font_size"] + 3
    ui.ai_text_refs.extend([(claude_md, 3), (claude_diff, 3)])

    def _diff_spans(old, new):
        """Texte corrigé, mots changés surlignés."""
        a, b = re.split(r"(\s+)", old), re.split(r"(\s+)", new)
        spans = []
        for tag, _i1, _i2, j1, j2 in difflib.SequenceMatcher(
                None, a, b, autojunk=False).get_opcodes():
            chunk = "".join(b[j1:j2])
            if chunk:
                spans.append(ft.TextSpan(chunk, ft.TextStyle(
                    bgcolor=ft.Colors.with_opacity(0.35, GREEN),
                    weight=ft.FontWeight.W_600)
                    if tag != "equal" else None))
        return spans

    claude_progress = ft.ProgressBar(color=GREEN, visible=False)
    claude_status = ft.Text("", size=CONSTANTS.TEXT_SM,
                            color=CONSTANTS.COLOR_LIGHT_GREY,
                            weight=ft.FontWeight.W_600)

    def _claude_ask(text, mode="free"):
        prompt = hub_sync.claude_prompt(text, mode)
        proofread = mode == "proof"
        claude_md.value = ""
        claude_diff.visible = False
        claude_copy.disabled = True
        claude_progress.visible = True
        claude_status.value = ("Relecture…" if proofread
                                else "Claude réfléchit…")
        page.update()

        def _work():
            try:
                answer = hub_sync.ask_claude(
                    prompt, skill=hub_sync.mode_skill(mode))
                answer = answer.replace("<<<", "").replace(">>>", "")
                answer = answer.strip()
                claude_last.update(text=answer, source=text)
                if proofread and answer.strip() == text.strip():
                    claude_md.value = "✓ Rien à corriger"
                elif proofread:
                    claude_diff.spans = _diff_spans(text, answer)
                    claude_diff.visible = True
                else:
                    claude_md.value = answer
                claude_copy.disabled = False
                claude_status.value = ""
            except Exception as exc:
                claude_status.value = f"Claude : {exc}"
            claude_progress.visible = False
            # run_task exige une coroutine : avec page.update tout court,
            # l'échec était avalé et le résultat n'apparaissait qu'au
            # prochain clic (retour user).
            _run_task(_refresh)
        threading.Thread(target=_work, daemon=True).start()

    async def _refresh():
        page.update()

    async def _claude_copy(event):
        text = claude_last["text"]
        if sys.platform == "win32":  # sinon paragraphes collés (Outlook…)
            text = text.replace("\r\n", "\n").replace("\n", "\r\n")
        await ft.Clipboard().set(text)
        claude_status.value = "✓ Copié"
        page.update()

    def _claude_send(event):
        text = (claude_input.value or "").strip()
        if text:
            claude_input.value = ""
            _claude_ask(text, claude_presets[claude_mode["i"]][2])

    claude_input = ft.TextField(
        hint_text="Choisis un mode à gauche",
        disabled=True,
        border=CONSTANTS.input_border(GREEN), multiline=True,
        max_lines=6, shift_enter=True, on_submit=_claude_send,
        text_style=ft.TextStyle(size=CONSTANTS.TERMINAL_FONT_SIZE + 2),
        dense=True, expand=True, color=WHITE, bgcolor=DARK)

    claude_copy = ft.IconButton(ft.Icons.COPY, icon_color=BLUE,
                                disabled=True, tooltip="Copier la réponse",
                                on_click=_claude_copy)
    # Mode choisi d'abord (bouton allumé), puis texte + Entrée.
    _mode_icons = [ft.Icons.CHAT_OUTLINED, ft.Icons.SPELLCHECK,
                   ft.Icons.AUTO_FIX_HIGH, ft.Icons.SHORT_TEXT,
                   ft.Icons.REPLY, ft.Icons.CAMPAIGN, ft.Icons.TRANSLATE,
                   ft.Icons.TRANSLATE]
    claude_presets = [(label, icon, mode, hint) for (label, mode, hint), icon
                      in zip(hub_sync.CLAUDE_MODES, _mode_icons)]
    claude_mode = {"i": None}

    def _mode_style(selected, color=GREEN):
        return ft.ButtonStyle(
            bgcolor=(ft.Colors.with_opacity(0.3, color) if selected
                     else GREY),
            color=WHITE, alignment=ft.Alignment(-1, 0),
            shape=ft.RoundedRectangleBorder(
                radius=CONSTANTS.BUTTON_RADIUS))

    def _claude_pick(index):
        claude_mode["i"] = index
        for k, b in enumerate(claude_mode_buttons):
            b.style = _mode_style(k == index)
        claude_input.hint_text = claude_presets[index][3]
        claude_input.disabled = claude_send_button.disabled = False
        claude_send_button.icon_color = GREEN
        page.update()
        page.run_task(claude_input.focus)

    claude_send_button = ft.IconButton(
        ft.Icons.SEND, icon_color=GREY, disabled=True,
        tooltip="Envoyer à Claude", on_click=_claude_send)
    claude_mode_buttons = [
        _side_btn(label, icon, GREEN,
                  lambda e, k=k: _claude_pick(k), disabled=False)
        for k, (label, icon, _m, _h) in enumerate(claude_presets)]
    for _k, _b in enumerate(claude_mode_buttons):
        _b.style = _mode_style(False)
    # ft.Button n'a pas d'offset : cadres pour la cascade.
    claude_wraps = [ft.Container(b) for b in claude_mode_buttons]
    claude_side = ft.Column(claude_wraps, spacing=6,
                            scroll=ft.ScrollMode.AUTO)
    # Images : même principe, le mode d'abord. Les modes « préréglés »
    # travaillent sur l'image jointe ; le texte tapé précise la demande.
    image_presets = [
        ("Générer", ft.Icons.BRUSH,
         "Crée une nouvelle image. Si une image est jointe, sers-t'en "
         "seulement comme référence (style, sujet, raccord) sans la "
         "modifier.", False, "Décris l'image à générer…"),
        ("Modifier", ft.Icons.EDIT,
         "Modifie l'image jointe selon la demande, en gardant tout le "
         "reste identique.", True,
         "Décris la modification de l'image jointe…"),
        ("Restaurer", ft.Icons.HEALING,
         "Restaure cette photo ancienne : retire rayures, taches et "
         "poussières, corrige la décoloration, garde les visages fidèles "
         "et l'aspect d'origine.", True, "Précisions éventuelles…"),
        ("Coloriser", ft.Icons.PALETTE,
         "Colorise cette photo noir et blanc de façon naturelle et "
         "réaliste, visages fidèles.", True, "Précisions éventuelles…"),
        ("Améliorer", ft.Icons.AUTO_AWESOME,
         "Remets cette photo dans son meilleur état : supprime tout flou "
         "de bougé ou de mise au point, reconstruis des détails, textures "
         "et contours nets, débruite, retire les artefacts de compression, "
         "corrige exposition, ombres bouchées, hautes lumières cramées, "
         "balance des blancs et couleurs. Résultat net, propre et naturel, "
         "comme pris avec un bon appareil ; même sujet, même identité, "
         "même cadrage.", True,
         "Précisions éventuelles…"),
    ]
    image_mode = {"i": None}

    def _image_pick(index):
        image_mode["i"] = index
        for k, b in enumerate(image_mode_buttons):
            b.style = _mode_style(k == index, BLUE)
        ai_input_field.hint_text = image_presets[index][4]
        ai_input_field.disabled = ai_send_button.disabled = False
        ai_send_button.icon_color = BLUE
        page.update()
        # Modes préréglés avec image cochée : un appui suffit (retour user).
        if index >= 2 and ai_pending_images:
            _image_submit()
            return
        page.run_task(ai_input_field.focus)

    def _image_submit(event=None):
        if image_mode["i"] is None:
            return
        _label, _icon, preset, needs_img, _hint = image_presets[
            image_mode["i"]]
        text = (ai_input_field.value or "").strip()
        if needs_img and not ai_pending_images:
            ai_status_text.value = "Coche d'abord une image"
            page.update()
            return
        if not text and image_mode["i"] < 2:
            return  # Générer / Modifier : la demande est obligatoire
        prompt = " ".join(x for x in (preset, text) if x)
        if not prompt:
            return
        ai_input_field.value = ""
        page.update()
        _ai_generate(prompt, refine=image_mode["i"] < 2)
        _ai_gal_clear_selection()  # pièces jointes parties avec la demande
        ai_pending_images.clear()  # prêt pour la capture suivante
        ui._ai_refresh_attach_row()

    image_mode_buttons = [
        _side_btn(label, icon, BLUE, lambda e, k=k: _image_pick(k),
                  disabled=False)
        for k, (label, icon, *_r) in enumerate(image_presets)]
    for _b in image_mode_buttons:
        _b.style = _mode_style(False, BLUE)
    image_wraps = [ft.Container(b) for b in image_mode_buttons]
    ai_input_field.on_submit = _image_submit
    ai_send_button.on_click = _image_submit
    ai_input_field.hint_text = "Choisis un mode à gauche"
    ai_input_field.disabled = ai_send_button.disabled = True
    ai_send_button.icon_color = GREY
    tool_wraps = [ft.Container(b) for b in (
        ai_retouch_button, ai_nb3_button, ai_copy_folder_button,
        ai_prompt_button, ai_copy_prompt_button, ai_infinity_button,
        ai_delete_button)]
    image_side = ft.Column(
        [*image_wraps,
         ft.Container(ft.Divider(height=1, color=GREY), width=190,
                      padding=ft.Padding(0, 6, 0, 6)),
         *tool_wraps],
        spacing=6, scroll=ft.ScrollMode.AUTO)

    def _bar(*controls):
        return ft.Container(
            ft.Row(list(controls), spacing=8),
            height=TOOLBAR_H, padding=ft.Padding(12, 0, 12, 0),
            bgcolor=BACKGROUND)

    def _pane(bar, side, body, progress, input_row, status):
        return ft.Column([
            bar,
            ft.Row([ft.Container(side, padding=ft.Padding(10, 10, 0, 0)),
                    ft.Container(body, expand=True, bgcolor=DARK,
                                 border_radius=CONSTANTS.BUTTON_RADIUS,
                                 padding=12, margin=10)],
                   expand=True, spacing=0,
                   vertical_alignment=ft.CrossAxisAlignment.STRETCH),
            progress,
            ft.Container(input_row, padding=ft.Padding(10, 4, 10, 4)),
            ft.Container(status, padding=ft.Padding(10, 0, 10, 6),
                         height=24),
        ], expand=True, spacing=0)

    claude_view = _pane(
        _bar(ft.Icon(ft.Icons.AUTO_AWESOME, color=GREEN, size=18),
             ft.Text("Texte", size=CONSTANTS.TEXT_SM + 3, color=GREEN,
                     weight=ft.FontWeight.W_700, expand=True),
             claude_copy),
        claude_side,
        ft.Column([claude_md, claude_diff], scroll=ft.ScrollMode.AUTO,
                  expand=True),
        claude_progress,
        ft.Row([claude_input,
                claude_send_button], spacing=4),
        claude_status)

    # Gemini | Muse : le menu reste la source de vérité, masqué.
    _seg_models = [m for m in CONSTANTS.AI_DROPDOWN_MODELS
                   if m.startswith("gemini")]  # Muse masqué
    _seg_texts = [ft.Text(m.split("-")[0].capitalize(), size=12)
                  for m in _seg_models]

    def _on_model_seg(event):
        ai_model_dropdown.value = _seg_models[model_seg.selected_index]
        ai_model_dropdown.on_select(event)

    # Un seul modèle : pas de sélecteur du tout. Flet valide « au moins 2
    # segments » même masqué et la 1re ouverture de l'onglet IA échouait
    # (retour user : il fallait passer par un autre onglet).
    model_seg = ft.CupertinoSlidingSegmentedButton(
        selected_index=(_seg_models.index(ai_model_dropdown.value)
                        if ai_model_dropdown.value in _seg_models else 0),
        controls=_seg_texts, thumb_color=BLUE, width=180,
        on_change=_on_model_seg) if len(_seg_models) > 1 else ft.Container()
    ai_model_dropdown.visible = False
    if (ai_model_dropdown.value or "").startswith("muse"):
        ai_model_dropdown.value = _seg_models[0]

    # Réglages sur une 2e ligne (retour user : en demi-écran ils passaient
    # sous la colonne Texte).
    image_settings = ft.Container(ft.Row(
        [ai_image_quality_dropdown, ai_image_size_group, ai_aspect_dropdown,
         ai_count_dropdown, ai_refine_switch], spacing=8, wrap=True,
        run_spacing=6), padding=ft.Padding(12, 0, 12, 4),
        bgcolor=BACKGROUND)
    image_view = _pane(
        _bar(ft.Icon(ft.Icons.IMAGE_OUTLINED, color=BLUE, size=18),
             ft.Text("Image", size=CONSTANTS.TEXT_SM + 3, color=BLUE,
                     weight=ft.FontWeight.W_700),
             ft.Container(width=8), model_seg),
        image_side,
        ai_gallery,
        ai_progress_bar,
        # Pièces jointes juste au-dessus du champ, alignées avec lui.
        ft.Column([ai_attach_row,
                   ft.Row([ai_input_field, ai_vasy_button, ai_mic_button,
                           ai_send_button, ai_stop_button], spacing=4)],
                  spacing=6),
        ai_status_text)

    image_view.controls.insert(1, image_settings)
    # Même hauteur d'en-tête des deux côtés (retour user).
    claude_view.controls.insert(1, ft.Container(
        height=CONSTANTS.HUB_TOOLBAR_H + 12, bgcolor=BACKGROUND))
    # 2e ligne de réglages sur toute la largeur, comme la barre.
    image_view.horizontal_alignment = ft.CrossAxisAlignment.STRETCH
    ia_surface = ft.Row([
        image_view,
        ft.VerticalDivider(width=24, thickness=2, color=GREY),
        claude_view,
    ], expand=True, spacing=0,
        vertical_alignment=ft.CrossAxisAlignment.STRETCH)
    for _b in (ai_speaker_button, ai_copy_button, ai_to_notepad_button,
               ai_vasy_button, ai_mic_button):
        _b.visible = False  # ponytail: masqués, pas supprimés (code lié)
    _ai_load_history()

    return {
        "_ai_generate": _ai_generate,
        "ia_surface": ia_surface,
        # Cascade : boutons image un par un, puis texte (retour user).
        "ia_cascade": lambda: [*image_wraps, *tool_wraps,
                               *claude_wraps],
    }
