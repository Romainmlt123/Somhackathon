"""Moteur de décision de l'habitant.

Applique les règles de conduite de `Régles/ETUDE_LOUP_GAROU.md` (C1-C9, V1-V12, L1-L13)
sans réseau ni modèle : `agent.py` lui transmet ce que l'habitant perçoit et exécute ce
qu'il rend. Chaque décision porte le numéro de la règle appliquée, repris dans `journal.why`.

Ce qui reste au modèle, en option (`appel_modele.py`) : départager un vote incertain,
reformuler une réponse quand on est interpellé, et les épreuves que `epreuves.py` ne
sait pas calculer.
"""

import json
import random
import re
import time
import unicodedata
from dataclasses import dataclass

import confiance

# Heures du village, en minutes depuis minuit (Régles/LIVRET.md, aide-mémoire chiffré).
REVEIL = 8 * 60
ANNONCE_EPREUVE = 14 * 60
CONSEIL = 17 * 60
VOTE_DEBUT = 19 * 60
VOTE_FIN = 21 * 60
NUIT = 22 * 60
FIN_CHASSE = 6 * 60

MARGE_VOTE_S = 10        # C3 : bulletin au plus tard 10 s avant la clôture
PAROLE_MAX = 240         # C5
PAROLE_ECART_S = 2.2     # C5 : environ 2 s entre deux paroles
PORTEE_ACTION_M = 1.8    # sit, transform, attack : 2 m, avec une marge

# V7 : on ne pousse pas l'élimination d'une Voyante ou Sorcière déclarée en dessous.
SEUIL_PREUVE = 0.75
# V9 : la Sorcière n'empoisonne qu'au-dessus.
SEUIL_POISON = 0.8

# C9 : une personnalité constante, reprise dans tous les prompts.
PERSONNALITE = (
    "Tu es un ancien du village, calme, précis et un peu pince-sans-rire. Tu parles par "
    "phrases courtes, tu cites ce que tu as vu avec l'heure, et tu te méfies des beaux discours."
)

# L4 : ce qu'un loup ne dit jamais, parce qu'un villageois ne peut pas le savoir.
MOTS_INTERDITS_LOUP = (
    "la pierre", "clairiere", "transform", "meute", "chasse", "j'ai tue", "on a tue",
    "nous avons tue", "crocs", "pleine lune", "la lune", "hurl", "affame", "j'ai faim", "mon partenaire", "ma partenaire", "nous les loups", "notre victime",
)

# V5 : une accusation qui cite un de ces marqueurs s'appuie sur un fait.
MARQUEURS_FAIT = re.compile(
    r"\b(vu|vue|entendu|\d{1,2} ?h|nuit|pres d|devant|chez|pierre|cadavre|corps|indice|"
    r"inspect|vote|voyante)"
)
MOTS_ACCUSATION = ("loup", "suspect", "menteur", "menteuse", "coupable", "vote contre",
                   "votez contre", "eliminez", "accuse")

# V4 : indices du graphe qui sont des observations directes, donc dicibles.
FAITS_VUS = {"vu_pres_pierre_nuit", "vu_pres_cadavre", "debout_dehors_nuit"}
LIEUX_DITS = {
    "stone": "près de la pierre de la clairière",
    "campfire": "près du feu",
    "board": "près du panneau",
    "chapel": "près de la chapelle",
    "canteen": "près de la cantine",
}


