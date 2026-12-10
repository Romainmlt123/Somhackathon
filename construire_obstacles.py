"""Construit data/obstacles.json : les obstacles fixes connus, pour pré-remplir la grille de l'agent au démarrage.

Trois couches, toutes dans le repère de data/village_map.json :
  1. Les murs des maisons, déduits de leur centre et de leur porte (repères mesurés). Dimensions relevées sur
     7 100 impacts de balayage : mur de la porte à 1,87 m du centre, les trois autres à 2,04 m, ouverture de 1,1 m.
  2. Les impacts des balayages des journaux, seulement quand la pose a été recalculée sur au moins 3 repères
     cohérents à 0,5 m près (aucune navigation à l'estime) : murs, clôtures, haies, arbres, bancs. Une case n'est
     retenue que si elle a reçu au moins 2 impacts. Les corps (habitants) sont ignorés.
  3. Le plan des organisateurs (Régles/carte village.png), recalé sur les repères mesurés (ajustement affine, résidu
     d'environ 2 pixels, soit 0,13 m) : la haie de la clairière (point 5), avec son ouverture sud et la haie basse qui
     barre l'intérieur, et les murs de la chapelle et de la cantine, porte laissée libre. Les journaux le confirment :
     le balayage de la démo du 10/12 (16 h 39) retrouve ces faces à moins de 0,5 m.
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

# ---- couche « plan » : points d'appui (pixels du plan) des repères mesurés, pour le recalage pixels <-> carte
APPUIS = {"campfire": (1205, 618), "chapel": (1003, 228), "canteen": (1407, 236), "board": (1128, 727),
          "h1": (987, 432), "h2": (1424, 432), "h3": (970, 557), "h4": (1440, 557), "h5": (996, 683),
          "h6": (1414, 683), "h7": (977, 809), "h8": (1433, 807), "h9": (987, 940), "h10": (1096, 920),
          "h11": (1205, 948), "h12": (1314, 928), "h13": (1424, 942)}
# Haie de la clairière (point 5), en pixels du plan (x0, x1, y0, y1) : bande extérieure x 1103-1312, y 128-337,
# faces intérieures x 1122 / 1293, y 152 / 316. Ouverture sud entre x 1184 et 1226 (2,6 m), face à la route du feu.
# La haie basse (x 1166-1248, y 287-299) barre l'intérieur juste derrière l'ouverture : on la contourne par un côté.
HAIES = {"haie nord": (1103, 1312, 128, 152), "haie ouest": (1103, 1122, 128, 337), "haie est": (1293, 1312, 128, 337),
         "haie sud-ouest": (1103, 1184, 316, 337), "haie sud-est": (1226, 1312, 316, 337),
         "haie basse": (1166, 1248, 287, 299)}
MARGE_HAIE = 0.15               # une case est une haie si son centre est à moins de 0,15 m de la haie
# Passages laissés libres (pixels du plan) : l'ouverture sud et le couloir juste derrière. Les impacts de balayage y
# tombent sur le bord des haies mais, arrondis à la case de 0,5 m, ils refermaient l'ouverture sur la grille.
PASSAGES = {"ouverture de la clairière": (1188, 1222, 300, 350)}
# Grands bâtiments : murs relevés sur le plan (toit moins un débord d'environ 0,4 m, confirmé par les balayages).
# (demi-largeur, distance du mur du fond au centre) ; la façade passe par la porte.
BATIMENTS = {"chapel": (3.35, 4.75), "canteen": (4.38, 3.3)}
EPAISSEUR_MUR = 0.3             # une case est un mur si son centre est à moins de 0,3 m de la ligne du mur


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


# ---- recalage affine pixels <-> carte (moindres carrés, sans numpy)
def _affine(src, dst):
    """Coefficients (a, b, c) pour chaque coordonnée de sortie : dst ≈ a·sx + b·sy + c."""
    def resoudre(A, y):
        m = [row[:] + [v] for row, v in zip(A, y)]
        for i in range(3):
            p = max(range(i, 3), key=lambda r: abs(m[r][i]))
            m[i], m[p] = m[p], m[i]
            for r in range(3):
                if r != i:
                    f = m[r][i] / m[i][i]
                    m[r] = [a - f * b for a, b in zip(m[r], m[i])]
        return [m[i][3] / m[i][i] for i in range(3)]
    rows = [(s[0], s[1], 1.0) for s in src]
    AtA = [[sum(r[i] * r[j] for r in rows) for j in range(3)] for i in range(3)]
    return [resoudre(AtA, [sum(r[i] * d[k] for r, d in zip(rows, dst)) for i in range(3)]) for k in range(2)]


def recalage(L):
    """(carte -> pixels, pixels -> carte, résidu max en pixels) à partir des points d'appui présents sur la carte."""
    refs = [r for r in APPUIS if r in L]
    monde = [(L[r]["x"], L[r]["y"]) for r in refs]
    pix = [APPUIS[r] for r in refs]
    vers_pix, vers_monde = _affine(monde, pix), _affine(pix, monde)
    def m2p(p):
        return tuple(k[0] * p[0] + k[1] * p[1] + k[2] for k in vers_pix)
    def p2m(p):
        return tuple(k[0] * p[0] + k[1] * p[1] + k[2] for k in vers_monde)
    residu = max(math.dist(m2p(w), q) for w, q in zip(monde, pix))
    return m2p, p2m, residu


def _dist_rect(p, r):
    """Distance d'un point à un rectangle (x0, x1, y0, y1), nulle à l'intérieur."""
    dx = max(r[0] - p[0], 0.0, p[0] - r[1])
    dy = max(r[2] - p[1], 0.0, p[1] - r[3])
    return math.hypot(dx, dy)


