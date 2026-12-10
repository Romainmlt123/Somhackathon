"""Agent autonome piloté par un modèle. Lancer :
    .venv/bin/python run_agent.py [--model-courant MODELE] [--model-fort MODELE|aucun] [--budget-manche 0.30]
                                  [--max-appels 1500] [--persona data/persona.txt]
Modèle courant (openai/gpt-6-luna) : boucle de routine. Modèle fort (google/gemini-4-argon) : paroles et stratégie.
Budget en dollars par manche : modèle fort épuisé -> modèle courant ; tout épuisé -> règles locales seules.
Logs : logs/agent-*.jsonl (chaque décision : contexte, réponse brute, action, résultat, coût), logs/agent-*.log, logs/agent-*.raw.jsonl (réseau).
Mémoire : data/memory.json — Carte : data/village_map.json."""
import argparse
import asyncio
import json
import logging
import os
import time
from pathlib import Path
from urllib.request import Request, urlopen

from dotenv import load_dotenv

import journal
from graphe import Graphe

from village.body import Body
from village.brain import Brain
from village.llm import LLM, MODELE_FORT
from village.net import Fatal, Session
from village.state import GameState
from village.worldmap import WorldMap

ROOT = Path(__file__).parent


def usage():
    req = Request(os.environ["LLM_GATEWAY_URL"] + "/usage", headers={"Authorization": "Bearer " + os.environ["TEAM_TOKEN"]})
    with urlopen(req, timeout=8) as r:
        return json.load(r)


async def observabilite(st, graphe):
    """Écrit régulièrement l'état de l'agent dans le journal, et le graphe à côté du journal."""
    while True:
        await asyncio.sleep(15)
        journal.state(name=st.me.get("name"), role=st.role, posture=st.posture, zones=st.zones,
                      alive=st.alive, connected=st.connected, open_requests=sorted(st.requests))
        if journal.ENABLED:
            try:
                graphe.ecrire_json(journal.path().with_suffix(".graphe.json"))
            except OSError:
                pass


async def main():
    p = argparse.ArgumentParser()
    p.add_argument("--model-courant", "--model", dest="model_courant",
                   help="modèle bon marché de la boucle de routine (défaut : MODEL du .env, sinon openai/gpt-6-luna)")
    p.add_argument("--model-fort", default=MODELE_FORT,
                   help="modèle des paroles et de la stratégie ; « aucun » : tout passe par le modèle courant")
    p.add_argument("--budget-manche", type=float, default=0.30,
                   help="dollars par manche, coût réel des deux modèles (0 : règles locales seules)")
    p.add_argument("--max-appels", type=int, default=1500, help="garde-fou global : appels au modèle sur tout le lancement")
    p.add_argument("--persona", default=str(ROOT / "data" / "persona.txt"))
    p.add_argument("--url", help="URL WebSocket (défaut : GAME_WS_URL du .env)")
    a = p.parse_args()
    load_dotenv(ROOT / ".env")
    ts = int(time.time())
    (ROOT / "logs").mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S",
                        handlers=[logging.FileHandler(ROOT / "logs" / f"agent-{ts}.log"), logging.StreamHandler()])
    st = GameState(WorldMap(ROOT / "data" / "village_map.json"))
    logging.info("Obstacles fixes pré-chargés : %d cases", st.grid.charger(ROOT / "data" / "obstacles.json"))
    raw = open(ROOT / "logs" / f"agent-{ts}.raw.jsonl", "w", buffering=1)
    s = Session(a.url or os.environ["GAME_WS_URL"], os.environ["TEAM_TOKEN"], "brain-1", st, log=raw)
    body, llm = Body(s), LLM(a.model_courant)
    fort = None if a.model_fort.lower() in ("aucun", "none", "", llm.model) else LLM(a.model_fort)
    graphe = Graphe()                       # un seul graphe : lu par le cerveau, écrit à côté du journal
    journal.subscribe(graphe.observe)
    brain = Brain(s, body, llm, Path(a.persona).read_text().strip(), ROOT / "data", ROOT / "logs", a.max_appels, graphe=graphe,
                  llm_fort=fort, budget_manche=a.budget_manche)
    if brain.lecons:
        logging.info("Leçons chargées (data/lecons.md) : %d caractères", len(brain.lecons))

    async def saver():
        while True:
            await asyncio.sleep(5)
            st.world.advance()
            st.world.save(force=st.world.fixed)
    journal.session("start", agent_version="brain-1", model=llm.model, model_fort=brain.llm_fort.model,
                    budget_manche=a.budget_manche, max_appels=a.max_appels, trace=str(journal.path()))
    print("Journal :", journal.path(), flush=True)
    tasks = [asyncio.create_task(c) for c in (s.run(), brain.run(), saver(), observabilite(st, graphe))]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in done:
            t.result()
    except (Fatal, KeyboardInterrupt) as e:
        logging.info("Arrêt : %s", e)
    finally:
        await body.stop()
        st.world.save(force=st.world.fixed)
        for m in brain.modeles():
            logging.info("Modèle %s : %d appels (%d illisibles), coût %.5f $, jetons %d in / %d out",
                         m.model, m.calls, m.illisibles, m.cost, m.tokens_in, m.tokens_out)

asyncio.run(main())