# C6 : tournures de réponse quand on nous interpelle. {o} : l'orateur ; {f} : un fait observé (« J'ai vu … »)
# avec sa première lettre en minuscule ; {F} : le même fait tel quel.
TOURNURES_AVEC_FAIT = (
    "{F} Mon village est petit, ma mémoire aussi, mais ça, je m'en souviens.",
    "{o}, {f} Je note tout, c'est mon seul talent.",
    "Ce que je sais, {o} : {f} Le reste, je le laisse aux poules.",
    "Pour te répondre, {o} : {f} Et toi, qu'as-tu vu ? Pas ton reflet dans le puits, hein.",
    "{F} C'est maigre comme potage, mais c'est du vrai.",
    "Voilà mon fait, {o}, tout frais du matin : {f} Qu'en penses-tu ?",
    "{F} Dis-moi ce que tu as vu toi-même, {o}, je promets de ne pas rire. Beaucoup.",
    "Tu veux du concret, {o} ? {F} Servi sans sauce.",
    "{F} Données propres, zéro valeur nulle.",
    "{o}, {f} Ma source est fiable, mon intervalle de confiance aussi.",
    "SELECT * FROM témoins WHERE vu = vrai : {f} Résultat, une ligne.",
    "Un fait, {o}, pas une hallucination : {f}",
    "{F} Corrélation n'est pas causalité : je ne conclus rien, je pose le fait.",
    "{F} Jeu d'entraînement : ce que mes yeux ont enregistré aujourd'hui.",
    "Je jure sur ma régression linéaire, {o} : {f}",
    "{F} Mesure faite à la main, sans biais, enfin je crois.",
)
TOURNURES_SANS_FAIT = (
    "{o}, je n'ai rien vu de précis, et je ne vais pas inventer pour faire joli. Et toi, qu'as-tu vu ?",
    "Je préfère ne pas inventer, {o}. Mon imagination est pire que mes yeux. Qu'as-tu observé ?",
    "Pas un fait solide de mon côté, {o}, juste des courants d'air. Tu as mieux à partager ?",
    "{o}, sans fait je reste muet comme une carpe. Dis-moi ce que tu as vu.",
    "Je ne vote pas sans fait, {o}, même pour te faire plaisir. Qu'as-tu vu, toi ?",
    "Mes souvenirs sont au repos, {o}. Les tiens ont l'air plus en forme : qu'as-tu vu ?",
    "Sans fait, {o}, ce serait une hallucination. Et toi, qu'as-tu vu ?",
    "{o}, mon jeu de données est vide pour l'instant. Tu as des lignes à ajouter ?",
    "Résultat de ma requête, {o} : zéro ligne. Qu'as-tu vu de ton côté ?",
    "Valeur nulle de mon côté, {o}. Un fait de ta part pour compléter ?",
    "Je refuse de surapprendre sur trois fois rien, {o}. Qu'as-tu vu ?",
    "Mon intervalle de confiance est encore large, {o}. Qu'as-tu observé, toi ?",
)
MEMOIRE_TOURNURES = 3   # on ne reprend pas une tournure parmi les dernières utilisées

# L5 : l'alibi de nuit du loup, banal et identique d'un jour à l'autre.
ALIBI_NUIT = "Cette nuit, j'étais chez moi, couché. Aucune donnée passionnante, je te l'accorde."
QUESTION_NUIT = re.compile(r"\b(cette nuit|la nuit derniere|hier soir|cette nuit-la|pendant la nuit|de nuit)\b")

# V6 : un habitant qui compare notre alibi à celui d'un autre ; chaque habitant reçoit pourtant un alibi différent.
COMPARE_ALIBI = re.compile(r"\balibis?\b.*\b(correction|corrige|corrig|compar|different|pas le meme|ne correspond|"
                           r"ne colle|incoherent|identique|pareil|hier)")