def haies_clairiere(L):
    """Cases de la haie de la clairière (et de la haie basse intérieure), d'après le plan recalé."""
    m2p, p2m, _ = recalage(L)
    echelle = math.dist(m2p((0.0, 0.0)), m2p((1.0, 0.0)))          # pixels par mètre
    coins = [p2m((x, y)) for r in HAIES.values() for x in r[:2] for y in r[2:]]
    lo, hi = cell((min(c[0] for c in coins) - 1, min(c[1] for c in coins) - 1)), \
        cell((max(c[0] for c in coins) + 1, max(c[1] for c in coins) + 1))
    cases = set()
    for cx in range(lo[0], hi[0] + 1):
        for cy in range(lo[1], hi[1] + 1):
            q = m2p(((cx + 0.5) * PAS, (cy + 0.5) * PAS))
            if any(_dist_rect(q, r) <= MARGE_HAIE * echelle for r in HAIES.values()):
                cases.add((cx, cy))
    return cases


def contour_batiment(L, ref):
    """Segments des murs d'un grand bâtiment (repère de la carte), ouverture de porte exclue. [] si inconnu."""
    c, d = L.get(ref), L.get("d-" + ref)
    if not c or not d or ref not in BATIMENTS:
        return []
    demi, fond = BATIMENTS[ref]
    a = math.atan2(d["x"] - c["x"], d["y"] - c["y"])
    fu, fv = (math.sin(a), math.cos(a)), (math.cos(a), -math.sin(a))     # u vers la porte, v le long de la façade
    face = math.hypot(d["x"] - c["x"], d["y"] - c["y"])
    def pt(u, v):
        return (c["x"] + u * fu[0] + v * fv[0], c["y"] + u * fu[1] + v * fv[1])
    return [(pt(-fond, -demi), pt(-fond, demi)), (pt(-fond, demi), pt(face, demi)), (pt(-fond, -demi), pt(face, -demi)),
            (pt(face, -demi), pt(face, -DEMI_OUVERTURE)), (pt(face, DEMI_OUVERTURE), pt(face, demi))]


def _dist_seg(p, a, b):
    ex, ey = b[0] - a[0], b[1] - a[1]
    n = ex * ex + ey * ey
    u = 0.0 if n == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * ex + (p[1] - a[1]) * ey) / n))
    return math.dist(p, (a[0] + u * ex, a[1] + u * ey))


def murs_batiments(L):
    cases = set()
    for ref in BATIMENTS:
        segs = contour_batiment(L, ref)
        if not segs:
            continue
        xs = [p[0] for s in segs for p in s]
        ys = [p[1] for s in segs for p in s]
        lo, hi = cell((min(xs) - 1, min(ys) - 1)), cell((max(xs) + 1, max(ys) + 1))
        for cx in range(lo[0], hi[0] + 1):
            for cy in range(lo[1], hi[1] + 1):
                p = ((cx + 0.5) * PAS, (cy + 0.5) * PAS)
                if any(_dist_seg(p, a, b) <= EPAISSEUR_MUR for a, b in segs):
                    cases.add((cx, cy))
    return cases


def formes_plan(L):
    """Les obstacles de la couche « plan » en segments (repère de la carte) : contour de chaque haie et murs des
    grands bâtiments. Sert au simulateur des tests, qui reproduit ainsi le terrain de la grille pré-remplie."""
    _, p2m, _ = recalage(L)
    segs = []
    for x0, x1, y0, y1 in HAIES.values():
        c = [p2m(p) for p in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
        segs += [(c[i], c[(i + 1) % 4]) for i in range(4)]
    for ref in BATIMENTS:
        segs += contour_batiment(L, ref)
    return segs


def impacts_surs(L, fichiers):
    L = {r: v for r, v in L.items() if not v.get("approx")}         # repères inscrits à l'estime : pas assez sûrs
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
    haies, batiments = haies_clairiere(L), murs_batiments(L)
    portes = [(v["x"], v["y"]) for v in L.values() if v["kind"] == "door"]
    m2p, _, residu = recalage(L)
    def porte(c):
        p = ((c[0] + 0.5) * PAS, (c[1] + 0.5) * PAS)
        return any(math.dist(p, q) < DEGAGEMENT_PORTE for q in portes)
    def passage(c):
        q = m2p(((c[0] + 0.5) * PAS, (c[1] + 0.5) * PAS))
        return any(_dist_rect(q, r) == 0 for r in PASSAGES.values())
    # la haie relevée sur le plan fait foi : un passage n'efface que les impacts et les murs voisins, jamais la haie
    cases = sorted({c for c in maisons | impacts | batiments if not porte(c) and not passage(c)}
                   | {c for c in haies if not porte(c)})
    sortie = {"pas": PAS, "source": f"{len(fichiers)} journaux, {balayages} balayages sûrs ; murs de "
              f"{sum(1 for v in L.values() if v['kind'] == 'house')} maisons ; plan recalé à {residu:.1f} px près "
              f"(haie de la clairière, chapelle, cantine)", "cases": [list(c) for c in cases]}
    (ROOT / "data" / "obstacles.json").write_text(json.dumps(sortie, ensure_ascii=False))
    print(f"{len(cases)} cases ({len(maisons)} murs de maisons, {len(impacts)} impacts sûrs, {balayages} balayages, "
          f"{len(haies)} haies, {len(batiments)} murs de chapelle et cantine ; recalage {residu:.1f} px)")


if __name__ == "__main__":
    main()
