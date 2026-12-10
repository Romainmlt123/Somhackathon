"""Navigation dans le vrai plan du village : clairière close de haies, chapelle et cantine, repères inscrits à l'estime.

Tests rapides : WorldMap (inscription à l'estime, repères approximatifs), géométrie « dedans », grille pré-remplie.
Tests lents (simulateur, plusieurs dizaines de secondes) : le terrain du simulateur reproduit la couche « plan » de
construire_obstacles.py (haies, murs de la chapelle et de la cantine) dans le repère de data/village_map.json, et la
grille de l'agent est pré-remplie avec data/obstacles.json, comme en partie.
"""
import asyncio
import json
import math
import time
from pathlib import Path
from types import SimpleNamespace

import construire_obstacles as co
from tests.harness import Env, make_brain, run, until
from tests.sim import Sim
from village.body import Body
from village.geometry import world_to_polar
from village.grid import PAS, Grid, cell
from village.state import GameState
from village.worldmap import WorldMap

ROOT = Path(__file__).parent.parent
CARTE = json.loads((ROOT / "data" / "village_map.json").read_text())
L = CARTE["landmarks"]
OBSTACLES = ROOT / "data" / "obstacles.json"
# Positions relevées dans les journaux du 10/12 (pierre et bancs de la clairière, absents de la carte)
PIERRE = (2.07, 34.28)
BANCS_CLAIRIERE = {"bench-den-1": (-0.55, 34.31), "bench-den-2": (0.02, 35.9), "bench-den-3": (1.45, 36.8),
                   "bench-den-4": (3.12, 36.65), "bench-den-5": (4.35, 35.52)}


def vu(ref, kind, pose, pt, **extra):
    b, d = world_to_polar(pt, pose)
    return {"ref": ref, "kind": kind, "bearing_deg": b, "distance_m": d, **extra}


def carte(*refs):
    w = WorldMap()
    w.landmarks = {r: dict(L[r]) for r in refs}
    return w


# ------------------------------------------------------------ WorldMap : inscription à l'estime
def test_repere_neuf_inscrit_a_l_estime_si_la_pose_est_fraiche():
    w = carte("h2", "d-h2", "h4")
    pose = (3.0, 27.0, 10.0)
    w.observe([vu(r, L[r]["kind"], pose, (L[r]["x"], L[r]["y"])) for r in ("h2", "d-h2", "h4")], now=100.0)
    assert w.fixed and w.fix2_t == 100.0
    # dans la clairière : plus aucun repère connu en vue, seulement la pierre (1,5 s après le recalage)
    w.observe([vu("stone", "stone", pose, PIERRE)], now=101.5)
    s = w.landmarks["stone"]
    assert s["approx"] and math.dist((s["x"], s["y"]), PIERRE) < 0.05
    # trop tard : un banc vu 4 s après le dernier recalage n'est pas inscrit
    w.observe([vu("bench-den-1", "bench", pose, BANCS_CLAIRIERE["bench-den-1"])], now=104.0)
    assert "bench-den-1" not in w.landmarks


def test_pas_d_inscription_pendant_un_pivot_ni_cap_perdu():
    w = carte("h2", "d-h2")
    pose = (3.0, 27.0, 10.0)
    w.observe([vu(r, L[r]["kind"], pose, (L[r]["x"], L[r]["y"])) for r in ("h2", "d-h2")], now=100.0)
    w.pending_turns = 1
    w.observe([vu("stone", "stone", pose, PIERRE)], now=100.5)
    assert "stone" not in w.landmarks
    w.pending_turns = 0
    w.heading_lost()
    w.observe([vu("stone", "stone", pose, PIERRE)], now=100.6)
    assert "stone" not in w.landmarks


