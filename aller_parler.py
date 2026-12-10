"""Va rejoindre un habitant et lui parle, sans modèle (aucun coût). Une seule connexion par équipe (sinon 409).
    .venv/bin/python aller_parler.py                       # liste les habitants croisés (tour d'horizon + exploration)
    .venv/bin/python aller_parler.py --nom "Prénom" [--message "Bonjour !"]
"""
import argparse
import asyncio
import logging
import os
import time
from pathlib import Path

from dotenv import load_dotenv

from moteur import nettoyer
from village.body import Body
from village.net import Session
from village.state import GameState
from village.worldmap import WorldMap

ROOT = Path(__file__).parent
log = logging.getLogger("rencontre")


def personnes(st):
    return {o["ref"]: o for o in st.visible.values() if o["kind"] == "person" and o.get("name")}


def trouver(st, nom):
    nom = nom.casefold()
    return next((o for o in personnes(st).values() if nom in o["name"].casefold()), None)


async def demarrer(st, body):
    for _ in range(100):
        if st.connected and st.visible:
            break
        await asyncio.sleep(0.2)
    if st.posture != "standing":
        await body.stand()
    await body.localize()


async def lister(st, body):
    vus = {}
    def noter():
        for o in personnes(st).values():
            vus[o["name"]] = round(o["distance_m"], 1)
    await body.scan_around(8)
    noter()
    t0 = time.time()
    while time.time() - t0 < 60:
        await body.explore(budget=10)
        noter()
    log.info("Habitants croisés : %s", ", ".join(f"{n} ({d} m)" for n, d in sorted(vus.items())) or "personne")


async def rejoindre(st, body, nom, message):
    cible = trouver(st, nom)
    t0 = time.time()
    while cible is None and time.time() - t0 < 150:
        await body.scan_around(6)
        cible = trouver(st, nom)
        if cible is None:
            await body.explore(until=lambda: trouver(st, nom) is not None, budget=20)
            cible = trouver(st, nom)
    if cible is None:
        log.info("%s introuvable", nom)
        return
    log.info("%s repéré à %.1f m : j'y vais", cible["name"], cible["distance_m"])
    for _ in range(10):                                   # l'habitant bouge : on recolle
        cible = trouver(st, nom) or cible
        if cible["ref"] in st.visible and st.visible[cible["ref"]]["distance_m"] < 2.5:
            break
        await body.goto(cible["ref"], stop=1.8, timeout=15, gait="run")
    await body.face(cible["ref"])
    texte = nettoyer(message.replace("{nom}", cible["name"])) or f"Bonjour {cible['name']} !"
    res = await body.speak(texte)
    log.info("Dit à %s : « %s » -> %s", cible["name"], texte, res.get("ok") or res.get("code"))
    await body.emote("dance")


async def main():
    p = argparse.ArgumentParser()
    p.add_argument("--nom")
    p.add_argument("--message", default="Bonjour {nom} ! C'est Cédric, je viens te saluer.")
    p.add_argument("--duree", type=float, default=240)
    a = p.parse_args()
    load_dotenv(ROOT / ".env")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    st = GameState(WorldMap(ROOT / "data" / "village_map.json"))
    st.grid.charger(ROOT / "data" / "obstacles.json")
    s = Session(os.environ["GAME_WS_URL"], os.environ["TEAM_TOKEN"], "rencontre-1", st)
    body = Body(s)
    reseau = asyncio.create_task(s.run())
    try:
        await demarrer(st, body)
        log.info("Connecté : %s", st.me.get("name"))
        await asyncio.wait_for(rejoindre(st, body, a.nom, a.message) if a.nom else lister(st, body), a.duree)
    except asyncio.TimeoutError:
        log.info("Durée écoulée")
    finally:
        await body.stop()
        reseau.cancel()


asyncio.run(main())