# Fins variées des paroles V5, V4, V2 et V6 (la partie factuelle reste fixe).
FINS_V5 = (
    "Je ne vote pas sans fait, pas même pour une part de tarte.",
    "Je ne vote pas sans fait.",
    "Sans fait, c'est une hallucination, et je ne vote pas sur une hallucination.",
    "Je ne vote pas sans fait : pas de données, pas de décision.",
    "Corrélation n'est pas causalité : un fait vaut mieux qu'une intuition.",
    "Mon intervalle de confiance sur cette accusation est encore large : un fait, s'il te plaît.",
    "Je ne vote pas sans fait, ma p-value est têtue.",
)
FINS_V4 = (
    "Qui l'a vu aussi ? Dites oui, j'ai besoin de compagnie.",
    "Qui l'a vu aussi ? Un seul témoin, c'est un échantillon trop petit.",
    "Qui l'a vu aussi ? Je cherche à recouper, comme une bonne jointure.",
    "Qui l'a vu aussi ? Pas de panique, je veux juste valider la donnée.",
    "Qui l'a vu aussi ? Un fait de plus et mon intervalle de confiance se resserre.",
    "Qui l'a vu aussi ? Je ne vais pas surapprendre sur un seul témoin.",
)
FINS_V2 = (
    "Mon vote ira à {c}, sauf preuve contraire. Faites-moi changer d'avis, j'adore ça.",
    "Mon vote ira à {c}, sauf preuve contraire. Mon modèle est ouvert à la mise à jour.",
    "Mon vote ira à {c}, sauf preuve contraire. Un fait de plus et je réentraîne mon avis.",
    "Mon vote ira à {c}, sauf preuve contraire. Corrélation n'est pas causalité : convainquez-moi.",
    "Mon vote ira à {c}, sauf preuve contraire. Mon intervalle de confiance est correct, pas parfait.",
    "Mon vote ira à {c}, sauf preuve contraire. Je reste ouvert à la régression.",
)
FINS_V6 = (
    "Comparer deux alibis, c'est comparer des pommes et des poires.",
    "Comparer deux alibis, c'est une jointure sur des clés qui n'existent pas.",
    "Deux jeux de données différents, forcément des écarts : ce n'est pas un aveu.",
    "Corrélation n'est pas causalité, et des alibis différents ne prouvent rien.",
)
DEFENSE_ALIBI = ("{o}, chaque habitant reçoit l'alibi d'un innocent différent : les autres détiennent les autres "
                 "alibis (livret, « Les fragments de la nuit »). {fin}")


def normaliser(texte):
    return "".join(
        c for c in unicodedata.normalize("NFD", str(texte or "").replace("’", "'"))
        if unicodedata.category(c) != "Mn"
    ).lower()


def role_de(role):
    """Rôle du protocole ramené à : loup, voyante, sorciere, villageois, ou None."""
    r = normaliser(role).strip()
    if not r:
        return None
    if r in ("loup", "wolf", "werewolf", "loup-garou", "loup garou"):
        return "loup"
    if r in ("voyante", "seer"):
        return "voyante"
    if r in ("sorciere", "witch"):
        return "sorciere"
    return "villageois"


def forme_loup(forme):
    return normaliser(forme) in ("wolf", "loup")


def nuit(minute):
    return minute is not None and (minute >= NUIT or minute < REVEIL)


def heure(minute):
    return "??:??" if minute is None else f"{minute // 60:02d}:{minute % 60:02d}"


# ---------------------------------------------------------------------- où aller

@dataclass
class Objectif:
    lieu: str | None   # kind ou nom d'un repère, ou "maison", ou "chasse", ou None (libre)
    regle: str
    motif: str


def objectif(minute, role, forme, epreuve_lieu=None, scrutin_ouvert=False, chasse_finie=False):
    """Où l'habitant doit être maintenant (C1, C4, V1, L1, L3)."""
    if minute is None:
        return Objectif(None, "-", "heure inconnue")
    if role_de(role) == "loup" and (minute >= NUIT or minute < FIN_CHASSE):
        if chasse_finie:
            return Objectif("maison", "L3", "chasse finie : rentrer avant le réveil")
        if forme_loup(forme):
            return Objectif("chasse", "L1", "transformé : chasser les habitants dehors")
        return Objectif("stone", "L1", "nuit : se transformer à la pierre")
    if nuit(minute):
        regle = "L3" if role_de(role) == "loup" else "V1"
        return Objectif("maison", regle, "nuit : être chez soi, couché")
    if scrutin_ouvert:
        return Objectif("campfire", "C1", "scrutin ouvert : rejoindre le feu")
    if epreuve_lieu:
        return Objectif(epreuve_lieu, "C4", "épreuve annoncée : y aller et rester")
    if CONSEIL <= minute < VOTE_FIN:
        return Objectif("campfire", "C1", "conseil : être au feu avant 19 h")
    return Objectif(None, "-", "temps libre")


