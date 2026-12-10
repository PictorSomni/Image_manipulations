# -*- coding: utf-8 -*-
"""Lendemain d'une location de borne : tâche « Préparer les photos de la
borne » (À faire) avec les infos de la location. Lancé chaque matin par
cron ; ~/.borne_taches.json retient les locations déjà traitées."""

import datetime
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "Data"))
import hub_sync  # noqa: E402

LOCATION = "23f887c8-202a-4e37-91e1-812a4a6c7472"
STATE = os.path.expanduser("~/.borne_taches.json")


def _call(tool, args):
    out = hub_sync.tasks_call(tool, args)
    if out.startswith("Erreur"):
        raise RuntimeError(out)
    return json.loads(out)


def main():
    first = not os.path.exists(STATE)
    done = set() if first else set(json.load(open(STATE)))
    today = datetime.date.today()
    rows = _call("notion-query-data-sources", {"data": {
        "data_source_url": f"collection://{LOCATION}"}})["results"]
    for r in rows:
        start = (r.get("date:Date:start") or "")[:10]
        if (not start or r["url"] in done
                or not any("borne" in o.lower()
                           for o in r.get("Objets") or [])):
            continue
        day = datetime.date.fromisoformat(start)
        if day >= today:
            continue
        # ponytail: 1er passage = on marque le passé sans créer de tâche.
        if not first and (today - day).days <= 7:
            notes = "\n".join(f"- {k} : {v}" for k, v in (
                ("Location", r.get("Nom")), ("Date", start),
                ("Objets", ", ".join(r.get("Objets") or [])),
                ("Téléphone", r.get("Téléphone")),
                ("E-mail", r.get("Email")), ("État", r.get("Etat"))) if v)
            props = {"Demande": "Préparer les photos de la borne – "
                     + (r.get("Nom") or ""), "Etat": "À faire",
                     "date:Deadline:start": today.isoformat()}
            if r.get("Téléphone"):
                props["Téléphone"] = r["Téléphone"]
            if r.get("Email"):
                props["E-mail"] = r["Email"]
            _call("notion-create-pages", {"pages": [
                {"properties": props, "content": notes}]})
            print("Tâche créée :", r.get("Nom"))
        done.add(r["url"])
    json.dump(sorted(done), open(STATE, "w"))


if __name__ == "__main__":
    main()
