"""Mise à jour de Hub au démarrage : git pull --ff-only du dépôt.

Une vieille version de Hub écrirait encore les tâches dans Notion au lieu
du Pi : chaque machine se met donc à jour seule. Jamais de question
(clé SSH ou rien), jamais de fusion : en cas de souci, on n'y touche pas.
"""
import ctypes
import os
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_ENV = {**os.environ, "GIT_TERMINAL_PROMPT": "0",
        "GIT_SSH_COMMAND": "ssh -o BatchMode=yes -o ConnectTimeout=10"}
# Secours si GitHub plante : la copie de travail du Pi, via Tailscale.
PI_REMOTE = "pictorsomni@pictorsomni:Documents/GitHub/Image_manipulations"


def _version():
    try:
        with open(os.path.join(REPO, "VERSION"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return "?"


def pull():
    """(ancienne, nouvelle) version si Hub vient d'être mis à jour, None
    sinon (déjà à jour, pas de git, hors ligne, modifications locales)."""
    if not os.path.isdir(os.path.join(REPO, ".git")):
        return None
    before = _version()
    try:
        for src in ([], [PI_REMOTE, "main"]):
            r = subprocess.run(["git", "-C", REPO, "pull", "--ff-only", "-q",
                                *src],
                               capture_output=True, text=True, timeout=60,
                               env=_ENV,
                               creationflags=getattr(
                                   subprocess, "CREATE_NO_WINDOW", 0))
            if r.returncode == 0:
                break
    except (OSError, subprocess.TimeoutExpired):
        return None
    after = _version()
    return (before, after) if r.returncode == 0 and after != before else None


def _app_path():
    """Exécutable de Hub compilé : son Python tourne dans l'application."""
    buf = ctypes.create_unicode_buffer(32768)
    if sys.platform == "win32":
        ctypes.windll.kernel32.GetModuleFileNameW(None, buf, len(buf))
        return buf.value
    if sys.platform == "darwin":
        raw = ctypes.create_string_buffer(4096)
        ctypes.CDLL(None)._NSGetExecutablePath(
            raw, ctypes.byref(ctypes.c_uint32(len(raw))))
        return os.fsdecode(raw.value)
    return os.path.realpath("/proc/self/exe")


def relaunch():
    """Ouvre un nouveau Hub (l'appelant ferme l'ancien). Compilé : on
    rouvre l'application, sans lui léguer FLET_* ni HUB_APP, sinon le
    nouveau Hub se croit embarqué dans l'ancien et plante sans un mot."""
    if not os.environ.get("HUB_APP"):
        subprocess.Popen([sys.executable, os.path.join(REPO, "Hub.pyw")])
        return
    env = {k: v for k, v in os.environ.items()
           if k != "HUB_APP" and not k.startswith(("FLET_", "PYTHON"))}
    exe = _app_path()
    cmd = [exe]
    if ".app/" in exe:  # Mac
        cmd = ["open", "-n", exe.split(".app/")[0] + ".app"]
    subprocess.Popen(cmd, cwd=os.path.dirname(exe), env=env)
