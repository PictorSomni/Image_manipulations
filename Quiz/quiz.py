"""Quiz : jeu de questions-réponses pour apprendre en s'amusant.

Webapp à part (port 8560), jouée en équipe ou en solo. Les questions
sont rédigées par Claude sur le Pi (hub-sync /claude, sans outils) ;
progression, révisions et questions déjà vues dans ~/quiz/state.json.
"""
import datetime
import json
import os
import random
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "Data"))
import hub_sync  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(HERE), "Mobile"))
import push  # noqa: E402

PORT = 8560
STATE = os.path.expanduser("~/quiz/state.json")
TEAM = "Ensemble"
SEEN_MAX = 400       # questions gardées pour éviter les répétitions
REVIEW_STEPS = [1, 3, 7, 30]  # jours avant chaque retour d'une ratée
DAILY_HOUR = 8       # heure de la question du jour
THEMES = ["Tout mélangé", "Histoire", "Géographie", "Sciences",
          "Nature et animaux", "Espace", "Corps humain", "Inventions",
          "Art et peinture", "Littérature", "Musique", "Cinéma",
          "Culture pop",
          "Langue française", "Mythologie", "Cuisine", "Sport",
          "Photographie", "Drone", "Santé",
          # Thèmes « utiles » au métier (retour user 2026-12-06).
          "Utile", "Design graphique", "Marketing",
          "Informatique"]
UTILE = {"Utile": "connaissances pratiques et directement applicables "
         "au métier de graphiste-photographe indépendant : design, "
         "photo, marketing, drone, dépannage informatique, un domaine "
         "différent par question",
         "Informatique": "dépannage et cours d'informatique : Windows, "
         "macOS, Linux, matériel PC, réseau, sauvegarde, sécurité, "
         "diagnostic de pannes courantes ; des questions qui servent "
         "en réparation chez un client ou à expliquer à un élève, et "
         "dans l'explication une piste concrète à creuser",
         "Design graphique": "design graphique pratique (typo, couleur, "
         "mise en page, impression, logiciels) utile au quotidien",
         "Marketing": "marketing pratique pour un petit indépendant "
         "(réseaux sociaux, prix, fidélisation, communication locale)",
         "Photographie": "photographie pratique (exposition, lumière, "
         "studio, retouche, impression) utile au quotidien"}
