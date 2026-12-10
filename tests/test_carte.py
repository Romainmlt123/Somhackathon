"""Gameplay sur la vraie carte du village (data/village_map.json + data/obstacles.json), comme au lancement de
run_agent.py : le simulateur bâtit son monde sur la même carte (Sim.depuis_carte). Tests lents (marque « lent »)."""
import asyncio

import pytest

from tests.harness import Env, make_brain, run, until

pytestmark = pytest.mark.lent


def dans(sim, ref):
    h = next(h for h in sim.houses if f"h{h.n}" == ref)
    return h.contains(sim.x, sim.y)


def test_monde_de_la_carte():
    """Contrôle rapide du monde bâti : 13 maisons, pierre à l'estimation, départ libre, grille pré-remplie."""
    async def go():
        async with Env(carte=True, role="wolf", minute=720) as e:
            return (len(e.sim.houses), e.sim.static["stone"], e.sim.collides(e.sim.x, e.sim.y), e.cases,
                    "stone" in e.state.world.landmarks, e.state.world.estimes.get("stone"), e.state.world.fixed)
    n, pierre, bloque, cases, connue, est, fixe = run(go())
    assert n == 13 and not bloque and cases > 100
    assert not connue and est and pierre == (est["x"], est["y"])        # la pierre n'est qu'estimée sur la carte
    assert fixe                                                           # localisé dès le premier instantané


@pytest.mark.parametrize("maison", ["h5", "h9", "h4"])
def test_entrer_et_sortir_d_une_maison(maison):
    """Depuis la place : aller à la porte, entrer (portes orientées différemment), ressortir."""
    async def go():
        async with Env(carte=True, minute=720) as e:
            inside = await e.body.enter(maison)
            dedans = dans(e.sim, maison)
            out = await e.body.leave(maison)
            return inside, dedans, out, dans(e.sim, maison)
    inside, dedans, out, apres = run(go(), 120)
    assert inside and dedans
    assert out and not apres


def test_villageois_rentre_et_se_couche_la_nuit():
    async def go():
        async with Env(carte=True, role="villager", minute=1300) as e:
            br, llm = make_brain(e)
            t = asyncio.create_task(br.run())
            ok = await until(lambda: e.sim.posture == "sleeping" and "home" in e.sim.zones(), 90)
            t.cancel()
            return ok, e.sim.posture, e.sim.zones()
    ok, posture, zones = run(go(), 120)
    assert ok, (posture, zones)


def test_loup_nuit_pierre_estimee_transformation_maison_attaque():
    """Loup la nuit, la pierre seulement estimée : entrée sud de la clairière, pierre, transformation, maison, attaque."""
    async def go():
        async with Env(carte=True, role="wolf", minute=1340) as e:
            e.sim.persons = {"p3": ("Émile", e.state.world.xy("bed-h1"))}       # dort dans la maison nº 1
            e.sim.person_posture["p3"] = "sleeping"
            br, llm = make_brain(e)
            t = asyncio.create_task(br.run())
            transforme = await until(lambda: e.sim.form == "wolf", 120)
            ok = await until(lambda: e.sim.kills, 150)
            t.cancel()
            return transforme, ok, e.sim.kills, e.sim.form, "stone" in e.state.world.landmarks
    transforme, ok, kills, form, pierre = run(go(), 300)
    assert pierre and transforme
    assert ok and kills == ["p3"]
    assert form == "human"                                                 # tuer dans une maison met fin à la chasse
