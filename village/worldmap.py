"""Carte des repères fixes et localisation de l'agent.

Le serveur ne donne aucune coordonnée, mais les repères fixes (maisons, portes, lits, bancs, feu,
panneau, pierre) ont des références stables et des observations exactes (angle + distance). On
construit donc une carte dans un repère propre à l'équipe, et on retrouve la pose (x, y, cap) de
l'agent à chaque message `vision`. La carte est sauvegardée en JSON : elle reste valable d'une
connexion à l'autre et peut être partagée par toute l'équipe.
"""
import json
import math
import time
from pathlib import Path

from .geometry import (heading_vec, local_to_world, norm, polar_to_local, pose_from_one,
                       solve_pose, world_to_polar)

STATIC_KINDS = {"house", "door", "bed", "bench", "campfire", "board", "stone", "chapel", "canteen"}
SPEED = {"sneak": 0.83, "walk": 1.81, "run": 3.6}  # m/s, à affiner par mesure (run provisoire)
# Un repère neuf vu sans repère connu à côté (la pierre et les bancs de la clairière, entourés de haies) est inscrit
# à l'estime si la pose a été recalée sur au moins 2 repères sûrs depuis moins de FIX_FRAIS_S secondes. Mesuré sur la
# démo du 10/12 : 1,4 s après le dernier recalage, la pierre est placée à 0,25 m de l'estimation du plan.
FIX_FRAIS_S = 3.0
# Bâtiments où l'on entre : demi-largeur le long de la façade et profondeur derrière la porte (m). None : deux fois la
# distance porte-centre. Maisons : mesurées sur 7 100 impacts ; chapelle et cantine : plan recalé et balayages.
BATIMENTS = {"house": (2.04, None), "chapel": (3.35, 9.7), "canteen": (4.38, 6.7)}