# Toutes les questions écrites, gardées pour être repiochées plus tard.
ARCHIVE = os.path.expanduser("~/quiz/archive.jsonl")
# Thèmes « cours » : fiche de référence jointe à la demande (retour user :
# réviser le certificat drone A1/A3 belge). Source : DGTA/EASA, 2026.
COURSES = {"Drone": (
    "Cours de télépilote, catégorie ouverte UE (règlement 2019/947), "
    "appliquée en Belgique (SPF Mobilité, DGTA). Base-toi sur ces règles "
    "et le contenu officiel de l'examen A1/A3 (météo, performances, "
    "facteurs humains, procédures, vie privée, sécurité aérienne) : "
    "120 m max au-dessus du sol, vol à vue (VLOS), jamais au-dessus de "
    "rassemblements, pas de largage. Classes C0 <250 g, C1 <900 g, "
    "C2 <4 kg, C3/C4 <25 kg. A1 : C0/C1, survol bref de personnes non "
    "impliquées toléré (à éviter en C1). A2 : C2, 30 m des personnes, "
    "5 m en mode basse vitesse, certificat A2 (examen au SPF, "
    "auto-formation pratique). A3 : C3/C4 et anciens drones <25 kg, "
    "150 m des zones habitées, commerciales, industrielles ou de "
    "loisirs. Catégorie spécifique : hors VLOS, >120 m ou >25 kg "
    "(STS-01, STS-02, SORA, LUC). Enregistrement exploitant obligatoire "
    "si >250 g ou caméra (gratuit, Drone Portal), numéro affiché sur "
    "le drone et dans le Remote ID, un seul État membre. Assurance RC "
    "obligatoire en Belgique. Âge minimum 16 ans (sauf jouets C0 ou "
    "supervision). Certificats A1/A3 et A2 valables 5 ans. Géozones "
    "(aéroports, prisons, sites nucléaires, domaines royaux) : vérifier "
    "la carte Droneguide de skeyes avant chaque vol, accès aux zones "
    "contrôlées via SkeyDrone DAA."),
    # Retour user : comprendre son corps pour mieux le préserver.
    "Santé": (
        "Santé au quotidien : comment fonctionne le corps et POURQUOI "
        "une habitude lui fait du bien ou du mal (expliquer le mécanisme, "
        "pas seulement la règle). Domaines : sucre et glycémie (pic, "
        "insuline, fringales, foie, stockage), alimentation (protéines, "
        "fibres, satiété, ultra-transformés, sel, graisses), poids et "
        "métabolisme, marche et activité physique (cœur, muscles, "
        "humeur), sommeil, stress et alimentation émotionnelle, "
        "dopamine et addictions (sucre, alcool, tabac, écrans), "
        "hydratation, cœur et tension, intestin et microbiote, cerveau. "
        "Uniquement le consensus scientifique actuel (OMS, études "
        "solides), chiffres concrets, ton bienveillant, sans "
        "culpabiliser ni faire peur, pas de conseil médical "
        "personnalisé."),
    # Retour user : enrichir son vocabulaire, trouver le mot.
    "Langue française": (
        "Vocabulaire avant tout : surtout des questions « quel mot "
        "correspond à cette définition ? » ou « que veut dire ce mot ? », "
        "avec des mots beaux, rares ou utiles à placer, variés d'une "
        "série à l'autre, les mauvaises réponses étant des mots réels "
        "proches. Aussi : "
        "origine des mots et expressions, sens exact de mots souvent "
        "mal employés, orthographe et accords piégeux, synonymes et "
        "antonymes, belgicismes. Dans l'explication, donne l'étymologie "
        "et un exemple de phrase.")}
LEVELS = ["Facile", "Accessible", "Moyen", "Corsé", "Difficile",
          "Expert", "Très expert", "Érudit", "Maître", "Légende"]
_lock = threading.Lock()


def _read():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"profiles": {}}


def _write(state):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(STATE + ".tmp", STATE)


def _profile(state, name):
    return state["profiles"].setdefault(name, {
        "points": 0, "good": 0, "bad": 0, "games": 0, "best_streak": 0,
        "best_game": 0, "seen": [], "review": []})


def _today():
    return datetime.date.today().isoformat()


def summary():
    state = _read()
    _profile(state, TEAM)
    return {"themes": THEMES, "levels": LEVELS, "team": TEAM,
            "profiles": {n: {k: p[k] for k in (
                "points", "good", "bad", "games", "best_streak",
                "best_game")} | {"mastered": p.get("mastered", 0),
                                 "review": sum(
                    r["due"] <= _today() for r in p["review"])}
                for n, p in state["profiles"].items()},
            "daily": state.get("daily")}


def _difficulty(level):
    if level >= 0:
        return f"Difficulté {level + 1}/10 ({LEVELS[level]})."
    # Aléatoire (retour user) : chaque élément a sa propre difficulté.
    return ("Difficulté variée : mélange au hasard de très simples à très "
            "pointues (1 à 10), et ajoute à chaque élément un champ "
            "\"level\" : sa difficulté de 1 à 10.")


def _item_level(item, level):
    if level >= 0:
        return level
    try:
        return max(0, min(int(item.get("level", 5)) - 1, len(LEVELS) - 1))
    except (TypeError, ValueError):
        return 4


def _topic(theme, what):
    if theme == THEMES[0]:
        return f"varié, un domaine différent par {what}"
    return UTILE.get(theme, theme)


def _from_archive(theme, kind, n, avoid):
    """Repioche jusqu'à n anciennes questions (hors vues récemment)."""
    try:
        with open(ARCHIVE, encoding="utf-8") as f:
            old = [json.loads(line) for line in f if line.strip()]
    except OSError:
        return []
    avoid = set(avoid)
    ok = {q["q"]: q for q in old if q.get("kind", "qcm") == kind
          and q.get("pick") == theme and q["q"] not in avoid}
    return random.sample(list(ok.values()), min(n, len(ok)))


