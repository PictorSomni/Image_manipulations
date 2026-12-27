#!/usr/bin/env python3
"""Position de Charles, demandée par Claude quand la question l'exige.

pictor-ou                       position de l'appareil ouvert
pictor-ou --autour restaurant   + lieux proches (OpenStreetMap)
Types : restaurant, cafe, bakery, pharmacy, supermarket, toilets, fuel…
--a LAT,LON : partir d'un point donné, sans demander au téléphone.

PictorSomni doit être ouvert, en https. Rien n'est gardé : échange par
fichiers en mémoire vive, effacés ensuite. OpenStreetMap ne reçoit
qu'une position arrondie (environ 100 m), sans nom.
"""
import argparse
import json
import math
import os
import secrets
import sys
import time
import urllib.parse
import urllib.request

DIR = f"/run/user/{os.getuid()}/pictor_ou"
REQ, REP = os.path.join(DIR, "req"), os.path.join(DIR, "rep")
OSM = "https://overpass-api.de/api/interpreter"


def ask(wait=25):
    """Réponses des appareils ouverts (4 s de plus après la première)."""
    os.makedirs(DIR, mode=0o700, exist_ok=True)
    rid, got = secrets.token_hex(6), []
    try:
        if os.path.exists(REP):
            os.remove(REP)
        with open(REQ, "w", encoding="utf-8") as f:
            f.write(rid)
        end = time.time() + wait
        while time.time() < end:
            time.sleep(.3)
            if not os.path.exists(REP):
                continue
            with open(REP, encoding="utf-8") as f:
                new = [json.loads(x) for x in f if x.endswith("\n")]
            new = [r for r in new if r.get("id") == rid]
            if len(new) > len(got):
                if any("lat" in r for r in new) and \
                        not any("lat" in r for r in got):
                    end = min(end, time.time() + 4)
                got = new
    finally:
        for p in (REQ, REP):
            if os.path.exists(p):
                os.remove(p)
    return got


def around(lat, lon, kind, radius):
    a, o = round(lat, 3), round(lon, 3)
    r = radius + 100  # marge de l'arrondi
    q = "[out:json][timeout:20];(" + "".join(
        f'nwr["{k}"="{kind}"](around:{r},{a},{o});'
        for k in ("amenity", "shop", "tourism")) + ");out center 200;"
    req = urllib.request.Request(
        OSM, urllib.parse.urlencode({"data": q}).encode(),
        {"User-Agent": "pictor-ou/1.0"})
    with urllib.request.urlopen(req, timeout=30) as f:
        els = json.load(f)["elements"]
    out = []
    for e in els:
        t, c = e.get("tags", {}), e.get("center", e)
        dx = (c["lon"] - lon) * 111320 * math.cos(math.radians(lat))
        dy = (c["lat"] - lat) * 111320
        d = math.hypot(dx, dy)
        if d <= radius:
            way = "nord nord-est est sud-est sud sud-ouest ouest " \
                "nord-ouest".split()[
                    round(math.degrees(math.atan2(dx, dy)) / 45) % 8]
            out.append((d, way, t))
    return sorted(out, key=lambda x: x[0])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--autour")
    ap.add_argument("--rayon", type=int, default=1000)
    ap.add_argument("--a")
    a = ap.parse_args()
    if a.autour and not a.autour.replace("_", "").isalnum():
        ap.error("type de lieu invalide")
    if a.a:
        lat, lon = map(float, a.a.split(","))
    else:
        got = ask()
        for r in got:
            print(r["dev"], "Live" if r["live"] else "",
                  r.get("err") or f"{r['lat']:.5f},{r['lon']:.5f} "
                  f"à {r['acc']:.0f} m près")
        ok = [r for r in got if "lat" in r]
        if not ok:
            sys.exit("Pas de position (PictorSomni ouvert ? autorisée ?)")
        # Le Live d'abord (c'est lui qui parle), puis le plus précis.
        best = min(ok, key=lambda r: (not r["live"], r["acc"]))
        lat, lon = best["lat"], best["lon"]
    if a.autour:
        for d, way, t in around(lat, lon, a.autour, a.rayon)[:25]:
            print(f"{d:.0f} m {way} | " + " | ".join(
                t[k] for k in ("name", "cuisine", "opening_hours",
                               "addr:street", "addr:housenumber")
                if k in t))
        print("© OpenStreetMap ; distances à vol d'oiseau")


if __name__ == "__main__":
    main()