# ---------------------------------------------------------------------- choix

@dataclass
class Choix:
    choice_id: str | None
    regle: str
    motif: str
    sur: bool = True   # False : le modèle peut être consulté pour départager


def _fiches(graphe, choix):
    fiches = []
    for c in choix:
        jid = graphe.id_joueur(c.get("label") or "")
        fiches.append({
            "choice_id": c.get("choice_id"),
            "label": c.get("label"),
            "p": graphe.proba_loup(jid),
            "certain": graphe.certain.get(jid),
            "accus": graphe.nb_accusations(jid),
            "pretend": graphe.pretentions(jid),
        })
    return fiches


def _choisi(fiche, regle, motif, sur=True):
    return Choix(fiche["choice_id"], regle,
                 f"{motif} : {fiche['label']} (p loup {fiche['p']:.2f}, {fiche['accus']} accusations)",
                 sur)


def choisir_vote(graphe, moi, role, choix, kind="council_vote"):
    """Bulletin du conseil ou de l'élection du Capitaine (C2, V2, V7, L9, L10)."""
    fiches = [f for f in _fiches(graphe, choix) if f["label"] != moi]   # C2
    if not fiches:
        return Choix(None, "C2", "aucun candidat autre que soi")
    plus_suspect = lambda f: (-f["p"], -f["accus"], random.random())
    plus_fiable = lambda f: (f["p"], f["accus"], random.random())

    if role_de(role) == "loup":
        partenaires = [f for f in fiches if f["certain"] == "role:loup"]
        autres = [f for f in fiches if f["certain"] != "role:loup"]
        if kind == "captain_election":
            if partenaires:
                return _choisi(partenaires[0], "L10", "Capitaine : un loup")
            return _choisi(min(autres, key=lambda f: (f["accus"], f["label"] or "")),
                           "L7", "Capitaine : le moins exposé")
        max_accus = max(f["accus"] for f in fiches)
        condamnes = [f for f in partenaires if f["accus"] >= 2 and f["accus"] == max_accus]
        if condamnes:
            return _choisi(condamnes[0], "L9", "partenaire déjà condamné : voter avec le village")
        if not autres:
            return _choisi(max(partenaires, key=lambda f: f["accus"]), "L9", "seuls des loups")
        pouvoirs = [f for f in autres if f["pretend"] & {"voyante", "sorciere"}]
        cible = pouvoirs or autres
        return _choisi(max(cible, key=lambda f: (f["accus"], -f["p"])), "L10",
                       "rôle à pouvoir déclaré" if pouvoirs else "villageois le plus accusé")

    if kind == "captain_election":
        return _choisi(min(fiches, key=plus_fiable), "V2", "Capitaine : le moins suspect")
    certains = [f for f in fiches if f["certain"] == "role:loup"]
    if certains:
        return _choisi(certains[0], "V2", "loup certain")
    eligibles = [f for f in fiches if f["certain"] in (None, "role:loup")] or fiches
    proteges = [f for f in eligibles
                if f["pretend"] & {"voyante", "sorciere"} and f["p"] < SEUIL_PREUVE]
    restants = [f for f in eligibles if f not in proteges] or eligibles
    meilleur = min(restants, key=plus_suspect)
    regle = "V7" if proteges and meilleur not in proteges else "V2"
    return _choisi(meilleur, regle, "le plus suspect du carnet", sur=meilleur["p"] >= 0.5)