def _ask(theme, level, n, avoid, kind="qcm"):
    # ponytail: 1/3 repioché dans l'archive, sans filtre de niveau.
    old = _from_archive(theme, kind, n // 3, avoid)
    if old:
        avoid = avoid + [q["q"] for q in old]
    return old + _ask_new(theme, level, n - len(old), avoid, kind)


def _ask_new(theme, level, n, avoid, kind="qcm"):
    if kind == "vf":
        return _ask_vf(theme, level, n, avoid)
    rule = (
        f"Tu écris {n} questions de quiz de culture générale en français "
        f"pour un couple qui veut apprendre en s'amusant. Thème : "
        f"{_topic(theme, 'question')}. "
        f"{_difficulty(level)} Faits exacts et "
        "vérifiables uniquement ; pas de question piège ni ambiguë ; les "
        "mauvaises réponses doivent être plausibles. Réponds UNIQUEMENT "
        "par un tableau JSON : [{\"theme\": domaine en 1 ou 2 mots, "
        "\"q\": question, \"good\": bonne réponse, \"bad\": [3 mauvaises "
        "réponses], \"hint\": indice qui aide sans donner la réponse, "
        "\"explain\": 2 ou 3 phrases qui expliquent la réponse et "
        "ajoutent une anecdote à retenir}].")
    return _parse(rule, avoid, theme, level, "qcm")


def _ask_vf(theme, level, n, avoid):
    rule = (
        f"Tu écris {n} affirmations de culture générale en français, à "
        "juger vrai ou faux, pour un couple qui veut apprendre en "
        f"s'amusant. Thème : "
        f"{_topic(theme, 'affirmation')}. "
        f"{_difficulty(level)} Environ moitié "
        "vraies, moitié fausses ; les fausses sont des idées reçues ou des "
        "erreurs plausibles, jamais des pièges de formulation. Réponds "
        "UNIQUEMENT par un tableau JSON : [{\"theme\": domaine en 1 ou 2 "
        "mots, \"q\": affirmation, \"true\": true ou false, "
        "\"explain\": 1 ou 2 phrases surprenantes qui rétablissent les "
        "faits}].")
    return _parse(rule, avoid, theme, level, "vf")


def _parse(rule, avoid, theme, level, kind):
    if theme in COURSES:
        rule += " Référence : " + COURSES[theme]
    if avoid:
        rule += " Questions déjà posées, à ne pas refaire : " + " | ".join(
            avoid[-150:])
    rule += (" Dans les textes, utilise les guillemets « », jamais de "
             "guillemets droits.")
    for attempt in range(2):  # JSON parfois cassé : un second essai
        text = hub_sync.ask_claude(rule)
        start = text.find("[")
        try:
            items = (json.JSONDecoder().raw_decode(text[start:])[0]
                     if start >= 0 else [])
            break
        except json.JSONDecodeError:
            if attempt:
                raise
    out = []
    for item in items:
        if kind == "vf":
            if "q" in item and isinstance(item.get("true"), bool):
                out.append({"pick": theme, "theme": item.get("theme") or theme,
                            "q": item["q"], "choices": ["Vrai", "Faux"],
                            "answer": 0 if item["true"] else 1, "hint": "",
                            "explain": item.get("explain", ""),
                            "level": _item_level(item, level)})
            continue
        try:
            choices = [str(item["good"])] + [str(b) for b in item["bad"][:3]]
        except (KeyError, TypeError):
            continue
        if len(set(choices)) != 4:
            continue
        random.shuffle(choices)
        out.append({"pick": theme, "theme": item.get("theme") or theme, "q": item["q"],
                    "choices": choices,
                    "answer": choices.index(str(item["good"])),
                    "hint": item.get("hint", ""),
                    "explain": item.get("explain", ""),
                    "level": _item_level(item, level)})
    try:
        with open(ARCHIVE, "a", encoding="utf-8") as f:
            for q in out:
                f.write(json.dumps(dict(q, kind=kind),
                                   ensure_ascii=False) + "\n")
    except OSError:
        pass
    return out


def questions(name, theme, level, n=10, kind="qcm"):
    level = int(level)  # -1 : aléatoire
    if level != -1:
        level = max(0, min(level, len(LEVELS) - 1))
    with _lock:
        state = _read()
        prof = _profile(state, name)
        avoid = [q for p in state["profiles"].values() for q in p["seen"]]
        # Thème choisi : seulement ses propres révisions (retour user).
        due = [r for r in prof["review"] if r["due"] <= _today() and (
            theme == THEMES[0] or r["q"].get("pick") == theme)]
    with _lock:  # pioche dans la réserve générée d'avance (retour user)
        state = _read()
        pool = state.setdefault("pool", {}).setdefault(
            f"{theme}|{kind}", [])
        ok = [q for q in pool if q["q"] not in avoid and (
            level == -1 or abs(q.get("level", 0) - level) <= 1)]
        random.shuffle(ok)
        out = ok[:n]
        taken = {q["q"] for q in out} | set(avoid)
        pool[:] = [q for q in pool if q["q"] not in taken]
        _write(state)
    if len(out) < n:  # réserve trop maigre : complément à la demande
        out += [q for q in _ask(theme, level, n - len(out),
                                avoid + [q["q"] for q in out], kind)
                if q["q"] not in avoid][:n - len(out)]
    _pool_wake.set()
    with _lock:  # vues dès l'envoi : le lot suivant ne les reprend pas
        state = _read()
        prof = _profile(state, name)
        prof["seen"] = (prof["seen"] + [q["q"] for q in out])[-SEEN_MAX:]
        _write(state)
    for r in random.sample(due, min(3, len(due))):  # révisions dues
        out.insert(random.randrange(len(out) + 1), dict(r["q"], review=True))
    return out


def answer(name, q, ok, streak, game_points):
    with _lock:
        state = _read()
        prof = _profile(state, name)
        prof["good" if ok else "bad"] += 1
        if ok:
            prof["points"] += 10 * (q.get("level", 0) + 1)
        prof["best_streak"] = max(prof["best_streak"], int(streak))
        prof["best_game"] = max(prof["best_game"], int(game_points))
        if q["q"] not in prof["seen"]:
            prof["seen"] = (prof["seen"] + [q["q"]])[-SEEN_MAX:]
        old = [r for r in prof["review"] if r["q"]["q"] == q["q"]]
        prof["review"] = [r for r in prof["review"] if r not in old]
        # Révision espacée : ratée → demain, puis 3, 7 et 30 jours si
        # elle est réussie à chaque retour.
        step = 0 if not ok else old[0].get("step", 0) + 1 if old else None
        if step == len(REVIEW_STEPS):
            prof["mastered"] = prof.get("mastered", 0) + 1
        if step is not None and step < len(REVIEW_STEPS):
            due = datetime.date.today() + datetime.timedelta(
                REVIEW_STEPS[step])
            prof["review"].append({"due": due.isoformat(), "step": step,
                                   "q": {k: v for k, v in q.items()
                                         if k != "review"}})
        _write(state)
    return summary()


def end_game(name):
    with _lock:
        state = _read()
        _profile(state, name)["games"] += 1
        _write(state)
    return summary()


POOL_LOW = 15        # en dessous : on régénère
POOL_HIGH = 30       # taille visée de la réserve par catégorie
_pool_wake = threading.Event()


def pool_loop():
    """Garde ~30 questions d'avance par thème et par type."""
    while True:
        for kind in ("qcm", "vf"):
            for theme in THEMES:
                key = f"{theme}|{kind}"
                with _lock:
                    state = _read()
                    have = state.get("pool", {}).get(key, [])
                    if len(have) >= POOL_LOW:
                        continue
                    avoid = [q for p in state["profiles"].values()
                             for q in p["seen"]] + [q["q"] for q in have]
                while len(have) < POOL_HIGH:
                    try:
                        new = _ask(theme, -1, 10, avoid, kind)
                    except Exception:
                        break
                    new = [q for q in new if q["q"] not in avoid]
                    if not new:
                        break
                    avoid += [q["q"] for q in new]
                    with _lock:
                        state = _read()
                        have = state.setdefault("pool", {}).setdefault(
                            key, [])
                        have += new
                        _write(state)
                    time.sleep(180)  # laisse la place au Hub
        _pool_wake.wait(3600)
        _pool_wake.clear()


def daily_loop():
    """Chaque matin, une question pour tous, annoncée par notification."""
    while True:
        try:
            today = _today()
            if (datetime.datetime.now().hour >= DAILY_HOUR
                    and (_read().get("daily") or {}).get("date") != today):
                # Rotation sur trois jours : drone, santé, mélangé
                # (retour user).
                theme = ("Drone", "Santé", THEMES[0])[
                    datetime.date.today().toordinal() % 3]
                qs = questions(TEAM, theme, 3, n=3)
                q = next(x for x in qs if not x.get("review"))
                with _lock:
                    state = _read()
                    state["daily"] = {"date": today, "q": q}
                    _write(state)
                push.send("Question du jour", q["q"])
        except Exception as exc:
            print(f"[Question du jour] {exc}", flush=True)
        time.sleep(600)


def _route(path):
    """Chemin sans préfixe (le quiz peut vivre sous /quiz-xxx/ via
    Funnel) ; None = dossier sans « / » final, à rediriger."""
    if "/api/" in path:
        return "/api/" + path.split("/api/")[-1]
    last = path.rsplit("/", 1)[-1]
    if last and "." not in last:
        return None
    return "/" + last


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _qsend(self, body, ctype, code=200):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _qjson(self, data, code=200):
        self._qsend(json.dumps(data, ensure_ascii=False).encode(),
                   "application/json", code)

    def do_GET(self):
        files = {"/": ("index.html", "text/html; charset=utf-8"),
                 "/icon.png": ("icon.png", "image/png"),
                 "/manifest.json": ("manifest.json", "application/json")}
        raw = self.path.split("?")[0]
        path = _route(raw)
        if path is None:  # /quiz-xxx sans « / » final : liens relatifs
            self.send_response(301)
            self.send_header("Location", raw + "/")
            self.end_headers()
            return
        if path == "/api/state":
            return self._qjson(summary())
        if path not in files:
            return self._qjson({"error": "inconnu"}, 404)
        name, ctype = files[path]
        with open(os.path.join(HERE, name), "rb") as f:
            self._qsend(f.read(), ctype)

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        try:
            data = json.loads(self.rfile.read(min(size, 100_000)))
            name = str(data.get("profile") or TEAM).strip()[:30] or TEAM
            route = _route(self.path.split("?")[0])
            if route == "/api/questions":
                themes = [str(t)[:60] for t in data.get("themes") or []
                          ] or [str(data.get("theme") or THEMES[0])[:60]]
                # Lot réparti au hasard entre les thèmes cochés.
                picks = random.choices(themes, k=10)
                out = []
                for t in set(picks):
                    out += questions(name, t, data.get("level", 0),
                                     n=picks.count(t),
                                     kind=data.get("kind", "qcm"))
                random.shuffle(out)
            elif route == "/api/answer":
                out = answer(name, data["q"], bool(data["ok"]),
                             data.get("streak", 0), data.get("points", 0))
            elif route == "/api/end":
                out = end_game(name)
            elif route == "/api/profile":
                with _lock:
                    state = _read()
                    _profile(state, name)
                    _write(state)
                out = summary()
            else:
                return self._qjson({"error": "inconnu"}, 404)
            self._qjson(out)
        except Exception as exc:
            self._qjson({"error": str(exc)}, 500)


if __name__ == "__main__":
    threading.Thread(target=daily_loop, daemon=True).start()
    threading.Thread(target=pool_loop, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