def test_repere_approximatif_ne_degrade_pas_la_localisation():
    w = carte("h2", "d-h2", "h4")
    w.landmarks["stone"] = {"x": PIERRE[0] + 1.0, "y": PIERRE[1] - 0.8, "kind": "stone", "approx": True}   # faux de 1,3 m
    vrai = (2.5, 29.0, -20.0)
    vus = [vu(r, L[r]["kind"], vrai, (L[r]["x"], L[r]["y"])) for r in ("h2", "d-h2", "h4")]
    w.observe(vus + [vu("stone", "stone", vrai, PIERRE)], now=50.0)
    # la pose vient des seuls repères sûrs, et la pierre, vue avec eux, devient sûre et juste
    assert math.dist(w.pose[:2], vrai[:2]) < 0.01 and abs(w.pose[2] - vrai[2]) < 0.1
    assert "approx" not in w.landmarks["stone"] and math.dist(w.xy("stone"), PIERRE) < 0.01


def test_reperes_approximatifs_servent_faute_de_mieux():
    w = carte("h2")
    w.landmarks["stone"] = {"x": PIERRE[0], "y": PIERRE[1], "kind": "stone", "approx": True}
    w.landmarks["bench-den-3"] = {"x": 1.45, "y": 36.8, "kind": "bench", "approx": True}
    w.pose, w.fixed, w.fix2_t = (0.0, 0.0, 0.0), True, 0.0          # pose ancienne, à l'estime
    vrai = (2.0, 31.0, 5.0)
    w.observe([vu("stone", "stone", vrai, PIERRE), vu("bench-den-3", "bench", vrai, (1.45, 36.8)),
               vu("bench-den-5", "bench", vrai, BANCS_CLAIRIERE["bench-den-5"])], now=500.0)
    assert math.dist(w.pose[:2], vrai[:2]) < 0.01                   # recalée sur les repères approximatifs
    assert "bench-den-5" not in w.landmarks                         # mais rien de neuf inscrit sur cette base


def test_carte_sauvee_garde_la_marque_approx(tmp_path):
    w = WorldMap(tmp_path / "carte.json")
    w.landmarks = {"stone": {"x": 2.0, "y": 34.0, "kind": "stone", "approx": True}}
    w.save(force=True)
    assert WorldMap(tmp_path / "carte.json").landmarks["stone"]["approx"] is True


# ------------------------------------------------------------ dedans / dehors
def corps(pose):
    w = WorldMap()
    w.landmarks = {r: dict(v) for r, v in L.items()}
    w.pose, w.fixed = pose, True
    return Body(SimpleNamespace(state=GameState(w)))


def test_dedans_chapelle_cantine_et_maison():
    # positions réelles de la démo du 10/12 : 1,1 m derrière la porte, jugées « dehors » par l'ancien critère
    assert corps((-10.0, 27.37, 0)).inside("chapel")
    assert corps((15.86, 34.69, 0)).inside("canteen")
    assert corps((L["chapel"]["x"], L["chapel"]["y"], 0)).inside("chapel")
    assert corps((L["h5"]["x"], L["h5"]["y"], 0)).inside("h5")
    for ref in ("chapel", "canteen", "h5"):
        d, c = L["d-" + ref], L[ref]
        ux, uy = d["x"] - c["x"], d["y"] - c["y"]
        n = math.hypot(ux, uy)
        dehors = (d["x"] + ux / n, d["y"] + uy / n, 0)              # 1 m devant la porte
        assert not corps(dehors).inside(ref) and not corps((d["x"], d["y"], 0)).inside(ref)
    assert not corps((L["chapel"]["x"] + 4.0, L["chapel"]["y"], 0)).inside("chapel")    # à côté du mur latéral


# ------------------------------------------------------------ grille pré-remplie
def test_grille_contourne_la_haie_par_l_ouverture_sud():
    g = Grid()
    assert g.charger(OBSTACLES) > 1000
    _, p2m, residu = co.recalage(L)
    assert residu < 4                                               # pixels du plan (0,06 m par pixel)
    ouverture = p2m((1205, 327))
    for but in ("d-chapel", "d-canteen"):
        cible = (L[but]["x"], L[but]["y"])
        assert not g.line_free(PIERRE, cible)                       # tout droit : à travers la haie
        chemin = g.plan(PIERRE, cible, tol=0.5, limit=20000)
        assert math.dist(chemin[-1], cible) < 0.6
        assert not any(cell(p) in g.walls for p in chemin)
        assert min(math.dist(p, ouverture) for p in chemin) < 1.0   # par l'ouverture sud
    # et depuis la route, on entre dans la clairière jusqu'à la pierre
    chemin = g.plan(p2m((1205, 378)), PIERRE, tol=1.0, limit=20000)
    assert math.dist(chemin[-1], PIERRE) < 1.1