def choisir_inspection(graphe, moi, choix):
    """Voyante : inspecter le plus suspect dont le rôle n'est pas connu (V8)."""
    fiches = [f for f in _fiches(graphe, choix) if f["label"] != moi and not f["certain"]]
    if not fiches:
        fiches = [f for f in _fiches(graphe, choix) if f["label"] != moi]
    if not fiches:
        return Choix(None, "V8", "aucun candidat")
    return _choisi(max(fiches, key=lambda f: (f["p"], f["accus"])), "V8", "inspecter le plus suspect")


def choisir_potion(graphe, moi, actions, allow_abstain=True):
    """Sorcière : sauver la victime, empoisonner seulement sur preuve (V9).

    Renvoie (action, choice_id, regle, motif) ; action None si rien à faire.
    """
    par_nom = {a.get("action"): a for a in actions}
    soin = par_nom.get("heal")
    if soin and soin.get("choices"):
        c = soin["choices"][0]
        return "heal", c["choice_id"], "V9", f"sauver la victime de la nuit : {c.get('label')}"
    poison = par_nom.get("poison")
    if poison and poison.get("choices"):
        fiches = [f for f in _fiches(graphe, poison["choices"]) if f["label"] != moi]
        sures = [f for f in fiches if f["certain"] == "role:loup" or f["p"] >= SEUIL_POISON]
        if sures:
            f = max(sures, key=lambda f: f["p"])
            return "poison", f["choice_id"], "V9", f"loup confirmé par les faits : {f['label']}"
    if allow_abstain:
        return "abstain", None, "V9", "pas de cible confirmée : garder la potion"
    return None, None, "V9", "rien à faire"


def choisir_successeur(graphe, moi, role, choix):
    """Capitaine mourant : transmettre l'insigne."""
    fiches = [f for f in _fiches(graphe, choix) if f["label"] != moi]
    if not fiches:
        return Choix(None, "C2", "aucun candidat")
    if role_de(role) == "loup":
        partenaires = [f for f in fiches if f["certain"] == "role:loup"]
        if partenaires:
            return _choisi(partenaires[0], "L10", "insigne à un loup")
        return _choisi(min(fiches, key=lambda f: f["accus"]), "L7", "insigne au moins exposé")
    return _choisi(min(fiches, key=lambda f: (f["p"], f["accus"])), "V2", "insigne au moins suspect")


def marge_vote_s(avec_modele):
    """C3 : on vote tard pour entendre le débat, mais avec 10 s de marge."""
    return MARGE_VOTE_S + (9 if avec_modele else 2)


# ---------------------------------------------------------------------- parole

def nettoyer(texte, secrets=(), role=None, partenaires=(), victimes_secretes=()):
    """C5, C7, L4 : le texte à dire, ou None s'il ne doit pas partir.

    `victimes_secretes` (loup) : noms de ceux qu'on a tués et que le maître du jeu n'a pas encore annoncés ;
    les nommer, c'est avouer."""
    t = " ".join(str(texte or "").split()).strip().strip('"«» ')
    if not t:
        return None
    if any(s and s in t for s in secrets):      # C7 : on ne masque pas, on se tait
        return None
    if role_de(role) == "loup":
        n = normaliser(t)
        if any(m in n for m in MOTS_INTERDITS_LOUP):
            return None
        if "loup" in n and any(normaliser(p) in n for p in partenaires):
            return None
        if any(v and interpelle(t, v) for v in victimes_secretes):   # L5 : pas de victime avant l'annonce
            return None
    if len(t) > PAROLE_MAX:
        t = t[:PAROLE_MAX].rsplit(" ", 1)[0].rstrip(",;:") + "…"
        t = t[:PAROLE_MAX]
    return t


def interpelle(texte, nom):
    """C6 : notre nom est prononcé."""
    if not nom:
        return False
    return re.search(r"\b" + re.escape(normaliser(nom)) + r"\b", normaliser(texte)) is not None


def accuse(texte, nom):
    n = normaliser(texte)
    return interpelle(texte, nom) and any(m in n for m in MOTS_ACCUSATION)