class WorldMap:
    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.landmarks = {}     # ref -> {"x","y","kind","name"?,"of"?}
        # Positions estimées d'après le plan des organisateurs (jamais vues) : kind -> {"x","y"}.
        # Elles guident l'exploration mais ne servent jamais à se localiser.
        self.estimes = {}
        self.pose = (0.0, 0.0, 0.0)
        self.fixed = False      # la pose vient-elle d'un repère connu (vs estimée à l'aveugle) ?
        self.tentative = False  # pose rechargée du disque : à confirmer par un repère
        self.heading_known = True   # faux après s'être assis : le serveur tourne l'habitant d'un angle inconnu
        self.pending_turns = 0      # pivots envoyés et pas encore confirmés : les perceptions en cours sont ambiguës
        self.fix_t = 0.0
        self.fix2_t = 0.0       # dernier recalage sur au moins 2 repères sûrs (pas inscrits à l'estime)
        self.motion = None      # (gait, direction absolue en degrés) du mouvement en cours
        self._t = time.time()
        self.dirty = False
        if self.path and self.path.exists():
            data = json.loads(self.path.read_text())
            self.landmarks = data["landmarks"]
            self.estimes = data.get("estimes", {})
            if data.get("pose"):
                self.pose = tuple(data["pose"])
                self.tentative = True

    # ---- persistance
    def save(self, force=False):
        if self.path and (self.dirty or force):
            self.path.parent.mkdir(parents=True, exist_ok=True)
            data = {"landmarks": {k: {kk: (round(vv, 3) if isinstance(vv, float) else vv)
                                      for kk, vv in v.items()} for k, v in sorted(self.landmarks.items())}}
            if self.estimes:
                data["estimes"] = self.estimes
            if self.fixed:
                data["pose"] = [round(v, 3) for v in self.pose]
            self.path.write_text(json.dumps(data, ensure_ascii=False, indent=1))
            self.dirty = False

    # ---- estimation de pose
    def advance(self, now=None):
        """Navigation à l'estime entre deux repères : avance selon l'allure en cours."""
        now = now or time.time()
        dt = max(0.0, min(now - self._t, 30.0))
        self._t = now
        if self.motion and self.motion[0] in SPEED:
            x, y, th = self.pose
            hx, hy = heading_vec(self.motion[1])
            v = SPEED[self.motion[0]] * dt
            self.pose = (x + hx * v, y + hy * v, th)

    def note_turn(self, angle):
        self.advance()
        x, y, th = self.pose
        self.pose = (x, y, norm(th + angle))

    def turn_sent(self, angle):
        """Pivot envoyé : le cap suit l'ordre, et les perceptions sont ignorées jusqu'à la confirmation (certaines
        décrivent encore l'ancien cap)."""
        self.note_turn(angle)
        self.pending_turns += 1

    def turn_done(self, ok, angle):
        self.pending_turns = max(0, self.pending_turns - 1)
        if ok is False:                     # refusé : le cap n'a pas changé
            self.note_turn(-angle)

    def heading_lost(self):
        """S'asseoir tourne l'habitant vers le banc d'un angle que l'agent ne connaît pas."""
        self.heading_known = False

    def teleport_home(self, house_name):
        """Retour à la maison : le serveur pose l'habitant au centre de sa maison, face à son lit. Pose exacte si la maison
        et son lit sont sur la carte, sinon pose perdue jusqu'au prochain alignement sur deux repères."""
        self.motion = None
        house = next((r for r, v in self.landmarks.items() if v["kind"] == "house" and v.get("name") == house_name), None)
        if house:
            hx, hy = self.landmarks[house]["x"], self.landmarks[house]["y"]
            beds = [(math.hypot(v["x"] - hx, v["y"] - hy), v) for r, v in self.landmarks.items()
                    if v["kind"] == "bed" and 0.3 < math.hypot(v["x"] - hx, v["y"] - hy) < 2.5]
            if beds:
                bed = min(beds, key=lambda t: t[0])[1]
                self.pose = (hx, hy, math.degrees(math.atan2(bed["x"] - hx, bed["y"] - hy)))
                self.fixed, self.tentative, self.heading_known = True, False, True
                self.fix_t = self.fix2_t = time.time()
                return True
        self.lose_pose()
        return False

    def set_motion(self, gait, bearing=0.0):
        self.advance()
        # le serveur fixe la direction dans le monde à l'instant de l'ordre : un `turn` ultérieur ne la change pas
        self.motion = None if gait in (None, "stop") else (gait, norm(self.pose[2] + bearing))

    def lose_pose(self):
        """Après une téléportation (retour à la maison) : la pose n'est plus connue."""
        self.fixed = self.tentative = False

    def observe(self, observations, now=None):
        """Met à jour la pose et la carte avec les observations d'un même instant."""
        now = now or time.time()
        self.advance(now)
        if self.pending_turns:
            return
        statics = [o for o in observations if o["kind"] in STATIC_KINDS]
        if not statics:
            return
        known = [o for o in statics if o["ref"] in self.landmarks]
        # Les repères inscrits à l'estime (« approx ») ne servent à se localiser que faute de repère sûr en vue.
        sure = [o for o in known if not self.landmarks[o["ref"]].get("approx")]
        precise = False         # pose de cet instant tirée de repères sûrs : un repère neuf est inscrit sans réserve
        if not self.landmarks:  # première fois : le repère naît ici
            self.pose = (0.0, 0.0, 0.0)
            self.fixed = precise = True
            self.fix2_t = now
        elif len(sure) >= 2 and self._distinct(sure):
            self.pose = solve_pose(self._pairs(sure))
            self.fixed = self.heading_known = precise = True
            self.fix2_t = now
            for o in known:                 # vu avec 2 repères sûrs : un repère inscrit à l'estime devient sûr
                lm = self.landmarks[o["ref"]]
                if lm.get("approx"):
                    lm["x"], lm["y"] = local_to_world(polar_to_local(o["bearing_deg"], o["distance_m"]), self.pose)
                    del lm["approx"]
                    self.dirty = True
        elif len(sure) == 1 and (self.fixed or self.tentative) and self.heading_known:
            precise = self._fix_one(sure[0])
        elif len(known) >= 2 and self._distinct(known):
            self.pose = solve_pose(self._pairs(known))      # faute de mieux : repères inscrits à l'estime
            self.fixed = self.heading_known = True
        elif len(known) == 1 and (self.fixed or self.tentative) and self.heading_known:
            self._fix_one(known[0])
        elif known or not (self.fixed and self.heading_known):
            return  # pas assez de repères connus : on n'ajoute rien à l'aveugle
        if not self.fixed:
            return
        if known:
            self.fix_t = now
        recent = self.heading_known and now - self.fix2_t < FIX_FRAIS_S
        if not precise and not recent:
            return  # pose à l'estime trop ancienne (ou tirée de repères approximatifs) : on n'inscrit rien
        for o in statics:
            if o["ref"] not in self.landmarks:
                x, y = local_to_world(polar_to_local(o["bearing_deg"], o["distance_m"]), self.pose)
                lm = {"x": x, "y": y, "kind": o["kind"]}
                if o.get("name"):
                    lm["name"] = o["name"]
                if o.get("of"):
                    lm["of"] = o["of"]
                if not precise:
                    lm["approx"] = True     # à l'estime, depuis le dernier recalage sur 2 repères
                self.landmarks[o["ref"]] = lm
                self.dirty = True

    def _pairs(self, obs):
        return [((self.landmarks[o["ref"]]["x"], self.landmarks[o["ref"]]["y"]),
                 polar_to_local(o["bearing_deg"], o["distance_m"])) for o in obs]

    def _fix_one(self, o):
        """Cap connu (suivi des pivots) + un repère. True si la pose est acceptée."""
        lm = self.landmarks[o["ref"]]
        cand = pose_from_one((lm["x"], lm["y"]), polar_to_local(o["bearing_deg"], o["distance_m"]), self.pose[2])
        if self.fixed or math.dist(cand[:2], self.pose[:2]) < 2.5:
            self.pose, self.fixed = cand, True
            return True
        return False

    @staticmethod
    def _distinct(obs):
        a = polar_to_local(obs[0]["bearing_deg"], obs[0]["distance_m"])
        return any(math.dist(a, polar_to_local(o["bearing_deg"], o["distance_m"])) > 0.05 for o in obs[1:])

    @property
    def usable(self):
        """Pose exploitable pour naviguer : confirmée par un repère, ou rechargée après une reconnexion (l'habitant
        s'est arrêté sur place) tant qu'aucun repère ne la contredit."""
        return self.fixed or self.tentative

    # ---- requêtes
    def xy(self, ref):
        lm = self.landmarks.get(ref)
        return (lm["x"], lm["y"]) if lm else None

    def polar_to(self, target):
        """(bearing, distance) depuis la pose courante vers une réf. connue ou un point (x, y)."""
        pt = self.xy(target) if isinstance(target, str) else target
        return world_to_polar(pt, self.pose) if pt else None

    def of_kind(self, kind):
        return [r for r, v in self.landmarks.items() if v["kind"] == kind]

    def nearest(self, kind):
        c = [(self.polar_to(r)[1], r) for r in self.of_kind(kind)]
        return min(c)[1] if c else None

    def door_of(self, house):
        return next((r for r, v in self.landmarks.items() if v["kind"] == "door" and v.get("of") == house), None)

    def door_frame(self, house):
        """Géométrie d'entrée d'une maison : (point extérieur, porte, point intérieur) sur la normale de la porte."""
        d, h = self.door_of(house), self.xy(house)
        dp = self.xy(d) if d else None
        if not dp or not h:
            return None
        vx, vy = dp[0] - h[0], dp[1] - h[1]
        n = math.hypot(vx, vy) or 1.0
        ux, uy = vx / n, vy / n
        return ((dp[0] + ux * 2.0, dp[1] + uy * 2.0), dp, (dp[0] - ux * 1.5, dp[1] - uy * 1.5))

    def inside_depth(self, ref, pt=None):
        """Position d'un point (la pose par défaut) dans un bâtiment : (profondeur derrière la porte, écart latéral à
        la porte, demi-largeur, profondeur du bâtiment), ou None si le bâtiment ou sa porte n'est pas sur la carte.
        Vaut pour une maison (porte à 1,9 m du centre) comme pour la chapelle (5 m) ou la cantine (3,4 m)."""
        c, d = self.xy(ref), self.door_of(ref)
        dp = self.xy(d) if d else None
        if not c or not dp:
            return None
        vx, vy = c[0] - dp[0], c[1] - dp[1]
        face = math.hypot(vx, vy) or 1.0
        ux, uy = vx / face, vy / face                       # vers l'intérieur
        demi, prof = BATIMENTS.get(self.landmarks[ref]["kind"], BATIMENTS["house"])
        px, py = pt or self.pose[:2]
        s = (px - dp[0]) * ux + (py - dp[1]) * uy
        t = (px - dp[0]) * uy - (py - dp[1]) * ux
        return s, t, demi, prof or 2 * face