def test_couche_plan_haie_et_batiments():
    haies, murs = co.haies_clairiere(L), co.murs_batiments(L)
    m2p, p2m, _ = co.recalage(L)
    centre = lambda c: ((c[0] + 0.5) * PAS, (c[1] + 0.5) * PAS)
    # les quatre côtés de la haie, et une ouverture d'au moins 2 m au sud
    for px in [(1112, 240), (1302, 240), (1205, 140), (1140, 327), (1270, 327)]:
        assert cell(p2m(px)) in haies, px
    for px in [(1196, 327), (1205, 327), (1214, 327)]:
        assert cell(p2m(px)) not in haies, px
    # la porte de la chapelle et de la cantine reste libre, les murs latéraux sont pleins
    for ref in ("chapel", "canteen"):
        assert cell((L["d-" + ref]["x"], L["d-" + ref]["y"])) not in murs
        assert len([c for c in murs if math.dist(centre(c), (L[ref]["x"], L[ref]["y"])) < 7]) > 40


def test_waypoint_dans_un_couloir_etroit_vise_devant():
    g = Grid()
    for i in range(-10, 30):                    # couloir de 1,5 m de large le long de x, murs en y = -0.75 et +0.75
        g._set(cell((i * 0.25, -0.9)), 8)
        g._set(cell((i * 0.25, 0.9)), 8)
    chemin = g.plan((0.0, 0.2), (8.0, 0.2), tol=0.3)
    for x in (0.6, 1.2, 2.0, 3.1):              # le chemin a été planifié en x = 0 ; l'habitant a avancé depuis
        wp = g.waypoint((x, 0.3), chemin)
        assert wp[0] > x + 0.4, (x, wp)          # toujours devant, jamais un point du chemin derrière soi


