"""Démonstration pour l'équipe, sans modèle (aucun coût) : l'habitant se promène dans le village, entre dans des
pièces et en ressort, trouve la pierre de la clairière et en sort par l'ouverture de la haie. Chaque étape est
commentée dans le terminal. Une seule connexion par équipe (sinon HTTP 409).
    .venv/bin/python balade_demo.py [--tours 1] [--grille-vide]
"""
import argparse
import asyncio
import logging
import math
import os
import time
from pathlib import Path

from dotenv import load_dotenv

from village.body import Body
from village.net import Session
from village.state import GameState
from village.worldmap import WorldMap

ROOT = Path(__file__).parent
log = logging.getLogger("balade")
bilan = []


def etape(nom, ok, t0, detail=""):
    dt = time.time() - t0
    bilan.append((nom, bool(ok), dt))
    log.info("%s %-38s %5.1f s %s", "✅" if ok else "❌", nom, dt, detail)


def maison_de(st):
    """Référence de la maison de l'habitant (h1…h13), sinon h5."""
    home = st.me.get("home")
    for r, v in st.world.landmarks.items():
        if v["kind"] == "house" and home in (r, v.get("name")):
            return r
    return "h5"


async def entrer_sortir(st, body, piece, nom):
    t0 = time.time()
    dedans = await body.enter(piece)
    etape(f"entrer dans {nom}", dedans, t0)
    if not dedans:
        return
    await asyncio.sleep(2)
    t0 = time.time()
    await body.leave(piece)
    c = st.world.xy(piece)
    dehors = c is not None and math.dist(st.world.pose[:2], c) > 2.3
    etape(f"ressortir de {nom}", dehors, t0, f"à {math.dist(st.world.pose[:2], c):.1f} m du centre" if c else "")


async def pierre(st, body):
    w, est = st.world, st.world.estimes["stone"]
    t0 = time.time()
    ok = await body.goto((est["entree"]["x"], est["entree"]["y"]), stop=1.5, timeout=60)
    etape("aller à l'entrée de la clairière", ok, t0)
    t0 = time.time()
    await body.goto((est["x"], est["y"]), stop=2.0, timeout=40)
    vue = st.visible.get("stone")
    if not vue:
        await body.scan_around(8)
        vue = st.visible.get("stone")
    etape("trouver la pierre", vue, t0, f"vue à {vue['distance_m']:.1f} m" if vue else "pas vue")
    if vue:
        await body.goto("stone", stop=1.2, timeout=20)
        await asyncio.sleep(2)


async def balade(st, body, tours):
    for _ in range(100):
        if st.connected and st.visible:
            break
        await asyncio.sleep(0.2)
    log.info("Connecté : %s (rôle : %s)", st.me.get("name"), st.role or "hors manche")
    if st.posture != "standing":
        await body.stand()
    t0 = time.time()
    etape("se repérer sur la carte", await body.localize(), t0)
    maison = maison_de(st)
    for n in range(tours):
        log.info("—— tour %d ——", n + 1)
        t0 = time.time()
        etape("aller au feu du conseil", await body.goto("campfire", stop=2.5, timeout=60), t0)
        await entrer_sortir(st, body, maison, f"sa maison ({maison})")
        await pierre(st, body)
        t0 = time.time()
        etape("sortir de la clairière vers la chapelle", await body.goto("d-chapel", stop=2.0, timeout=60), t0)
        await entrer_sortir(st, body, "chapel", "la chapelle")
        t0 = time.time()
        etape("aller à la cantine", await body.goto("d-canteen", stop=2.0, timeout=60), t0)
        await entrer_sortir(st, body, "canteen", "la cantine")
        t0 = time.time()
        etape("revenir au feu", await body.goto("campfire", stop=2.5, timeout=60), t0)


async def main():
    p = argparse.ArgumentParser()
    p.add_argument("--tours", type=int, default=1)
    p.add_argument("--duree", type=float, default=480)
    p.add_argument("--grille-vide", action="store_true", help="sans les obstacles pré-chargés (comparaison)")
    a = p.parse_args()
    load_dotenv(ROOT / ".env")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    st = GameState(WorldMap(ROOT / "data" / "village_map.json"))
    if not a.grille_vide:
        log.info("Obstacles fixes pré-chargés : %d cases", st.grid.charger(ROOT / "data" / "obstacles.json"))
    s = Session(os.environ["GAME_WS_URL"], os.environ["TEAM_TOKEN"], "balade-1", st)
    body = Body(s)
    reseau = asyncio.create_task(s.run())
    try:
        await asyncio.wait_for(balade(st, body, a.tours), a.duree)
    except asyncio.TimeoutError:
        log.info("Durée écoulée")
    finally:
        await body.stop()
        reseau.cancel()
        ok = sum(b[1] for b in bilan)
        log.info("BILAN : %d étapes réussies sur %d, en %.0f s", ok, len(bilan), sum(b[2] for b in bilan))


asyncio.run(main())