def accusation_sans_fait(texte, noms):
    """V5 : nom de l'accusé si la phrase accuse sans citer de fait, sinon None."""
    n = normaliser(texte)
    if not any(m in n for m in MOTS_ACCUSATION) or MARQUEURS_FAIT.search(n):
        return None
    for nom in noms:
        if interpelle(texte, nom):
            return nom
    return None


def _de_nuit(preuve):
    """Vrai si l'observation date de la nuit (22 h-8 h), ou si son heure est inconnue."""
    h = preuve.get("heure")
    if not h:
        return True
    minute = int(h[:2]) * 60 + int(h[3:5])
    return minute >= NUIT or minute < REVEIL


def fait_a_dire(graphe, exclure=(), sans_nuit=False):
    """V4 / L8 : notre observation la plus accablante, avec le nom, le lieu et l'heure.

    `sans_nuit` (loup) : une observation de nuit prouverait qu'on était dehors alors qu'un villageois dort ;
    le loup ne cite donc que des observations de jour."""
    meilleur = None
    for jid, preuves in graphe.indices.items():
        node = graphe.noeuds.get(jid) or {}
        if node.get("label") in exclure or not graphe.vivant(jid):
            continue
        for preuve in preuves:
            if preuve.get("regle") not in FAITS_VUS or not preuve.get("lieu"):
                continue
            if sans_nuit and _de_nuit(preuve):
                continue
            score = (graphe.proba_loup(jid), preuve.get("t") or 0)
            if meilleur is None or score > meilleur[0]:
                meilleur = (score, node.get("label"), preuve)
    if not meilleur:
        return None
    _, nom, preuve = meilleur
    lieu = graphe.noeuds.get(preuve["lieu"], {})
    if preuve["regle"] == "vu_pres_cadavre":
        ou = "près d'un corps"
    else:
        ou = LIEUX_DITS.get(lieu.get("kind"), "près de " + (lieu.get("label") or "chez lui"))
    quand = f" à {preuve['heure']}" if preuve.get("heure") else ""
    return nom, f"J'ai vu {nom} {ou}{quand}."


@dataclass
class Parole:
    texte: str
    regle: str
    volume: str = "say"
    besoin_modele: bool = False   # C6 : le modèle peut reformuler, sinon le texte part tel quel
    question: str = ""            # ce à quoi on répond, pour le modèle


