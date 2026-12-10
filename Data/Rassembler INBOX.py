# -*- coding: utf-8 -*-
"""
Rassemble les sous-dossiers d'une commande INBOX en un dossier par taille :
« x16__tirage-photo-10x15__no-option/IMG_1.jpg » → « 10x15/16X_IMG_1.jpg ».

Les fichiers sont déplacés (jamais écrasés : suffixe _2, _3… si besoin) et
les sous-dossiers INBOX vidés sont retirés.

Variable d'environnement :
  FOLDER_PATH — dossier de la commande (défaut : répertoire du script).
"""


import os
import re
from pathlib import Path

INBOX_DIR = re.compile(r"^\s*x\s*(\d+)\s*_+.*?(\d+\s*x\s*\d+)", re.I)


def parse(name):
    """(nombre, taille) d'un dossier INBOX, ou None."""
    m = INBOX_DIR.match(name)
    return ((int(m.group(1)), re.sub(r"\s", "", m.group(2).lower()))
            if m else None)


assert parse("x16__tirage-photo-10x15__no-option") == (16, "10x15")
assert parse("x1__tirage-photo-13x18__no-option") == (1, "13x18")
assert parse("10x15") is None
assert parse("X12_tirage-photo-13 x 18") == (12, "13x18")


def _free(path):
    n = 2
    out = path
    while out.exists():
        out = path.with_name(f"{path.stem}_{n}{path.suffix}")
        n += 1
    return out


if __name__ == "__main__":
    root = Path(os.environ.get("FOLDER_PATH",
                               str(Path(__file__).resolve().parent)))
    moved = 0
    # Dossier de commande ou son parent (zip « inbox.photo_order… »
    # décompressé) : les deux marchent.
    subs = [p for p in root.iterdir() if p.is_dir()]
    if not any(parse(p.name) for p in subs):
        subs = [q for p in subs for q in p.iterdir() if q.is_dir()]
    for sub in sorted(subs):
        info = parse(sub.name)
        if not info:
            if sub.name.lower() != sub.name.lower().replace("x", "", 1):
                print(f"[?] ignoré : {sub.name}")
            continue
        count, size = info
        dest = sub.parent / size
        dest.mkdir(exist_ok=True)
        # rglob : certaines commandes ont un niveau de dossier en plus.
        for f in sorted(sub.rglob("*")):
            if f.is_file() and not f.name.startswith("."):
                f.rename(_free(dest / f"{count}X_{f.name}"))
                moved += 1
        try:
            for d in sorted(sub.rglob("*"), reverse=True):
                d.rmdir() if d.is_dir() else None
            sub.rmdir()
        except OSError:
            print(f"[!] {sub.name} pas vide, laissé en place")
    print(f"{moved} fichier(s) rassemblé(s)")