# ------------------------------------------------------------ simulateur : le vrai plan
class SimVillage(Sim):
    """Le village réel : haies de la clairière, murs de la chapelle et de la cantine (couche « plan »), repères de
    data/village_map.json, pierre et bancs de la clairière à leur position relevée. Pas de mur de maison."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.houses, self.benches, self.persons = [], {}, {}
        self.murs = [(a[0], a[1], b[0], b[1]) for a, b in co.formes_plan(L)]
        self.objets = [(r, v["kind"], (v["x"], v["y"]), {k: v[k] for k in ("name", "of") if k in v})
                       for r, v in L.items() if not v.get("approx") and r != "stone"]
        self.objets += [("stone", "stone", PIERRE, {})]
        self.objets += [(r, "bench", p, {}) for r, p in BANCS_CLAIRIERE.items()]
        self.props = [(PIERRE[0], PIERRE[1], 0.9, "prop")]
        self.props += [(p[0], p[1], 0.55, "prop") for r, p in BANCS_CLAIRIERE.items()]
        self.props += [(v["x"], v["y"], 0.5, "prop") for r, v in L.items() if v["kind"] in ("bench", "campfire")]
        self.static = {"stone": PIERRE}

    def obstacles(self):
        return self.murs, self.props

    def visible_now(self):
        out, rng = {}, self.vrange()
        for ref, kind, pos, extra in self.objets:
            dx, dy = pos[0] - self.x, pos[1] - self.y
            d = math.hypot(dx, dy)
            b = (math.degrees(math.atan2(dx, dy)) - self.heading + 180) % 360 - 180
            if d > rng or abs(b) > 60:
                continue
            t, _ = self.ray_to(pos)
            if t is not None and t < d - 0.8:
                continue
            out[ref] = {"ref": ref, "kind": kind, "bearing_deg": b, "distance_m": d, **extra}
        return out

    def zones(self):
        return ["council"] if math.dist((self.x, self.y), (L["campfire"]["x"], L["campfire"]["y"])) < 6 else []

    def dans(self, ref):
        """Le joueur est-il vraiment dans le bâtiment (entre ses murs) ?"""
        c, d = L[ref], L["d-" + ref]
        demi, fond = co.BATIMENTS[ref]
        ux, uy = (d["x"] - c["x"]), (d["y"] - c["y"])
        face = math.hypot(ux, uy)
        ux, uy = ux / face, uy / face
        u = (self.x - c["x"]) * ux + (self.y - c["y"]) * uy
        v = (self.x - c["x"]) * uy - (self.y - c["y"]) * ux
        return -fond < u < face and abs(v) < demi


class EnvVillage(Env):
    def __init__(self, start, vers, **kw):
        heading = math.degrees(math.atan2(vers[0] - start[0], vers[1] - start[1]))
        super().__init__(start=start, heading=heading, **kw)
        self.sim = SimVillage(start=start, heading=heading, **kw)
        self.preload = True

    def preload_map(self):
        w = self.state.world
        w.landmarks = {r: dict(v) for r, v in L.items() if r != "stone"}      # pierre et bancs de la clairière inconnus
        w.estimes = json.loads(json.dumps(CARTE.get("estimes", {})))
        w.pose, w.fixed, w.fix2_t = (self.sim.x, self.sim.y, self.sim.heading), True, time.time()
        self.state.grid.charger(OBSTACLES)


def test_clairiere_trouve_la_pierre_puis_ressort_vers_la_chapelle():
    """Échec (a) de la démo : depuis la pierre, goto("d-chapel") tentait de traverser la haie latérale."""
    async def go():
        route = co.recalage(L)[1]((1205, 378))
        async with EnvVillage(route, PIERRE, minute=720) as e:
            b, st, w = e.body, e.state, e.state.world
            await b.localize()
            est = w.estimes["stone"]
            arrive = await b.goto(lambda: "stone" if "stone" in st.visible else (est["x"], est["y"]), stop=2.0, timeout=60)
            pierre = dict(w.landmarks.get("stone") or {})
            await asyncio.sleep(0.5)
            t0 = time.time()
            sorti = await b.goto("d-chapel", stop=2.0, timeout=60)
            return arrive, pierre, sorti, time.time() - t0, math.dist((e.sim.x, e.sim.y), (L["d-chapel"]["x"], L["d-chapel"]["y"]))
    arrive, pierre, sorti, duree, reste = run(go(), 150)
    assert arrive
    assert pierre and math.dist((pierre["x"], pierre["y"]), PIERRE) < 0.6     # inscrite (à l'estime), au bon endroit
    assert sorti and reste < 2.6, (duree, reste)


def test_entrer_et_sortir_de_la_chapelle_et_de_la_cantine():
    """Échecs (b) et (c) de la démo : l'habitant passait la porte mais se croyait dehors."""
    async def go():
        devant = co.recalage(L)[1]((1002, 345))
        async with EnvVillage(devant, (L["d-chapel"]["x"], L["d-chapel"]["y"]), minute=720) as e:
            b, sim = e.body, e.sim
            await b.localize()
            r = {"chapelle": await b.enter("chapel"), "chapelle vraie": sim.dans("chapel")}
            r["chapelle sortie"] = await b.leave("chapel")
            r["chapelle dehors"] = not sim.dans("chapel")
            r["vers cantine"] = await b.goto("d-canteen", stop=2.0, timeout=60)
            r["cantine"] = await b.enter("canteen")
            r["cantine vraie"] = sim.dans("canteen")
            r["cantine sortie"] = await b.leave("canteen")
            r["cantine dehors"] = not sim.dans("canteen")
            return r
    r = run(go(), 200)
    assert all(r.values()), r


def test_loup_se_transforme_a_la_pierre_vue_sans_la_carte():
    """La nuit, la pierre n'est pas sur la carte : le loup suit l'estimation du plan et se transforme dès qu'il la voit."""
    async def go():
        route = co.recalage(L)[1]((1205, 378))
        async with EnvVillage(route, PIERRE, role="wolf", minute=1340) as e:
            br, llm = make_brain(e)
            t = asyncio.create_task(br.run())
            ok = await until(lambda: e.sim.form == "wolf", 90)
            t.cancel()
            return ok, e.sim.refusals
    ok, refus = run(go(), 120)
    assert ok, refus
