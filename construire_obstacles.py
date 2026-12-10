"""Construit data/obstacles.json : les obstacles fixes connus, pour pré-remplir la grille de l'agent au démarrage.

Deux couches, toutes deux dans le repère de data/village_map.json :
  1. Les murs des maisons, déduits de leur centre et de leur porte (repères mesurés). Dimensions relevées sur
     7 100 impacts de balayage : mur de la porte à 1,87 m du centre, les trois autres à 2,04 m, ouverture de 1,1 m.
  2. Les impacts des balayages des journaux, seulement quand la pose a été recalculée sur au moins 3 repères
     cohérents à 0,5 m près (aucune navigation à l'estime) : murs, clôtures, haies, arbres, bancs. Une case n'est
     retenue que si elle a reçu au moins 2 impacts. Les corps (habitants) sont ignorés.
Les abords de chaque porte restent libres. La grille donne à ces cases une confiance qu'un rayon libre fait baisser :
une case fausse s'efface d'elle-même en jeu.

    .venv/bin/python construire_obstacles.py [journaux...]      (défaut : traces/*.jsonl)
"""
import glob
import json
import math
import sys
from collections import Counter
from pathlib import Path

from village.geometry import local_to_world, polar_to_local, solve_pose
from village.grid import PAS, cell, ray

ROOT = Path(__file__).parent
MUR_PORTE, MUR_AUTRES, DEMI_OUVERTURE = 1.87, 2.04, 0.55
DEGAGEMENT_PORTE = 0.9          # rayon laissé libre autour de chaque porte (m)
TYPES = {"wall", "fence", "tree", "prop"}


def murs_maisons(L):
    cases = set()
    for h, c in L.items():
        d = L.get("d-" + h)
        if c["kind"] != "house" or not d:
            continue
        a = math.atan2(d["x"] - c["x"], d["y"] - c["y"])
        fu, fv = (math.sin(a), math.cos(a)), (math.cos(a), -math.sin(a))     # u vers la porte, v le long du mur
        def pt(u, v):
            return (c["x"] + u * fu[0] + v * fv[0], c["y"] + u * fu[1] + v * fv[1])
        n = int(2 * MUR_AUTRES / (PAS / 2))
        for i in range(n + 1):
            v = -MUR_AUTRES + i * PAS / 2                         # le long du fond et de la façade
            u = -MUR_AUTRES + i * (MUR_PORTE + MUR_AUTRES) / n    # le long des côtés
            cases.add(cell(pt(-MUR_AUTRES, v)))                   # fond
            cases.add(cell(pt(u, MUR_AUTRES)))                    # côtés
            cases.add(cell(pt(u, -MUR_AUTRES)))
            if abs(v) > DEMI_OUVERTURE:
                cases.add(cell(pt(MUR_PORTE, v)))                 # façade, sauf l'ouverture
    return cases


def impacts_surs(L, fichiers):
    compte, balayages = Counter(), 0
    for f in fichiers:
        vis = {}
        for ligne in open(f, encoding="utf-8"):
            if '"ev": "in"' not in ligne and '"ev":"in"' not in ligne:
                continue
            e = json.loads(ligne)
            t, now, d = e.get("type"), e["t"], e.get("data") or {}
            if t == "snapshot":
                vis = {o["ref"]: (o, now) for o in d.get("visible", [])}
            elif t == "vision":
                for o in d.get("entered", []) + d.get("updated", []):
                    vis[o["ref"]] = (o, now)
                for r in d.get("left", []):
                    vis.pop(r, None)
            elif t == "scan":
                known = [o for o, tt in vis.values() if o["ref"] in L and now - tt < 0.25 and "distance_m" in o]
                if len(known) < 3:
                    continue
                pairs = [((L[o["ref"]]["x"], L[o["ref"]]["y"]), polar_to_local(o["bearing_deg"], o["distance_m"]))
                         for o in known]
                pose = solve_pose(pairs)
                if max(math.dist(local_to_world(p, pose), xy) for xy, p in pairs) > 0.5:
                    continue
                balayages += 1
                x, y, th = pose
                for i, (dist, kind) in enumerate(zip(d["distances_m"], d["kinds"])):
                    if dist is not None and kind in TYPES:
                        dx, dy = ray(th + d["from_deg"] + (i + 0.5) * d["step_deg"])
                        compte[cell((x + (dist + 0.1) * dx, y + (dist + 0.1) * dy))] += 1
    return {c for c, n in compte.items() if n >= 2}, balayages


def main():
    fichiers = sys.argv[1:] or sorted(glob.glob(str(ROOT / "traces" / "*.jsonl")))
    L = json.loads((ROOT / "data" / "village_map.json").read_text())["landmarks"]
    maisons = murs_maisons(L)
    impacts, balayages = impacts_surs(L, fichiers)
    portes = [(v["x"], v["y"]) for v in L.values() if v["kind"] == "door"]
    def libre(c):
        p = ((c[0] + 0.5) * PAS, (c[1] + 0.5) * PAS)
        return any(math.dist(p, q) < DEGAGEMENT_PORTE for q in portes)
    cases = sorted(c for c in maisons | impacts if not libre(c))
    sortie = {"pas": PAS, "source": f"{len(fichiers)} journaux, {balayages} balayages sûrs ; murs de "
              f"{sum(1 for v in L.values() if v['kind'] == 'house')} maisons", "cases": [list(c) for c in cases]}
    (ROOT / "data" / "obstacles.json").write_text(json.dumps(sortie, ensure_ascii=False))
    print(f"{len(cases)} cases ({len(maisons)} murs de maisons, {len(impacts)} impacts sûrs, {balayages} balayages)")


if __name__ == "__main__":
    main()
