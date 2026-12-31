# -*- coding: utf-8 -*-
"""
Parler à LA session Claude Code du Pi (tmux « claude ») depuis le
téléphone, comme « Parler à Claude » dans Hub — avec tous ses accès.

Pour Charles seul, triple verrou :
  - écoute sur l'adresse Tailscale du Pi uniquement (port 8551), donc
    jamais via le Funnel ni le tunnel public de la webapp ;
  - l'appareil appelant doit appartenir au compte Tailscale du Pi
    (tailscale whois) ;
  - code PIN (~/.claude_web_pin, une ligne) une fois par appareil, qui
    reste connecté 30 jours (sessions gardées dans ~/.claude_web_sessions,
    vider ce fichier déconnecte tout).
"""


import datetime
import glob
import hmac
import json
import mimetypes
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import push

sys.path.insert(0, os.path.join(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))), "Quiz"))
import quiz  # noqa: E402  ponytail: quiz servi sous /quiz/ (ex-:8560)

HERE = os.path.dirname(os.path.abspath(__file__))
INBOX = os.path.expanduser("~/hub_inbox")
# Fichiers que Claude dépose pour l'iPhone/iPad (Outils › Fichiers).
# Onglet Fichiers : tout ~/partage ; « l » (liens publics) caché.
OUTBOX = os.path.expanduser("~/partage")
# Liens de partage : ~/partage/l/<jeton>/<nom>, servi en public par
# file-share (Funnel :8443). Sans expiration : retiré à la main.
SHARES = os.path.expanduser("~/.pictor_shares.json")
# Escape game du réveillon (voir _jeu), hors dépôt.
JEU = os.path.expanduser("~/jeu")
# Tâches + agenda perso (PictorSomni uniquement, jamais hub_sync).
PERSO = os.path.expanduser("~/.pictor_perso.json")
# Position demandée par Claude (Pi/pictor_ou.py), en mémoire vive.
OU = f"/run/user/{os.getuid()}/pictor_ou" if hasattr(os, "getuid") else ""


def _perso():
    try:
        with open(PERSO, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"tasks": [], "events": []}


def _brief():
    """Briefing : météo, mails perso à regarder (4 jours). Rien de la
    boutique : elle a son briefing dans Hub."""
    from __main__ import load_weather  # ponytail: lancé par mobile.py
    import hub_sync
    home, now = os.path.expanduser("~"), datetime.date.today()
    out = {"mails": [], "weather": None, "pi": []}
    for key, call in (("weather", load_weather),
                      ("pi", hub_sync.pi_problems)):
        try:
            out[key] = call()
        except Exception as exc:
            print(f"[Claude web] briefing, {key} : {exc}", flush=True)
    try:
        with open(os.path.join(home, "gmail_important.md"),
                  encoding="utf-8") as f:
            blocks = re.split(r"(?m)^## ", f.read())[1:]
    except OSError:
        blocks = []
    days = {f"{now - datetime.timedelta(k):%d/%m}" for k in range(4)}
    for b in blocks:
        if b[:5] in days:
            out["mails"] += [
                {"t": t, "from": who, "s": "" if "impossible" in s else s}
                for t, who, s in re.findall(
                    r"(?m)^- \*\*(.+?)\*\* — (.*?)(?: <.*>)?\n  (.*)", b)]
    return out


def _perso_save(d):
    tmp = PERSO + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, PERSO)


def _occurs(e, day):
    """Récurrence : r = j(our), s(emaine), m(ois), a(nnée)."""
    import datetime as dt
    d0 = dt.date.fromisoformat(e["d"])
    if day < d0:
        return False
    return {"j": True, "s": day.weekday() == d0.weekday(),
            "q": (day - d0).days % 14 == 0,
            "m": day.day == d0.day,
            "a": (day.month, day.day) == (d0.month, d0.day)
            }.get(e.get("r"), day == d0)


def _perso_due(now):
    """Rappels échus : événement 15 min avant, tâche datée à l'heure.
    « rem » = date de la dernière occurrence rappelée (une fois chacune)."""
    import datetime as dt
    d, out = _perso(), []
    today = dt.date.fromtimestamp(now)
    for kind, lead in (("events", 900), ("tasks", 0)):
        for it in d.get(kind, []):
            if it.get("done") or not it.get("h") or not it.get("d"):
                continue
            for day in (today, today + dt.timedelta(days=1)):
                try:
                    if not _occurs(it, day):
                        continue
                    at = time.mktime(time.strptime(
                        day.isoformat() + " " + it["h"], "%Y-%m-%d %H:%M"))
                except ValueError:
                    break
                if it.get("rem") != day.isoformat() and \
                        at - lead <= now < at + 6 * 3600:
                    it["rem"] = day.isoformat()
                    out.append((kind, it))
    if out:
        _perso_save(d)
    return out


MORNING = "08:30"  # heure du récap du jour


def _morning_due(now):
    """Récap du matin : tout ce qui tombe aujourd'hui, avec ou sans heure.
    Une fois par jour, rattrapé jusqu'à midi si le Pi était éteint."""
    import datetime as dt
    d = _perso()
    today = dt.date.fromtimestamp(now)
    hm = time.strftime("%H:%M", time.localtime(now))
    if d.get("morning") == today.isoformat() or not MORNING <= hm < "12:00":
        return None
    items = []
    for it in d.get("events", []) + d.get("tasks", []):
        try:
            if it.get("d") and not it.get("done") and _occurs(it, today):
                items.append((it.get("h") or "", it.get("t", "")))
        except ValueError:
            continue
    d["morning"] = today.isoformat()
    _perso_save(d)
    items.sort()
    return "\n".join((h + " " if h else "· ") + t[:80]
                     for h, t in items) or None


SHARE_URL = "https://pictorsomni.taild63b02.ts.net:8443/l/"


def _shares():
    try:
        with open(SHARES) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _share_link(n, tok):
    return SHARE_URL + tok + "/" + urllib.parse.quote(os.path.basename(n))


# Bouton ✨ de l'éditeur de notes (perso, pas Studio C) : mode → (consigne,
# skill). « proof » = relecture stricte de hub_sync.
NOTE_MODES = {
    "proof": ("proof", None),
    "rewrite": ("Réécris ce texte pour qu'il soit plus clair, fluide et "
                "naturel : même sens, même langue, même ton, même "
                "tutoiement ou vouvoiement ; n'invente rien. Garde la mise "
                "en forme Markdown.", "copywriting"),
    "post": ("Écris un post réseaux sociaux court et vivant à partir de ce "
             "texte, avec des émojis partout et 3 à 5 hashtags. Garde la "
             "langue, le tutoiement ou vouvoiement du texte.", "social"),
    "forme": ("Mets en forme cette dictée en note Markdown propre : titres, "
              "listes, paragraphes courts. Corrige l'orthographe, garde tout "
              "le contenu et le ton, n'invente rien.", None),
    "nl": ("Traduis ce texte en néerlandais (Belgique). Garde la mise en "
           "forme Markdown.", None),
    "en": ("Traduis ce texte en anglais. Garde la mise en forme Markdown.",
           None),
}


