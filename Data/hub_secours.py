"""Mode secours du Hub quand le Pi (ou internet) est injoignable.

PC serveur : celui qui a le fichier ~/.hub_secours_serveur (vide).
- Pi joignable : copie des listes + tâches toutes les 15 min dans
  ~/hub_sync (GET /export), sans passer par GitHub.
- Pi injoignable 2 fois de suite : lance Pi/server.py sur le réseau local
  (port 8095) avec cette copie et répond aux autres Hub (UDP 8096).
- Pi revenu : renvoie les changements (le secours gagne), puis s'arrête.

Autres machines : rien à régler. Toutes les minutes, elles cherchent un
serveur de secours sur le réseau local ; s'il répond, elles l'utilisent,
sinon elles reviennent au Pi.
"""
import importlib.util
import io
import json
import os
import shutil
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile

import hub_sync

PI_URL = hub_sync.URL
HOME = os.path.expanduser("~")
COPY = os.path.join(HOME, "hub_sync")
BASE = os.path.join(COPY, ".base")      # copie telle que reçue du Pi
FLAG = os.path.join(COPY, ".secours")   # présent = changements à renvoyer
MARK = os.path.join(HOME, ".hub_secours_serveur")
PORT, UDP = 8095, 8096
ASK, ANSWER = b"hub-secours?", b"hub-secours!"
SNAPSHOT_EVERY = 15 * 60

_state = {"active": False, "server": None, "udp": None, "fails": 0,
          "snap": 0.0, "listeners": []}


def active():
    return _state["active"]


def on_change(fn):
    """fn(actif) à chaque bascule (bandeau « Mode secours »)."""
    _state["listeners"].append(fn)


def _set(active, url):
    hub_sync.URL = url
    if _state["active"] != active:
        _state["active"] = active
        for fn in _state["listeners"]:
            try:
                fn(active)
            except Exception:
                pass


def _pi(path, method="GET", body=None, timeout=8):
    req = urllib.request.Request(
        PI_URL + path, data=body, method=method,
        headers={"X-Hub-Key": hub_sync._key(),
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _pi_ok():
    try:
        _pi("liste.json", timeout=5)
        return True
    except urllib.error.HTTPError:
        return True   # le Pi répond (404 = liste pas encore créée)
    except Exception:
        return False


# --- PC serveur --------------------------------------------------------

def _snapshot():
    raw = _pi("export", timeout=60)
    tmp = COPY + ".new"
    shutil.rmtree(tmp, ignore_errors=True)
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        z.extractall(tmp)
    keys = os.path.join(tmp, "keys")
    if os.path.exists(keys):  # clés des appareils, pour le serveur local
        os.replace(keys, os.path.join(HOME, ".hub_sync_keys"))
    for sub in ("data", "tasks"):
        os.makedirs(os.path.join(tmp, sub), exist_ok=True)
        for dst in (os.path.join(COPY, sub), os.path.join(BASE, sub)):
            shutil.rmtree(dst, ignore_errors=True)
            shutil.copytree(os.path.join(tmp, sub), dst)
    shutil.rmtree(tmp, ignore_errors=True)
    _state["snap"] = time.time()


def _udp_answer(sock):
    while _state["udp"] is sock:
        try:
            msg, addr = sock.recvfrom(64)
            if msg == ASK:
                sock.sendto(ANSWER, addr)
        except OSError:
            return


def _start():
    os.environ["HUB_SYNC_SECOURS"] = "1"
    os.environ["HUB_SYNC_KEY"] = hub_sync._key()
    pi_dir = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "Pi")
    if pi_dir not in sys.path:
        sys.path.insert(0, pi_dir)   # check_pi, tasks… à côté de server.py
    path = os.path.join(pi_dir, "server.py")
    spec = importlib.util.spec_from_file_location("hub_secours_srv", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    srv = mod.serve("0.0.0.0", PORT)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("", UDP))
    _state.update(server=srv, udp=sock)
    threading.Thread(target=_udp_answer, args=(sock,), daemon=True).start()
    open(FLAG, "w").close()
    _set(True, f"http://127.0.0.1:{PORT}/")


def _stop():
    sock, srv = _state["udp"], _state["server"]
    _state.update(server=None, udp=None)
    if sock:
        sock.close()
    if srv:
        srv.shutdown()
        srv.server_close()


def _read(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _push_back():
    """Changements faits pendant la panne → Pi. Le secours gagne."""
    data, base = os.path.join(COPY, "data"), os.path.join(BASE, "data")
    for n in os.listdir(data):
        if not n.endswith(".json"):
            continue
        mine = _read(os.path.join(data, n))
        old = _read(os.path.join(base, n))
        if mine is None or mine == old:
            continue
        name = n[:-5]
        if isinstance(mine, list):
            # ponytail: une ligne changée des deux côtés garde les deux
            # versions (merge3) ; rare, le Pi était en panne.
            hub_sync.sync_put(name, old, mine)
        else:
            hub_sync.put(name, mine)
    mine = (_read(os.path.join(COPY, "tasks", "taches.json"), {})
            .get("pages", {}))
    old = (_read(os.path.join(BASE, "tasks", "taches.json"), {})
           .get("pages", {}))
    pages = {pid: p for pid, p in mine.items() if old.get(pid) != p}
    if pages:
        _pi("import", "POST", json.dumps(
            {"pages": pages}, ensure_ascii=False).encode("utf-8"), 60)
    os.remove(FLAG)


def _server_tick():
    if _pi_ok():
        _state["fails"] = 0
        if _state["server"]:
            _stop()
        if os.path.exists(FLAG):
            hub_sync.URL = PI_URL
            _push_back()
            _snapshot()
        elif time.time() - _state["snap"] > SNAPSHOT_EVERY:
            _snapshot()
        _set(False, PI_URL)
        return
    _state["fails"] += 1
    have_copy = os.path.isdir(os.path.join(COPY, "data"))
    if _state["fails"] >= 2 and not _state["server"] and have_copy:
        _start()


# --- autres machines ---------------------------------------------------

def find():
    """Adresse du serveur de secours sur le réseau local, ou None."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(1.5)
    try:
        sock.sendto(ASK, ("255.255.255.255", UDP))
        while True:
            msg, addr = sock.recvfrom(64)
            if msg == ANSWER:
                return addr[0]
    except OSError:
        return None
    finally:
        sock.close()


def _client_tick():
    addr = find()
    _set(bool(addr), f"http://{addr}:{PORT}/" if addr else PI_URL)


def _loop():
    server = os.path.exists(MARK) \
        and not socket.gethostname().startswith("pictorsomni")
    if server and os.path.exists(FLAG):
        _state["fails"] = 2   # Hub relancé en pleine panne
    while True:
        try:
            (_server_tick if server else _client_tick)()
        except Exception as exc:
            print(f"[Secours] {exc}", flush=True)
        time.sleep(60)


def start():
    if hub_sync.available():
        threading.Thread(target=_loop, daemon=True).start()
