"""Tournée de repérage, sans modèle : va à la clairière de la meute (position estimée d'après le plan),
regarde autour, et inscrit la vraie pierre (avec sa référence serveur) dans data/village_map.json.
Les repères croisés en chemin sont ajoutés aussi. Lancer (une seule connexion par équipe, sinon HTTP 409) :
    .venv/bin/python reperer_pierre.py [--duree 240]
"""
import argparse
import asyncio
import logging
import os
from pathlib import Path

from dotenv import load_dotenv

from village.body import Body
from village.net import Session
from village.state import GameState
from village.worldmap import WorldMap

ROOT = Path(__file__).parent
log = logging.getLogger("repérage")


async def tournee(st, body):
    w = st.world
    for _ in range(100):                                  # attendre la connexion et la première vision
        if st.connected and st.visible:
            break
        await asyncio.sleep(0.2)
    if st.posture != "standing":
        await body.stand()
    await body.localize()
    log.info("pose %s (fixée : %s), repères connus : %d", [round(v, 1) for v in w.pose], w.fixed, len(w.landmarks))
    est = w.estimes.get("stone")
    if est:
        if est.get("entree"):
            ok = await body.goto((est["entree"]["x"], est["entree"]["y"]), stop=1.5, timeout=90)
            log.info("entrée de la clairière atteinte : %s", ok)
        ok = await body.goto((est["x"], est["y"]), stop=2.0, timeout=60)
        log.info("point 5 atteint : %s", ok)
        await body.scan_around(8)
    if not w.of_kind("stone"):
        log.info("pierre pas encore vue : exploration autour")
        await body.explore(until=lambda: bool(w.of_kind("stone")), budget=90)
    for ref in w.of_kind("stone"):
        lm = w.landmarks[ref]
        log.info("PIERRE vue : ref=%s x=%.2f y=%.2f (estimée : %s)", ref, lm["x"], lm["y"],
                 (est or {}).get("x"), )
    w.save(force=True)


CIRCUIT = ["d-h5", "d-h3", "d-h1", "d-chapel", "clairiere", "d-canteen", "d-h2", "d-h4", "d-h6", "d-h8",
           "d-h13", "d-h11", "d-h9", "d-h7", "campfire"]


async def circuit(st, body):
    """Fait le tour du village de porte en porte (sans entrer) et compte les blocages."""
    w = st.world
    for _ in range(100):
        if st.connected and st.visible:
            break
        await asyncio.sleep(0.2)
    if st.posture != "standing":
        await body.stand()
    await body.localize()
    bilan = []
    for cible in CIRCUIT:
        if cible == "clairiere":
            est = w.estimes["stone"]
            t0 = asyncio.get_running_loop().time()
            ok = await body.goto((est["entree"]["x"], est["entree"]["y"]), stop=1.5, timeout=60)
        else:
            t0 = asyncio.get_running_loop().time()
            ok = await body.goto(cible, stop=2.0, timeout=60)
        dt = asyncio.get_running_loop().time() - t0
        bilan.append((cible, ok, round(dt, 1)))
        log.info("CIRCUIT %-10s atteint=%s en %.1f s", cible, ok, dt)
    log.info("BILAN atteints %d/%d, durée %.0f s", sum(b[1] for b in bilan), len(bilan), sum(b[2] for b in bilan))


async def main():
    p = argparse.ArgumentParser()
    p.add_argument("--duree", type=float, default=240, help="durée maximale en secondes")
    p.add_argument("--verifier", action="store_true", help="circuit autour du village pour vérifier la grille")
    p.add_argument("--grille-vide", action="store_true", help="ne pas pré-charger data/obstacles.json (comparaison)")
    a = p.parse_args()
    load_dotenv(ROOT / ".env")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    st = GameState(WorldMap(ROOT / "data" / "village_map.json"))
    if not a.grille_vide:
        log.info("obstacles fixes pré-chargés : %d cases", st.grid.charger(ROOT / "data" / "obstacles.json"))
    s = Session(os.environ["GAME_WS_URL"], os.environ["TEAM_TOKEN"], "reperage-1", st)
    body = Body(s)
    reseau = asyncio.create_task(s.run())
    try:
        await asyncio.wait_for((circuit if a.verifier else tournee)(st, body), a.duree)
    except asyncio.TimeoutError:
        log.info("durée écoulée")
    finally:
        await body.stop()
        st.world.save(force=st.world.fixed)
        log.info("nom : %s, rôle : %s, repères : %d, pierres : %s", st.me.get("name"), st.role,
                 len(st.world.landmarks), st.world.of_kind("stone"))
        reseau.cancel()


asyncio.run(main())