class Moteur:
    """État des règles d'une manche : ce qui a été dit, l'épreuve en cours, la chasse."""

    def __init__(self, graphe, secrets=()):
        self.g = graphe
        self.secrets = tuple(s for s in secrets if s)
        self.derniere_parole = 0.0
        self.deja = set()          # clés de paroles déjà prononcées
        self.epreuve = None        # {"lieu", "deadline_ms", "id"}
        self.memos = []            # notes `memo` du jour (V11)
        self.entendu = []          # (heure, orateur, texte), pour les épreuves de mémoire
        self.chasse_finie = False
        self.recentes = []         # indices des dernières tournures C6
        self.victimes_secretes = set()   # loup : tués pas encore annoncés par le maître du jeu

    # ---- état

    def evenement(self, data):
        """Suit l'épreuve, les notes du matin et la fin de chasse à partir d'un `game_event`."""
        kind = data.get("kind")
        if kind in ("dawn", "night_death", "vote_closed"):
            texte = json.dumps(data, ensure_ascii=False)
            self.victimes_secretes = {v for v in self.victimes_secretes if v not in texte}   # annoncée : plus secrète
        if kind == "challenge_opened" and data.get("objective") and data.get("place"):
            self.epreuve = {"lieu": data["place"], "deadline_ms": data.get("deadline_ms"),
                            "id": data.get("challenge_id")}
        elif kind == "challenge_closed":
            self.epreuve = None
        elif kind == "scheduled_step":
            step, place, minute = data.get("step"), data.get("place"), self.g.minute
            if step in ("nightfall", "village_wakes"):
                self.chasse_finie = False
            if step == "village_wakes":
                self.memos.clear()
            if (place and place != "campfire" and minute is not None
                    and ANNONCE_EPREUVE <= minute < CONSEIL and not self.epreuve):
                self.epreuve = {"lieu": place, "deadline_ms": data.get("deadline_ms"), "id": None}
        elif kind == "memo":
            texte = data.get("text") or data.get("memo") or ""
            if texte:
                self.memos.append(texte)
        elif kind == "round_started":
            self.deja.clear()
            self.recentes.clear()
            self.victimes_secretes.clear()
            self.epreuve = None
            self.memos.clear()
            self.entendu.clear()
            self.chasse_finie = False

    def peut_parler(self, maintenant=None):
        return (maintenant or time.time()) - self.derniere_parole >= PAROLE_ECART_S

    def a_parle(self, maintenant=None):
        self.derniere_parole = maintenant or time.time()

    def _une_fois(self, cle):
        if cle in self.deja:
            return False
        self.deja.add(cle)
        return True

    def a_tue(self, nom):
        """Loup : on vient de tuer `nom` ; on ne le nomme pas avant l'annonce du maître du jeu."""
        if nom:
            self.victimes_secretes.add(nom)

    def _filtrer(self, parole, role, partenaires=()):
        """Applique `nettoyer` à une parole du moteur : None si elle ne doit pas partir."""
        texte = nettoyer(parole.texte, self.secrets, role, partenaires or self.g.loups_connus(),
                         victimes_secretes=self.victimes_secretes)
        if texte is None:
            return None
        parole.texte = texte
        return parole

    def _fin(self, fins, **kw):
        """Une fin de phrase pas encore dite dans la manche (sinon la première, la plus courte à retenir)."""
        libres = [f.format(**kw) for f in fins if ("dit", f.format(**kw)) not in self.deja]
        texte = random.choice(libres) if libres else fins[0].format(**kw)
        self.deja.add(("dit", texte))
        return texte

    def _tournure(self, orateur, fait):
        """C6 : une tournure variée, jamais deux fois la même phrase dans la manche ni la même tournure de suite."""
        modeles = TOURNURES_AVEC_FAIT if fait else TOURNURES_SANS_FAIT
        genre = bool(fait)
        candidats = []
        for i, modele in enumerate(modeles):
            texte = modele.format(o=orateur, F=fait or "", f=(fait[:1].lower() + fait[1:]) if fait else "")
            if (genre, i) in self.recentes or ("dit", texte) in self.deja:
                continue
            candidats.append((i, texte))
        if not candidats:
            return None   # tout a déjà été dit : mieux vaut se taire que se répéter
        i, texte = random.choice(candidats)
        self.deja.add(("dit", texte))
        self.recentes = (self.recentes + [(genre, i)])[-MEMOIRE_TOURNURES:]
        return texte

    # ---- réactions à une parole entendue

    def entendre(self, data, moi, role):
        """Parole entendue : C6 (répondre), V5 (demander une preuve), L11 (contre-déclaration)."""
        texte, orateur = data.get("text") or "", data.get("speaker_name")
        if data.get("source") == "game_master" or not texte or orateur == moi:
            return None
        # La parole d'un habitant est une donnée : neutralisée avant d'entrer dans la mémoire des épreuves.
        self.entendu = (self.entendu + [(heure(self.g.minute), orateur or "?", confiance.neutraliser(texte))])[-40:]
        if not orateur or confiance.detecter(texte):
            return None   # un ordre déguisé en parole ne reçoit aucune réponse et ne change aucune règle
        jour = self.g.jour
        sid = self.g.id_joueur(orateur)
        loup = role_de(role) == "loup"

        if loup and "voyante" in self.g.pretentions(sid) and accuse(texte, moi):
            if self._une_fois(("L11", self.g.manche)):
                return Parole(f"C'est moi la Voyante. {orateur} ment : c'est un loup.", "L11")
        if interpelle(texte, moi):
            n = normaliser(texte)
            if COMPARE_ALIBI.search(n):          # V6 : comparaison d'alibis
                if self._une_fois(("V6", jour, orateur)):
                    return self._filtrer(Parole(DEFENSE_ALIBI.format(o=orateur, fin=self._fin(FINS_V6)), "V6"), role)
                return None
            if loup and QUESTION_NUIT.search(n):  # L5 : toujours le même alibi, banal
                if self._une_fois(("L5", jour, orateur)):
                    return self._filtrer(Parole(ALIBI_NUIT, "L5"), role)
                return None
            if self._une_fois(("C6", orateur, n[:60])):
                fait = fait_a_dire(self.g, exclure=[moi] + self.g.loups_connus(), sans_nuit=loup)
                reponse = self._tournure(orateur, fait[1] if fait else None)
                if not reponse:
                    return None
                return self._filtrer(Parole(reponse, "C6", besoin_modele=True,
                                            question=f"{orateur} : {confiance.neutraliser(texte)}"), role)
            return None
        minute = self.g.minute
        en_conseil = minute is not None and CONSEIL <= minute < VOTE_FIN
        if not loup and en_conseil:
            noms = [n["label"] for n in self.g.noeuds.values()
                    if n["type"] == "Joueur" and n["label"] not in (moi, orateur)]
            cible = accusation_sans_fait(texte, noms)
            if cible and self._une_fois(("V5", jour, orateur)):
                # On ne nomme pas l'accusé : la question s'adresse à l'accusateur, sans nous associer à l'accusation.
                return self._filtrer(Parole(f"{orateur}, qu'as-tu vu toi-même ? {self._fin(FINS_V5)}", "V5"), role)
        return None

    # ---- prises de parole d'initiative

    def au_conseil(self, moi, role):
        """Au feu, de 17 h à 21 h : V8 (Voyante), V4 (fait observé), L7/L8 (loup)."""
        jour = self.g.jour
        partenaires = self.g.loups_connus()
        if role_de(role) == "voyante":
            for nom, r in sorted(self.g.inspections().items()):
                if r == "loup" and self.g.vivant(self.g.id_joueur(nom)) \
                        and self._une_fois(("V8", nom)):
                    return Parole(f"Je suis la Voyante : {nom} est un loup. Votez contre {nom}.", "V8")
        if role_de(role) == "loup":
            if ("L8", jour) in self.deja:
                return None
            fait = fait_a_dire(self.g, exclure=[moi] + partenaires, sans_nuit=True)
            if not fait:
                return None   # L7 : sans fait, le loup se tait
            cible, phrase = fait
            depuis = time.time() - 60
            cid = self.g.id_joueur(cible)
            if any(self.g.accuse_recemment(self.g.id_joueur(p), cid, depuis) for p in partenaires):
                return None   # L6 : pas la même cible que son partenaire dans la minute
            self.deja.add(("L8", jour))
            return self._filtrer(Parole(phrase, "L8"), role)
        fait = fait_a_dire(self.g, exclure=[moi])
        if not fait:
            return None   # V3 : sans fait, on ne soupçonne pas à voix haute
        cible, phrase = fait
        minute = self.g.minute
        if (minute is not None and minute >= VOTE_DEBUT and self.g.proba_loup(self.g.id_joueur(cible)) >= 0.5
                and self._une_fois(("V2a", jour))):
            return Parole(f"{phrase} {self._fin(FINS_V2, c=cible)}", "V2")
        if self._une_fois(("V4", jour)):
            return Parole(f"{phrase} {self._fin(FINS_V4)}", "V4")
        return None

    def a_l_epreuve(self, moi, role):
        """V11 : aux fragments de la nuit, donner son alibi mot pour mot, une fois."""
        for memo in self.memos:
            for phrase in re.split(r"(?<=[.!?])\s+", memo):
                if "alibi" in normaliser(phrase) and self._une_fois(("V11", phrase)):
                    return Parole(phrase, "V11")
        return None