def _rel(n):
    """Chemin relatif sûr dans OUTBOX (sous-dossiers permis), sinon ""."""
    parts = [x for x in str(n).replace("\\", "/").split("/") if x]
    if not parts or any(x.startswith(".") for x in parts):
        return ""
    return os.path.join(*parts)
PIN_FILE = os.path.expanduser("~/.claude_web_pin")
# Clé du Chrome du Pi (Claude vérifie l'app) : en-tête X-Pi-Key, acceptée
# seulement depuis le Pi lui-même. Supprimer le fichier = accès retiré.
PI_KEY_FILE = os.path.expanduser("~/.claude_web_pi_key")
PORT = 8551
IDLE = 30 * 24 * 3600
SESSIONS_FILE = os.path.expanduser("~/.claude_web_sessions")
try:
    with open(SESSIONS_FILE, encoding="utf-8") as _f:
        _sessions = json.load(_f)  # jeton -> dernière activité
except (OSError, ValueError):
    _sessions = {}


def _save_sessions():
    with open(SESSIONS_FILE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(_sessions, f)
    os.chmod(SESSIONS_FILE + ".tmp", 0o600)
    os.replace(SESSIONS_FILE + ".tmp", SESSIONS_FILE)
_lock = threading.Lock()


def _tailscale(*args):
    return subprocess.run(["tailscale", *args], capture_output=True,
                          text=True, timeout=10).stdout


def _owner():
    return json.loads(_tailscale("whois", "--json", _tailscale(
        "ip", "-4").split()[0]))["UserProfile"]["LoginName"]


def _is_owner(ip):
    try:
        who = json.loads(_tailscale("whois", "--json", ip))
        return who["UserProfile"]["LoginName"] == OWNER
    except (ValueError, KeyError, OSError, subprocess.SubprocessError):
        return False


IMG_TYPES = (".png", ".jpg", ".jpeg", ".gif", ".webp")
_shared = set()  # images envoyées par SendUserFile
SCRATCH = "/tmp/claude-1000/"


def _scratch_img(path):
    """Image située dans un dossier de travail (scratchpad) de Claude."""
    return (path.startswith(SCRATCH) and "/scratchpad/" in path
            and path.lower().endswith(IMG_TYPES))


def _jsonl():
    """Conversation de la session tmux « claude » (ou du job qu'elle a
    repris) : la plus récente seule faisait sauter le fil entre deux
    conversations écrites en même temps."""
    files = glob.glob(os.path.expanduser("~/.claude/projects/*/*.jsonl"))
    for f in glob.glob(os.path.expanduser("~/.claude/sessions/*.json")):
        try:
            with open(f, encoding="utf-8") as fh:
                info = json.load(fh)
        except (OSError, ValueError):
            continue
        if not str(info.get("tmux", "")).startswith("claude:"):
            continue
        for sid in (info.get("parkedJobId"), info.get("sessionId")):
            mine = [x for x in files if sid and
                    os.path.basename(x).startswith(sid)]
            if mine:
                return max(mine, key=os.path.getmtime)
    return max(files, key=os.path.getmtime)


def _events(path, pos):
    """Nouveautés du journal depuis l'octet `pos` : (événements, pos)."""
    with open(path, encoding="utf-8") as f:
        f.seek(pos)
        chunk = f.read()
    end = chunk.rfind("\n") + 1
    pos += len(chunk[:end].encode("utf-8"))
    out = []
    for line in chunk[:end].splitlines():
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        # Message envoyé pendant que Claude travaille : mis en file,
        # puis remis en cours de tour (pièce jointe « queued_command »).
        if obj.get("type") == "queue-operation" and \
                obj.get("operation") == "enqueue" and \
                not (obj.get("content") or "<").startswith("<"):
            out.append({"k": "queued", "t": obj["content"].strip()})
            continue
        a = obj.get("attachment") or {}
        if a.get("type") == "queued_command" and \
                not (a.get("prompt") or "<").startswith("<"):
            out.append({"k": "user", "t": a["prompt"].strip()})
            continue
        # Copies internes (« api-request-blob »…) : seuls user/assistant.
        if obj.get("type") not in ("user", "assistant"):
            continue
        m = obj.get("message") or {}
        u = m.get("usage")
        if u:  # taille du contexte au dernier appel du modèle
            out.append({"k": "ctx", "n": u.get("input_tokens", 0)
                        + u.get("cache_read_input_tokens", 0)
                        + u.get("cache_creation_input_tokens", 0)})
        if m.get("role") == "user" and isinstance(m.get("content"), str) \
                and m["content"].startswith("<local-command"):
            continue  # avertissement / sortie d'une commande locale
        if m.get("role") == "user" and isinstance(m.get("content"), str) \
                and m["content"].startswith("<command-name>"):
            # Commande tapée (/effort medium…) : affichée telle quelle.
            n = re.search(r"<command-name>(.*?)</", m["content"])
            g = re.search(r"<command-args>(.*?)</", m["content"], re.S)
            out.append({"k": "user", "t": ((n.group(1) if n else "") + " "
                        + (g.group(1) if g else "")).strip()})
            continue
        if m.get("role") == "user" and isinstance(m.get("content"), str):
            # Long message collé par tmux : Claude Code l'entoure de
            # balises <pasted_content id=…>, inutiles à l'affichage.
            out.append({"k": "user", "t": re.sub(
                r"</?pasted_content[^>]*>\n?", "", m["content"]).strip()})
        if m.get("role") != "assistant":
            continue
        for b in m.get("content") or []:
            if b.get("type") == "text":
                out.append({"k": "text", "t": b["text"]})
            elif b.get("type") == "thinking" and b.get("thinking"):
                out.append({"k": "think", "t": b["thinking"].strip()})
            elif b.get("type") == "tool_use" and \
                    b.get("name") == "SendUserFile":
                # Images envoyées : affichées dans le fil, servies par
                # /img (seuls les fichiers ainsi annoncés).
                for path in (b.get("input") or {}).get("files") or []:
                    if path.lower().endswith(IMG_TYPES):
                        _shared.add(path)
                        out.append({"k": "img", "t": path})
            elif b.get("type") == "tool_use" and \
                    b.get("name") == "Read" and _scratch_img(
                        (b.get("input") or {}).get("file_path") or ""):
                # Captures ouvertes dans le dossier de travail de Claude :
                # montrées aussi (SendUserFile parfois indisponible).
                path = b["input"]["file_path"]
                _shared.add(path)
                out.append({"k": "img", "t": path})
            elif b.get("type") == "tool_use":
                i = b.get("input") or {}
                what = (i.get("description") or i.get("command")
                        or i.get("file_path") or i.get("pattern") or "")
                out.append({"k": "tool",
                            "t": f"{b.get('name')} : {str(what)[:300]}"})
        if m.get("stop_reason") == "end_turn":
            out.append({"k": "end"})
    return out, pos


def _ctx_max():
    """Seuil de compactage auto de Claude Code (réglages du Pi)."""
    try:
        with open(os.path.expanduser("~/.claude/settings.json"),
                  encoding="utf-8") as f:
            return int(json.load(f).get("autoCompactWindow", 1_000_000))
    except (OSError, ValueError):
        return 1_000_000


def _cc_state():
    """Depuis quand Claude tourne, remote control, effort."""
    pid = subprocess.run(["tmux", "display", "-p", "-t", "claude",
                          "#{pane_pid}"], capture_output=True, text=True,
                         timeout=5).stdout.strip()
    up = subprocess.run(["ps", "-o", "etimes=", "-p", pid or "0"],
                        capture_output=True, text=True).stdout.strip()
    try:
        with open(os.path.expanduser("~/.claude/settings.json")) as f:
            st = json.load(f)
    except (OSError, ValueError):
        st = {}
    # ponytail: lit le pied du terminal, à revoir si Claude Code change
    foot = "\n".join(_pane().splitlines()[-6:]).lower()
    return {"up": int(up) if up.isdigit() else None,
            # Nom de session dans la ligne au-dessus de la saisie = remote.
            "remote": bool(re.search(r"─ \S.* ─", foot)),
            "effort": st.get("effortLevel")}


def _claude_stale():
    """MAJ installée, pas chargée : la session tourne sur une version
    plus ancienne que le binaire installé (le pied « Restart to update »
    n'apparaît pas toujours, retour user)."""
    try:
        pid = subprocess.run(["tmux", "display", "-p", "-t", "claude",
                              "#{pane_pid}"], capture_output=True,
                             text=True, timeout=5).stdout.strip()
        kids = subprocess.run(["pgrep", "-P", pid], capture_output=True,
                              text=True).stdout.split()
        run = {os.path.basename(os.readlink(f"/proc/{k}/exe"))
               for k in kids}
        new = os.path.basename(os.path.realpath(CLAUDE))
        return "." in new and new not in run and any("." in r for r in run)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def _pane():
    return subprocess.run(["tmux", "capture-pane", "-p", "-t", "claude"],
                          capture_output=True, text=True, timeout=10).stdout


# Ligne d'activité de Claude Code (« ✶ Jitterbugging… (22s · …) »).
_BUSY = re.compile(r"^\S \S.*… \(\d+[smh]")


def _busy(pane):
    for line in reversed(pane.splitlines()):
        if _BUSY.match(line.strip()):
            return line.strip()
    return ""


# Mises à jour en attente, revérifiées toutes les 3 h : [(texte, action)].
_updates = {"list": [], "at": 0}


def _sh(cmd):
    return subprocess.run(["bash", "-lc", cmd], capture_output=True,
                          text=True, timeout=120).stdout.strip()


def _check_updates():
    out = []
    try:
        with urllib.request.urlopen("https://registry.npmjs.org/"
                                    "@anthropic-ai/claude-code/latest",
                                    timeout=20) as r:
            last = json.load(r)["version"]
        if _sh(f"{CLAUDE} --version").split()[0] != last:
            out.append((f"Claude {last}", "maj_claude"))
    except (OSError, ValueError, KeyError, IndexError):
        pass
    _sh(f"git -C {REPO} fetch -q")
    if _sh(f"git -C {REPO} rev-list --count HEAD..@{{u}}") not in ("", "0"):
        out.append(("Hub", "maj_hub"))
    # Paquets bloqués (apt-mark hold) : jamais mis à jour, on les ignore.
    n = _sh("apt list --upgradable 2>/dev/null | grep upgradable | "
            "grep -cvFf <(apt-mark showhold | sed 's|$|/|') || true")
    if n not in ("", "0"):
        out.append((f"Pi ({n} paquets)", "maj_pi"))
    _updates.update(list=out, at=time.time())


ASK = os.path.expanduser("~/.claude_ask.json")


_OPT = re.compile(r"^\s*(?:❯\s*)?([1-9])\.\s+(.+?)\s*$")


def _perm_label(t):
    low = t.lower()
    if "don't ask again" in low or "do not ask again" in low:
        return "Toujours autoriser · " + re.sub(
            r"(?i)^yes,?\s*and don't ask again\s*", "", t)
    if low.startswith("yes"):
        return "Oui"
    if low.startswith("no"):
        return "Non"
    return t


def _perm(pane):
    """Demande d'autorisation de Claude Code lue dans le pane, ou None."""
    lines = pane.splitlines()
    at = max((i for i, l in enumerate(lines) if "Do you want" in l),
             default=None)
    if at is None:
        return None
    opts = []
    for line in lines[at + 1:]:
        m = _OPT.match(line)
        if m:
            opts.append(_perm_label(m.group(2)))
        elif opts and line.strip():
            break
    if not opts:
        return None
    head = [l.strip(" │") for l in lines[max(0, at - 8):at]]
    head = [l for l in head if l and not set(l) <= set("─━-╌╭╮╰╯ ")]
    text = "\n".join(head[-6:] + [lines[at].strip()])
    return {"at": hash(text) & 0xFFFFFFF, "perm": True,
            "q": [{"t": text, "o": opts, "multi": False}]}


def _ou():
    """Identifiant de la demande de position en cours, ou ""."""
    try:
        p = os.path.join(OU, "req")
        if time.time() - os.path.getmtime(p) < 40:
            with open(p, encoding="utf-8") as f:
                return f.read()
    except OSError:
        pass
    return ""


def _ou_rep(d):
    """Réponse d'un appareil, seulement si Claude vient de demander."""
    if not _ou() or d.get("id") != _ou():
        return False
    r = {"id": d["id"], "live": bool(d.get("live")),
         "dev": re.sub(r"[^\w ]", "", str(d.get("dev")))[:20]}
    try:
        r.update({k: float(d[k]) for k in ("lat", "lon", "acc")})
    except (KeyError, TypeError, ValueError):
        r["err"] = re.sub(r"[^\w ]", "", str(d.get("err")))[:40]
    with _lock, open(os.path.join(OU, "rep"), "a", encoding="utf-8") as f:
        f.write(json.dumps(r) + "\n")
    return True


def _ask(pane):
    """Question à choix en attente (déposée par Pi/ask_hook.py), ou
    demande d'autorisation, ou None."""
    try:
        with open(ASK, encoding="utf-8") as f:
            ask = json.load(f)
    except (OSError, ValueError):
        return _perm(pane)
    # Question longue (> 24 lignes du pane) : le pied « Esc to cancel »
    # sort de l'écran, d'où aussi la recherche d'un des choix.
    labels = [o for q in ask.get("q", []) for o in q.get("o", []) if o]
    if ("Esc to cancel" in pane or "Enter to select" in pane
            or any(o in pane for o in labels)):
        return ask
    return _perm(pane)


def _tmux(*keys, literal=False):
    r = subprocess.run(["tmux", "send-keys", "-t", "claude",
                        *(["-l"] if literal else []), *keys],
                       capture_output=True, text=True, timeout=10)
    # ponytail: trace seule (boutons muets après la panne du 20/12).
    print(f"[Claude web] touches {keys} -> {r.returncode} "
          f"{r.stderr.strip()}", flush=True)


_KEYS = {"up": "Up", "down": "Down", "enter": "Enter",
         "esc": "Escape", "1": "1", "2": "2", "3": "3"}


def _screen():
    return subprocess.run(
        ["tmux", "capture-pane", "-p", "-J", "-t", "claude", "-S", "-40"],
        capture_output=True, text=True, timeout=10).stdout.rstrip() \
        or "Aucune session Claude"


REPO = os.path.dirname(HERE)
CLAUDE = os.path.expanduser("~/.local/bin/claude")
# Actions d'entretien (boutons de la page) : une à la fois, sortie suivie
# par /job. Les relances de service passent en dernier (celle de la
# webapp coupe cette page quelques secondes).
ACTIONS = {
    "bilan": f"python3 {REPO}/Pi/check_pi.py",
    "maj_pi": "sudo -n apt-get update && sudo -n env "
              "DEBIAN_FRONTEND=noninteractive apt-get -y full-upgrade "
              "&& sudo -n apt-get -y autoremove",
    "maj_claude": f"{CLAUDE} update",
    "maj_hub": f"git -C {REPO} pull --ff-only && sudo -n systemctl restart "
               "hub-sync && echo 'Webapp relancée' && systemctl --user "
               "restart hub-mobile",
    "relancer_claude": f"bash {REPO}/Pi/reconnecter.sh",
    "reboot": "echo 'Redémarrage du Pi…' && sudo -n systemctl reboot",
}
_job = {"name": None, "out": "", "done": True, "code": None}

# ── IA (déplacée de Hub mobile) : Gemini, images rangées dans OUTBOX
# (Fichiers) pour que Claude les voie tout de suite.
_ia = {"done": True, "status": "", "images": []}


def _ia_run(prompt, srcs, fmt, quality, count, refine):
    from ai_tools import (_gemini_generate_image,
                          _gemini_refine_image_prompt)
    import CONSTANTS
    blobs = []
    for p in srcs:
        with open(p, "rb") as f:
            blobs.append(f.read())
    if fmt == "Auto":  # celui de la 1re photo, sinon carré
        fmt = "1:1"
        if srcs:
            from PIL import Image
            with Image.open(srcs[0]) as im:
                fmt = f"{im.width}:{im.height}"
    src = (blobs[0] if len(blobs) == 1 else blobs) or None
    refined = prompt
    if refine != "Non":
        _ia["status"] = "Affinage par Claude…"
        try:
            refined = _gemini_refine_image_prompt(
                intent_prompt=prompt, user_request=prompt,
                mode="edit_image" if src else "generate_image",
                model=CONSTANTS.AI_IMAGE_REFINER_MODEL) or prompt
        except Exception:
            pass
    _ia["refined"] = refined
    _ia["status"] = f"{count} image(s) en cours…"
    stamp = time.strftime("ia_%Y%m%d_%H%M%S")
    out, err = [], []

    def one(i):
        try:
            msg, img = _gemini_generate_image(
                refined, input_image_bytes=src, aspect_ratio=fmt,
                resolution=quality)
        except Exception as exc:
            msg, img = str(exc), None
        if img:
            n = f"{stamp}_{i + 1}.png"
            with open(os.path.join(OUTBOX, n), "wb") as f:
                f.write(img)
            out.append(n)
        else:
            err.append(msg)
    ts = [threading.Thread(target=one, args=(i,)) for i in range(count)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    _ia.update(done=True, images=sorted(out),
               status=("Erreur : " + str(err[0])[:200]) if err else "")
    # Historique des prompts (retrouver ceux d'anciennes images).
    with open(os.path.expanduser("~/.ia_prompts.jsonl"), "a",
              encoding="utf-8") as f:
        f.write(json.dumps({"images": sorted(out), "prompt": prompt,
                            "refined": refined}, ensure_ascii=False) + "\n")


def _run_job(name):
    p = subprocess.Popen(["bash", "-lc", ACTIONS[name]],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True)
    for line in p.stdout:
        _job["out"] = (_job["out"] + line)[-20000:]
    _job["code"] = p.wait()
    _job["done"] = True
    _updates["at"] = 0  # la veille revérifie les MAJ dans les 4 s


# ── Connexion au compte Anthropic, hors de la session tmux : marche même
# quand Claude est bloqué. Lien + code à coller (n'importe quel appareil)
# ou page ouverte dans le Chrome du Pi (retour automatique).
_cnx = {"p": None, "fd": None, "out": ""}


def _cnx_lire(p, fd):
    try:
        while bloc := os.read(fd, 4096):
            if _cnx["p"] is p:
                _cnx["out"] += bloc.decode("utf-8", "replace")
    except OSError:  # fin du programme : le terminal se ferme
        pass
    p.wait()
    os.close(fd)


def _cnx_stop():
    p = _cnx["p"]
    if p and p.poll() is None:
        p.terminate()


def _cnx_start(pi):
    import pty
    _cnx_stop()
    env = dict(os.environ)
    if not pi:
        env["BROWSER"] = "/bin/true"  # n'ouvre rien sur le Pi
    maitre, esclave = pty.openpty()
    p = subprocess.Popen([CLAUDE, "auth", "login", "--claudeai"], env=env,
                         stdin=esclave, stdout=esclave, stderr=esclave,
                         start_new_session=True)
    os.close(esclave)
    _cnx.update(p=p, fd=maitre, out="")
    threading.Thread(target=_cnx_lire, args=(p, maitre),
                     daemon=True).start()
    # Lien oublié : ne reste pas ouvert toute la nuit.
    t = threading.Timer(900, lambda: p.poll() is None and p.terminate())
    t.daemon = True
    t.start()


def _cnx_etat():
    p = _cnx["p"]
    txt = re.sub(r"\x1b\][^\x07]*\x07|\x1b\[[\d;?]*[a-zA-Z]", "",
                 _cnx["out"])
    url = re.search(r"https://\S+/oauth/authorize\S+", txt)
    code = p.poll() if p else None
    # Dernière ligne utile en cas d'échec, jamais le code collé.
    fin = [x for x in txt.splitlines() if x.strip()
           and not re.search("Paste code|https:|browser", x)]
    return {"url": url and url[0], "fini": bool(p) and code is not None,
            "ok": code == 0, "msg": fin[-1].strip() if fin else ""}


class Handler(quiz.Handler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _pi_key_ok(self):
        if self.client_address[0] not in (MY_IP, "127.0.0.1"):
            return False
        try:
            with open(PI_KEY_FILE, encoding="utf-8") as f:
                key = f.read().strip()
        except OSError:
            return False
        got = self.headers.get("X-Pi-Key", "")
        return bool(key) and hmac.compare_digest(
            got.encode(), key.encode())

    def _session_ok(self):
        if self._pi_key_ok():
            return True
        tok = self.headers.get("X-Session", "")
        with _lock:
            now = time.time()
            for t in [t for t, last in _sessions.items()
                      if now - last > IDLE]:
                del _sessions[t]
            if tok in _sessions:
                if now - _sessions[tok] > 3600:  # écrit au plus 1×/h
                    _sessions[tok] = now
                    _save_sessions()
                return True
        return False

    def _body(self):
        n = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(min(n, 200_000)) or b"{}")

    def _guard(self):
        ip = self.client_address[0]
        if self._pi_key_ok():
            ok = True
        elif ip == MY_IP:  # via « tailscale serve » : identité en tête
            ok = self.headers.get("Tailscale-User-Login") == OWNER
        else:
            ok = _is_owner(ip)
        if not ok:
            self._send(403, {"error": "appareil refusé"})
            return False
        return True

    def _jeu(self, path):
        """Escape game du réveillon : fichiers de ~/jeu/<pièce>/."""
        m = re.fullmatch(r"/jeu/(\w+)/([\w-]+\.(?:html|webp|mp3))?", path)
        f = m and os.path.join(JEU, m[1], m[2] or "index.html")
        if not f or not os.path.isfile(f):
            return self._send(404, {"error": "inconnu"})
        with open(f, "rb") as fh:
            return self._send(200, fh.read(), mimetypes.guess_type(f)[0]
                              or "image/webp")

    def _jeu_parler(self, piece):
        """Réplique libre des joueurs : Claude répond, sans rien débloquer."""
        try:
            with open(os.path.join(JEU, piece, "meneur.txt"),
                      encoding="utf-8") as f:
                regles = f.read()
            d = self._body()
            t = quiz.hub_sync.ask_claude(
                f"{regles}\nÉtat du jeu : "
                + json.dumps({k: v for k, v in d.items() if k != "q"},
                             ensure_ascii=False)[:300]
                + "\nRéplique des joueurs : "
                + json.dumps(str(d.get("q", ""))[:200], ensure_ascii=False),
                timeout=60)
        except Exception:  # le jeu affiche sa phrase de secours
            return self._send(502, {"error": "muet"})
        self._send(200, {"t": t.strip()[:600]})

    def do_GET(self):
        if not self._guard():
            return
        path, _, query = self.path.partition("?")
        if path.startswith("/quiz"):
            return quiz.Handler.do_GET(self)
        if path.startswith("/jeu/"):
            return self._jeu(path)
        if path == "/cc":  # état de la session Claude (Options)
            return self._send(200, _cc_state())
        static = {"/": ("claude.html", "text/html"),
                  "/icon.png": ("claude_icon.png", "image/png"),
                  "/sw.js": ("claude_sw.js", "text/javascript"),
                  "/phrases.json": (os.path.join(
                      "..", "Data", "phrases_attente.json"),
                      "application/json"),
                  "/manifest.json": ("claude_manifest.json",
                                     "application/manifest+json")}
        if path in static:
            name, ctype = static[path]
            with open(os.path.join(HERE, name), "rb") as f:
                return self._send(200, f.read(), ctype)
        if not self._session_ok():
            return self._send(401, {"error": "PIN"})
        if path == "/img":
            want = urllib.parse.unquote(query.partition("p=")[2])
            if want not in _shared or not os.path.isfile(want):
                return self._send(404, {"error": "inconnu"})
            ext = want.rsplit(".", 1)[-1].lower().replace("jpg", "jpeg")
            with open(want, "rb") as f:
                return self._send(200, f.read(), "image/" + ext)
        if path == "/notif":
            return self._send(200, _notif_prefs())
        if path == "/vapid":
            return self._send(200, {"key": push.public_key()})
        if path == "/poll":
            _watch["seen"] = time.time()
            q = dict(p.split("=", 1) for p in query.split("&") if "=" in p)
            jl = _jsonl()
            if q.get("f") != os.path.basename(jl) or "pos" not in q:
                # Premier appel (ou nouvelle conversation) : les derniers
                # échanges (ligne coupée au début : ignorée par _events).
                # Les images lues pèsent lourd dans le journal : on remonte
                # jusqu'à avoir assez de messages (plafond 64 Mo).
                size, back = os.path.getsize(jl), 400_000
                while True:
                    ev, pos = _events(jl, max(0, size - back))
                    if back >= size or back >= 64_000_000 or sum(
                            e["k"] in ("text", "user", "img")
                            for e in ev) >= 40:
                        break
                    back *= 4
                ctx = [e for e in ev if e["k"] == "ctx"][-1:]
                return self._send(200, {"f": os.path.basename(jl),
                                        "pos": pos, "max": _ctx_max(),
                                        "ev": ctx + [e for e in ev if
                                                     e["k"] != "ctx"][-80:]})
            ev, pos = _events(jl, int(q["pos"]))
            pane = _pane()
            upd = list(_updates["list"])
            if "Restart to update" in pane or _claude_stale():
                upd.insert(0, ("Claude installé", "relancer_claude"))
            try:
                with open(os.path.expanduser("~/.gmail_pending.json")) as f:
                    mail = json.load(f).get("n", 0)
            except (OSError, ValueError):
                mail = 0
            return self._send(200, {"f": q["f"], "pos": pos, "ev": ev,
                                    "mail": mail, "ou": _ou(),
                                    "busy": _busy(pane), "upd": upd,
                                    "ask": _ask(pane)})
        if path == "/perso":
            return self._send(200, _perso())
        if path == "/brief":
            return self._send(200, _brief())
        if path == "/requetes":  # reçues par hub-sync (Pi/server.py)
            try:
                with open(os.path.expanduser("~/.hub_sync_key")) as f:
                    key = f.read().strip()
                with urllib.request.urlopen(urllib.request.Request(
                        "http://127.0.0.1:8095/requetes",
                        headers={"X-Hub-Key": key}), timeout=5) as r:
                    return self._send(200, {"r": json.load(r),
                                            "now": time.time()})
            except (OSError, ValueError) as exc:
                return self._send(502, {
                    "error": f"hub-sync ne répond pas ({exc})"})
        if path == "/job":
            return self._send(200, _job)
        if path == "/screen":
            return self._send(200, {"t": _screen()})
        if path == "/ia":
            return self._send(200, _ia)
        if path in ("/news", "/article"):
            # Actus (déplacé de Hub mobile) : même cache 1 h, même process.
            from __main__ import load_news, rss_feeds  # ponytail: lancé par mobile.py
            if path == "/news":
                force = "force=1" in query
                return self._send(200, {
                    "items": [{**it, "date": it["date"].isoformat()
                               if it.get("date") else None}
                              for it in load_news(
                                  max_age=0 if force else 3600)[:300]],
                    "categories": rss_feeds.CATEGORIES})
            url = urllib.parse.unquote(query.partition("url=")[2])
            if url not in {it.get("link") for it in load_news()}:
                return self._send(404, {"error": "lien inconnu"})
            return self._send(200, {"text": rss_feeds.fetch_article_text(url)})
        if path == "/dirs":  # Fichiers > Déplacer : tous les dossiers
            out = []
            for root, ds, _ in os.walk(OUTBOX):
                ds[:] = sorted(d for d in ds if not d.startswith(".")
                               and (root, d) != (OUTBOX, "l"))
                out += [os.path.relpath(os.path.join(root, d), OUTBOX)
                        for d in ds]
            return self._send(200, out)
        if path == "/files":  # ?d=dossier : dossiers d'abord, puis fichiers
            d = _rel(urllib.parse.unquote(query.partition("d=")[2]))
            root = os.path.join(OUTBOX, d)
            os.makedirs(OUTBOX, exist_ok=True)
            if not os.path.isdir(root):
                return self._send(404, {"error": "dossier"})
            ents = [os.path.join(d, n) for n in os.listdir(root)
                    if not n.startswith(".")
                    and os.path.join(d, n) != "l"]
            ents.sort(key=lambda n: (
                not os.path.isdir(os.path.join(OUTBOX, n)),
                -os.path.getmtime(os.path.join(OUTBOX, n))))
            sh = _shares()
            return self._send(200, [{
                "n": n, "d": os.path.isdir(os.path.join(OUTBOX, n)),
                "s": os.path.getsize(os.path.join(OUTBOX, n)),
                "t": os.path.getmtime(os.path.join(OUTBOX, n)),
                "sh": _share_link(n, sh[n]) if n in sh else None}
                for n in ents])
        if path == "/file":
            # Chemin relatif sans « . » : rien hors de OUTBOX.
            n = _rel(urllib.parse.unquote(query.partition("n=")[2]))
            f = os.path.join(OUTBOX, n)
            if not n or not os.path.isfile(f):
                return self._send(404, {"error": "inconnu"})
            ctype = mimetypes.guess_type(n)[0] or "application/octet-stream"
            with open(f, "rb") as fh:
                return self._send(200, fh.read(), ctype)
        self._send(404, {"error": "inconnu"})

    def do_POST(self):
        if not self._guard():
            return
        if self.path.startswith("/quiz"):
            return quiz.Handler.do_POST(self)
        if re.fullmatch(r"/jeu/\w+/parler", self.path):
            return self._jeu_parler(self.path.split("/")[2])
        if self.path.startswith("/upload?"):
            # Fichier joint (corps brut) → ~/hub_inbox, comme Hub.
            if not self._session_ok():
                return self._send(401, {"error": "PIN"})
            name = urllib.parse.unquote(self.path.split("n=", 1)[-1])
            size = int(self.headers.get("Content-Length", 0))
            if size > 200_000_000:
                return self._send(413, {"error": "trop gros"})
            # ?to=partage : onglet Fichiers → ~/partage (chemin relatif).
            box = OUTBOX if "to=partage&" in self.path else INBOX
            name = (_rel(name) if box == OUTBOX else os.path.basename(
                name).lstrip(".")) or "fichier"
            os.makedirs(os.path.dirname(os.path.join(box, name)),
                        exist_ok=True)
            dest = os.path.join(box, name)
            base, ext = os.path.splitext(dest)
            n = 1
            # r=1 : remplacer (choisi dans la boîte de dialogue).
            while "r=1&" not in self.path and os.path.exists(dest):
                dest = f"{base}_{n}{ext}"
                n += 1
            with open(dest, "wb") as f:
                left = size
                while left:
                    chunk = self.rfile.read(min(left, 1 << 20))
                    if not chunk:
                        break
                    f.write(chunk)
                    left -= len(chunk)
            return self._send(200, {"path": dest})
        try:
            data = self._body()
        except ValueError:
            return self._send(400, {"error": "json"})
        if self.path == "/login":
            try:
                with open(PIN_FILE, encoding="utf-8") as f:
                    pin = f.read().strip()
            except OSError:
                pin = ""
            time.sleep(1)  # freine les essais
            if not pin or not hmac.compare_digest(
                    # octets : un « é » (chiffre sans Maj) plantait
                    str(data.get("pin", "")).encode(), pin.encode()):
                return self._send(403, {"error": "PIN incorrect"})
            tok = secrets.token_urlsafe(24)
            with _lock:
                _sessions[tok] = time.time()
                _save_sessions()
            return self._send(200, {"session": tok})
        if not self._session_ok():
            return self._send(401, {"error": "PIN"})
        if self.path == "/perso":  # le client renvoie tout (1 seul user)
            if not isinstance(data.get("tasks"), list) or \
                    not isinstance(data.get("events"), list):
                return self._send(400, {"error": "format"})
            with _lock:
                _perso_save({"tasks": data["tasks"],
                             "events": data["events"]})
            return self._send(200, {"ok": True})
        if self.path == "/ou":
            return self._send(200, {"ok": _ou_rep(data)})
        if self.path == "/subscribe":
            push.subscribe(data)
            push.send("Claude", "Notifications activées")
            return self._send(200, {"ok": True})
        if self.path == "/proof":  # Éditeur : relecture par Claude (Pi)
            import hub_sync  # ponytail: chargé par mobile.py (sys.path)
            text = str(data.get("text", ""))[:60000]
            if not text.strip():
                return self._send(400, {"error": "texte vide"})
            try:
                how, skill = NOTE_MODES.get(data.get("mode"),
                                            NOTE_MODES["proof"])
                return self._send(200, {"text": hub_sync.ask_claude(
                    hub_sync.claude_prompt(text, how), skill=skill)})
            except Exception as e:  # réseau, délai, erreur Claude
                return self._send(502, {"error": str(e)[:200]})
        if self.path == "/mkdir":  # Fichiers : nouveau dossier
            d = _rel(data.get("n", ""))
            if not d:
                return self._send(400, {"error": "nom"})
            if os.path.exists(os.path.join(OUTBOX, d)):
                return self._send(409, {"error": "Ce nom existe déjà"})
            os.makedirs(os.path.join(OUTBOX, d))
            return self._send(200, {"ok": True})
        if self.path == "/rename":  # renommer / déplacer dans OUTBOX
            # ponytail: un lien de partage existant sur l'ancien nom casse.
            n, to = _rel(data.get("n", "")), _rel(data.get("to", ""))
            src, dst = os.path.join(OUTBOX, n), os.path.join(OUTBOX, to)
            if not n or not to or not os.path.exists(src) \
                    or not os.path.isdir(os.path.dirname(dst)) \
                    or (dst + os.sep).startswith(src + os.sep):
                return self._send(400, {"error": "nom"})
            if os.path.exists(dst):
                return self._send(409, {"error": "Ce nom existe déjà"})
            os.rename(src, dst)
            return self._send(200, {"ok": True})
        if self.path == "/save":  # Éditeur / bloc-notes : texte → OUTBOX
            n = _rel(data.get("n", ""))
            text = data.get("text")
            if not n or not isinstance(text, str) \
                    or len(text) > 5_000_000:
                return self._send(400, {"error": "nom ou texte"})
            os.makedirs(OUTBOX, exist_ok=True)
            f = os.path.join(OUTBOX, n)
            with open(f + ".tmp", "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(f + ".tmp", f)
            return self._send(200, {"ok": True})
        if self.path == "/trash":  # Fichiers : corbeille du Pi, jamais rm
            for n in data.get("names", []):
                n = _rel(n)
                f = os.path.join(OUTBOX, n)
                if n and os.path.exists(f):
                    subprocess.run(["gio", "trash", f], capture_output=True,
                                   timeout=10)
            return self._send(200, {"ok": True})
        if self.path in ("/share", "/unshare"):
            sh, base = _shares(), os.path.expanduser("~/partage/l")
            for n in data.get("names", []):
                n = _rel(n)
                f = os.path.join(OUTBOX, n)
                if self.path == "/unshare":
                    tok = sh.pop(n, None)
                    if tok:
                        subprocess.run(["gio", "trash",
                                        os.path.join(base, tok)],
                                       capture_output=True, timeout=10)
                elif n and os.path.isfile(f) and n not in sh:
                    tok = secrets.token_urlsafe(12)
                    os.makedirs(os.path.join(base, tok))
                    try:  # lien dur : pas de copie, même disque
                        os.link(f, os.path.join(base, tok,
                                                os.path.basename(n)))
                    except OSError:
                        import shutil
                        shutil.copy2(f, os.path.join(base, tok,
                                                     os.path.basename(n)))
                    sh[n] = tok
            with open(SHARES, "w") as fh:
                json.dump(sh, fh)
            return self._send(200, {n: _share_link(n, sh[n])
                                    for n in map(_rel, data.get("names", []))
                                    if n in sh})
        if self.path == "/send":
            text = str(data.get("text", "")).strip()
            if text:
                _tmux(text, literal=True)
                time.sleep(0.3)
                _tmux("Enter")
            # Commande « / » (/context, /cost…) : sa sortie ne va que dans
            # le terminal, pas dans le journal → on la lit à l'écran tmux.
            # ponytail: 3 s d'attente fixes ; les menus (/mcp…) sont
            # refermés (Échap), on ne peut pas les piloter d'ici.
            if text.startswith("/") and text != "/compact":
                time.sleep(3)
                scr = subprocess.run(
                    ["tmux", "capture-pane", "-p", "-J", "-t", "claude",
                     "-S", "-80"], capture_output=True, text=True,
                    timeout=10).stdout
                i = scr.rfind(text)
                out = scr[i:] if i >= 0 else scr
                j = out.rfind("\n❯")  # coupe la zone de saisie en bas
                out = (out[:j] if j > 0 else out).strip()
                # « Esc to » majuscule = menu ; « esc to interrupt »
                # (Claude au travail) ne doit surtout pas déclencher Échap.
                if "Esc to" in out and text != "/login":
                    _tmux("Escape")
                return self._send(200, {"ok": True, "out": out})
            return self._send(200, {"ok": True})
        if self.path == "/keys":  # boutons de l'écran Claude
            k = _KEYS.get(data.get("k"))
            if not k:
                return self._send(400, {"error": "touche"})
            _tmux(k)
            time.sleep(1.5)
            return self._send(200, {"t": _screen()})
        if self.path == "/cnx":
            a = data.get("a")
            if a == "start":
                _cnx_start(bool(data.get("pi")))
            elif a == "stop":
                _cnx_stop()
            elif a == "code":
                code = str(data.get("code", "")).strip()
                if not re.fullmatch(r"[\w#.~+/=-]{8,1000}", code):
                    return self._send(400, {"error": "Code incomplet"})
                if not _cnx["p"] or _cnx["p"].poll() is not None:
                    return self._send(409, {"error": "Lien expiré"})
                os.write(_cnx["fd"], code.encode() + b"\r")
            return self._send(200, _cnx_etat())
        if self.path == "/action":
            name = data.get("a")
            if name not in ACTIONS:
                return self._send(400, {"error": "action inconnue"})
            with _lock:
                if not _job["done"]:
                    return self._send(409, {"error": "action en cours"})
                _job.update(name=name, out="", done=False, code=None)
            threading.Thread(target=_run_job, args=(name,),
                             daemon=True).start()
            return self._send(200, {"ok": True})
        if self.path == "/mail_seen":  # bandeau « Mails perso » lu
            try:
                os.remove(os.path.expanduser("~/.gmail_pending.json"))
            except OSError:
                pass
            return self._send(200, {"ok": True})
        if self.path == "/notif":  # Options : rappels / réponses
            d = _notif_prefs()
            d.update({k: bool(v) for k, v in data.items() if k in d})
            with open(NOTIF_FILE, "w", encoding="utf-8") as f:
                json.dump(d, f)
            return self._send(200, d)
        if self.path == "/hidden":  # page quittée : notifier tout de suite
            _watch["seen"] = 0
            return self._send(200, {"ok": True})
        if self.path == "/ia":
            if not _ia["done"]:
                return self._send(409, {"error": "déjà en cours"})
            srcs = []
            for p in data.get("src") or []:
                p = os.path.realpath(p if os.path.isabs(p)
                                     else os.path.join(OUTBOX, p))
                if not any(p.startswith(os.path.realpath(b) + os.sep)
                           for b in (INBOX, OUTBOX)) or \
                        not os.path.isfile(p):
                    return self._send(400, {"error": "source"})
                srcs.append(p)
            os.makedirs(OUTBOX, exist_ok=True)
            _ia.update(done=False, status="…", images=[],
                       prompt=str(data["prompt"]).strip(), refined="")
            threading.Thread(target=_ia_run, daemon=True, args=(
                str(data["prompt"]).strip(), srcs[:6],
                data.get("format", "Auto"),
                data.get("quality") if data.get("quality") in (
                    "1K", "2K", "4K") else "1K",
                max(1, min(4, int(data.get("count", 1)))),
                "Non" if data.get("refine") == "Non" else "Claude")).start()
            return self._send(200, {"ok": True})
        if self.path == "/cc":
            # Commandes de session, liste blanche (jamais de texte libre).
            c = str(data.get("c", ""))
            ok = c == "/remote-control" or re.fullmatch(
                r"/effort (low|medium|high|xhigh|max)", c)
            if ok:
                _tmux("Escape")  # vide une saisie en cours
                time.sleep(0.2)
                _tmux(c, literal=True)
                time.sleep(0.3)
                _tmux("Enter")
                # Choix gardé au prochain lancement (retour user : l'effort
                # retombait en low).
                if c.startswith("/effort"):
                    f = os.path.expanduser("~/.claude/settings.json")
                    with open(f, encoding="utf-8") as fh:
                        st = json.load(fh)
                    st["effortLevel"] = c.split()[1]
                    with open(f + ".tmp", "w", encoding="utf-8") as fh:
                        json.dump(st, fh, indent=2, ensure_ascii=False)
                    os.replace(f + ".tmp", f)
            return self._send(200 if ok else 400, {"ok": bool(ok)})
        if self.path == "/key":
            # Réponses aux demandes de permission / interruption.
            k = str(data.get("k"))
            pane = _pane()
            if k in ("oui", "non") and "Esc to cancel" not in pane \
                    and "Do you want" not in pane and "trust" not in pane:
                # Rien à valider : « oui » / « non » envoyés comme message.
                _tmux(k, literal=True)
                time.sleep(0.2)
                _tmux("Enter")
                return self._send(200, {"ok": True})
            if k == "valider":
                # Choix multiples : les chiffres ne font que cocher, il
                # faut passer à l'onglet « Submit » (→) puis confirmer.
                # ponytail: suppose l'onglet Submit à droite de la
                # dernière question, à revoir si Claude Code change.
                _tmux("Right")
                time.sleep(0.3)
                _tmux("Enter")
                return self._send(200, {"ok": True})
            key = {"oui": "Enter", "non": "Escape", "stop": "Escape",
                   "entree": "Enter"}.get(k) or (k if k in "123456789"
                                                 and len(k) == 1 else None)
            if key:
                _tmux(key)
            if key and data.get("t"):  # « Autre » : texte libre
                time.sleep(0.3)
                _tmux(str(data["t"])[:2000], literal=True)
                time.sleep(0.2)
                _tmux("Enter")
            return self._send(200, {"ok": bool(key)})
        self._send(404, {"error": "inconnu"})


# ── Notifications : fin de réponse, ou accord attendu ─────────────────
# Deux familles réglables dans Options : « rappels » (agenda, tâches) et
# « reponses » (Claude a répondu, question, accord). Défaut : tout actif.
NOTIF_FILE = os.path.expanduser("~/.claude_web_notif.json")


def _notif_prefs():
    try:
        with open(NOTIF_FILE, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        d = {}
    return {k: d.get(k) is not False for k in ("rappels", "reponses")}


def _notify(kind, title, body):
    if _notif_prefs()[kind]:
        push.send(title, body)


# Seulement quand la page n'est pas affichée (/hidden, ou pas de /poll
# depuis 5 s).
_watch = {"seen": 0}


def _watch_loop():
    jl = _jsonl()
    pos, asked = os.path.getsize(jl), False
    while True:
        time.sleep(4)
        try:
            if _jsonl() != jl:
                jl = _jsonl()
                pos = os.path.getsize(jl)
            ev, pos = _events(jl, pos)
            # Rappels à l'heure (15 min avant / à l'heure) remplacés par
            # le récap du matin. Pour les remettre : boucle sur
            # _perso_due(time.time()) comme avant (git log).
            with _lock:
                recap = _morning_due(time.time())
            if recap:
                _notify("rappels", "Aujourd'hui", recap[:900])
            if time.time() - _updates["at"] > 3 * 3600:
                _check_updates()
            pane = _pane()
            # Accord demandé, ou confiance dans le dossier (redemandée à
            # chaque démarrage de Claude Code dans le dossier personnel).
            waiting = "Do you want" in pane or "trust" in pane
            if time.time() - _watch["seen"] < 5:
                asked = waiting
                continue
            texts = [e["t"] for e in ev if e["k"] == "text"]
            if any(e["k"] == "end" for e in ev):
                _notify("reponses", "Claude a répondu",
                        texts[-1] if texts else "Réponse prête")
            ask = _ask(pane)
            if ask and ask["at"] != _watch.get("ask") and ask["q"]:
                _watch["ask"] = ask["at"]
                _notify("reponses", "Claude te pose une question",
                        ask["q"][0]["t"][:200])
            if waiting and not asked:
                _notify("reponses", "Claude attend ton accord",
                        pane.strip().splitlines()[-1][:200]
                        if pane.strip() else "")
            asked = waiting
        except Exception as exc:  # ne doit jamais arrêter la webapp
            print(f"[Claude web] veille : {exc}", flush=True)


def serve():
    """Lancé en fil par mobile.py ; ne fait rien hors Tailscale."""
    global OWNER, MY_IP
    # Au démarrage du Pi, Tailscale peut ne pas être prêt : on réessaie.
    while True:
        try:
            ip = MY_IP = _tailscale("ip", "-4").split()[0]
            OWNER = _owner()
            break
        except (IndexError, ValueError, KeyError, OSError,
                subprocess.SubprocessError) as exc:
            print(f"[Claude web] Tailscale indisponible : {exc}",
                  flush=True)
            time.sleep(15)
    threading.Thread(target=_watch_loop, daemon=True).start()
    threading.Thread(target=quiz.daily_loop, daemon=True).start()
    threading.Thread(target=quiz.pool_loop, daemon=True).start()
    ThreadingHTTPServer((ip, PORT), Handler).serve_forever()


OWNER = MY_IP = None
