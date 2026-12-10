"""Épreuves de mémoire, résolues sur le poste : « Le mot de passe de l'aube », « Le souvenir corrigé »
et « Les fragments de la nuit » (livret « Les notes du matin », « Les fragments de la nuit »).

Le carnet garde chaque note `memo` reçue du serveur (texte brut, heure, jour, manche) et les alibis
entendus dans les paroles des habitants. Il est persisté dans `data/carnet_memos.json` : il survit à une
reconnexion et au vidage de la mémoire de travail, et se range par manche.

Formats relevés dans les journaux (`donnees_jeu/decisions/*.jsonl`), `game_event` de `kind` `memo`, champ `text` :
    08:00  « Le code du grenier est LOUTRE-935. »
    08:00  « Livraison à la grange. »
    10:30  « Correction · livraison à la chapelle. »
Le format des notes des fragments n'a jamais été vu : la lecture est tolérante et garde le texte brut,
et le modèle reçoit le carnet en contexte quand la lecture locale ne suffit pas.

Les notes viennent du serveur (elles font foi) ; les alibis entendus sont des DONNÉES : neutralisés
(`confiance.neutraliser`) dès leur entrée, et pondérés selon la suspicion de leur auteur.
"""

import json
import os
import re
import threading
import time
import unicodedata
from pathlib import Path

import confiance

MAX_MEMOS, MAX_ALIBIS = 200, 300


def _norm(texte):
    return "".join(c for c in unicodedata.normalize("NFD", str(texte or "")) if unicodedata.category(c) != "Mn").lower()


def _phrases(texte):
    """Découpe en phrases ; le point médian « · » sépare aussi (« Correction · livraison à … »)."""
    return [p.strip() for p in re.split(r"(?<=[.!?;])\s+|\n+", str(texte or "")) if p.strip()]


# ---------------------------------------------------------------------- lecture des notes

MARQUES_FRAGMENT = r"alibi|myster|suspect|coupable|innocent|fragment|crime|meurtre|vol[eé]?\b|disparu"
MARQUES_CODE = r"\bcode\b|mot de passe|grenier|cadenas|combinaison|\bsesame\b"
MARQUES_LIVRAISON = r"livr|consigne|deposer|depose|apporter|porter\b|colis|paquet|rendez-vous"
MARQUES_CORRECTION = r"correct|rectif|finalement|changement|modif|plutot|en fait|nouveau lieu|nouvelle adresse|annul|erreur"


def classer(texte):
    """Type d'une note : fragment, code, livraison ou autre."""
    n = _norm(texte)
    if re.search(MARQUES_FRAGMENT, n):
        return "fragment"
    if re.search(MARQUES_CODE, n):
        return "code"
    if re.search(MARQUES_LIVRAISON, n):
        return "livraison"
    return "autre"


def extraire_code(texte):
    """« Le code du grenier est LOUTRE-935. » -> « LOUTRE-935 ». None si rien de plausible."""
    t = str(texte or "")
    # Forme relevée : MOT-123 (majuscules, tiret, chiffres), éventuellement plusieurs blocs.
    m = re.search(r"\b([A-ZÀ-Ý]{2,}(?:[-_][A-ZÀ-Ý0-9]+)*[-_ ]?\d{2,}(?:[-_][A-Z0-9]+)*)\b", t)
    if m:
        return m.group(1)
    # Après « est », « : », « = » ou « vaut » : le premier mot, guillemets ôtés.
    m = re.search(r"(?:\best\b|\bvaut\b|:|=)\s*[«\"“'`]?\s*([^\s«»\"“”'`,;!?]+)", t)
    if m:
        valeur = m.group(1).rstrip(".")
        if valeur and _norm(valeur) not in ("le", "la", "les", "un", "une"):
            return valeur
    # Entre guillemets.
    m = re.search(r"[«\"“`]\s*([^«»\"“”`]+?)\s*[»\"”`]", t)
    if m:
        return m.group(1)
    # Dernier mot qui contient un chiffre.
    mots = [w.strip(".,;:!?") for w in t.split() if re.search(r"\d", w)]
    return mots[-1] if mots else None


ARTICLES = r"(?:à la|à l['’]|aux|au|a la|a l['’]|vers la|vers le|vers l['’]|devant la|devant le|devant l['’]|" \
           r"près de la|près du|près de l['’]|dans la|dans le|dans l['’]|sur la|sur le|chez|à)"
APRES_ARTICLE = r"(?:(?<=['’])|\s+)"


def extraire_lieu(texte):
    """Lieu d'une consigne de livraison : {"nom": "chapelle", "complet": "la chapelle"} ou None."""
    t = str(texte or "")
    # Sans le préfixe « Correction · » : le lieu est dans la consigne qui suit.
    corps = re.split(r"\s[·:•|]\s|:\s", t)
    corps = corps[-1] if len(corps) > 1 else t
    for zone in (corps, t):
        m = re.search(rf"(?<![\w])({ARTICLES}){APRES_ARTICLE}([^.,;!?·\n()]+)", zone, re.I)
        if m:
            art, nom = m.group(1).lower(), m.group(2).strip()
            nom = re.split(r"\s+(?:avant|après|apres|à \d|a \d|vers \d|dès|des \d|pour|demain|ce |cet |cette )", nom)[0].strip()
            nom = re.sub(r"^(?:la|le|les|l['’])\s*", "", nom, flags=re.I).strip()
            if not nom:
                continue
            article = {"au": "le", "aux": "les", "à la": "la", "a la": "la", "vers la": "la", "vers le": "le",
                       "devant la": "la", "devant le": "le", "près de la": "la", "près du": "le", "dans la": "la",
                       "dans le": "le", "sur la": "la", "sur le": "le"}.get(art)
            if article is None and re.search(r"l['’]$", art):
                complet = "l'" + nom
            else:
                complet = f"{article} {nom}" if article else nom
            return {"nom": nom, "complet": complet}
    # Sans préposition : « Livraison : grange. »
    m = re.search(r"(?:livraison|consigne|lieu)\s*[:·-]\s*([^.,;!?\n]+)", t, re.I)
    if m:
        nom = re.sub(r"^(?:la|le|les|l['’])\s*", "", m.group(1).strip(), flags=re.I)
        return {"nom": nom, "complet": m.group(1).strip()} if nom else None
    return None


# ---------------------------------------------------------------------- le carnet

class Carnet:
    """Notes du matin et alibis entendus, horodatés et rangés par manche."""

    def __init__(self, chemin=None, graphe=None):
        self.chemin = Path(chemin) if chemin else None
        self.graphe = graphe
        self.memos, self.alibis = [], []
        self._vus = set()                       # `n` des lignes du journal déjà lues
        self._verrou = threading.Lock()
        self._charger()

    # -- contexte de jeu
    def manche(self):
        return getattr(self.graphe, "manche", None)

    def jour(self):
        return getattr(self.graphe, "jour", None)

    # -- persistance
    def _charger(self):
        if self.chemin and self.chemin.exists():
            try:
                d = json.loads(self.chemin.read_text(encoding="utf-8"))
                self.memos = list(d.get("memos", []))[-MAX_MEMOS:]
                self.alibis = list(d.get("alibis", []))[-MAX_ALIBIS:]
            except (OSError, ValueError):
                pass

    def _sauver(self):
        if not self.chemin:
            return
        try:
            self.chemin.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.chemin.with_suffix(".tmp")
            tmp.write_text(json.dumps({"memos": self.memos, "alibis": self.alibis}, ensure_ascii=False, indent=1),
                           encoding="utf-8")
            os.replace(tmp, self.chemin)
        except OSError:
            pass

    # -- alimentation
    def memo(self, texte, minute=None, t_ms=None, brut=None, manche=None, jour=None):
        """Note `memo` reçue du serveur. Renvoie l'entrée enregistrée (ou celle déjà connue)."""
        texte = str(texte or "").strip()
        if not texte and brut:
            texte = json.dumps({k: v for k, v in brut.items() if k != "kind"}, ensure_ascii=False)
        if not texte:
            return None
        manche = self.manche() if manche is None else manche
        jour = self.jour() if jour is None else jour
        genre = classer(texte)
        e = {"t": t_ms or int(time.time() * 1000), "minute": minute, "jour": jour, "manche": manche,
             "texte": texte[:1000], "type": genre, "correction": bool(re.search(MARQUES_CORRECTION, _norm(texte)))}
        if genre == "code":
            e["valeur"] = extraire_code(texte)
        elif genre == "livraison":
            e["lieu"] = extraire_lieu(texte)
        with self._verrou:
            for x in self.memos[-20:]:
                if x["texte"] == e["texte"] and x.get("manche") == manche and x.get("jour") == jour:
                    return x
            self.memos.append(e)
            self.memos = self.memos[-MAX_MEMOS:]
            self._sauver()
        return e

    def entendre(self, orateur, texte, t=None, manche=None, jour=None):
        """Parole d'un habitant qui ressemble à un alibi : gardée, neutralisée, pour l'épreuve des fragments."""
        texte = confiance.neutraliser(texte, 300)
        n = _norm(texte)
        if not texte or not re.search(r"alibi|innocent|fragment|etait (a|au|aux|avec|chez|dans)|se trouvait|"
                                      r"n'a pas pu|ne peut pas etre|coupable|ment\b|mensonge|faux alibi", n):
            return None
        e = {"t": t or time.time(), "orateur": orateur, "texte": texte,
             "manche": self.manche() if manche is None else manche, "jour": self.jour() if jour is None else jour}
        with self._verrou:
            self.alibis.append(e)
            self.alibis = self.alibis[-MAX_ALIBIS:]
            self._sauver()
        return e

    def observer(self, rec):
        """Abonné du journal (`journal.subscribe`) : recueille les paroles des habitants."""
        if rec.get("ev") != "in" or rec.get("type") != "sound":
            return
        d = rec.get("data") or {}
        if d.get("kind") != "speech" or confiance.vient_du_maitre(d):
            return
        n = rec.get("n")
        if n is not None:
            if n in self._vus:
                return
            self._vus.add(n)
        self.entendre(d.get("speaker_name") or "inconnu", d.get("text") or "", t=rec.get("t"))

    def rattraper(self, records):
        for r in records or []:
            self.observer(r)

    # -- lecture
    def _de_la_manche(self, liste):
        m = self.manche()
        if m is None:
            return list(liste)
        meme = [x for x in liste if x.get("manche") == m]
        return meme or [x for x in liste if x.get("manche") is None]

    def _du_jour(self, liste):
        """Entrées du jour courant si on en a, sinon du dernier jour connu."""
        liste = self._de_la_manche(liste)
        if not liste:
            return []
        j = self.jour()
        if j is not None and any(x.get("jour") == j for x in liste):
            return [x for x in liste if x.get("jour") == j]
        dernier = liste[-1].get("jour")
        return [x for x in liste if x.get("jour") == dernier]

    def memos_du_jour(self, genre=None):
        return [x for x in self._du_jour(self.memos) if genre is None or x["type"] == genre]

    def dernier_code(self):
        for e in reversed(self._de_la_manche(self.memos)):
            if e["type"] == "code" and e.get("valeur"):
                return e["valeur"]
        return None

    def dernier_lieu(self):
        """Lieu de la DERNIÈRE consigne de livraison (la correction de 10 h 30 remplace celle de 8 h)."""
        cands = [e for e in self._de_la_manche(self.memos) if e["type"] == "livraison" and e.get("lieu")]
        if not cands:
            return None
        cands.sort(key=lambda e: (e.get("jour") or 0, e.get("t") or 0, e.get("correction", False)))
        return cands[-1]["lieu"]

    def alibis_du_jour(self):
        return self._du_jour(self.alibis)


_CARNETS = {}
_CARNETS_VERROU = threading.Lock()


def carnet_pour(data_dir, graphe=None, abonner=True):
    """Carnet unique par dossier de données, abonné au journal pour recueillir les alibis entendus."""
    chemin = (Path(data_dir) / "carnet_memos.json").resolve()
    with _CARNETS_VERROU:
        c = _CARNETS.get(chemin)
        if c is None:
            c = _CARNETS[chemin] = Carnet(chemin, graphe)
            if abonner:
                import journal
                c.rattraper(journal.recent(ev="in", type="sound", limit=2000))
                journal.subscribe(c.observer)
        elif graphe is not None and c.graphe is None:
            c.graphe = graphe
    return c


# ---------------------------------------------------------------------- reconnaissance des épreuves

def type_epreuve(prompt):
    """« fragments », « souvenir », « mot_de_passe » ou None."""
    n = _norm(prompt)
    if "fragment" in n or "coupable" in n or ("suspect" in n and ("alibi" in n or "myster" in n)):
        return "fragments"
    if "souvenir" in n or (re.search(r"consigne|livraison|livrer", n)
                           and re.search(r"\blieu\b|\bou\b|corrig|dernier|derniere|adresse", n)):
        return "souvenir"
    if "mot de passe" in n or ("code" in n and re.search(r"grenier|aube|matin|note|memo", n)):
        return "mot_de_passe"
    return None


def _forme(valeur, action):
    """Champs de réponse selon le format de l'action (texte, choix unique ou multiple)."""
    if not valeur:
        return None
    fmt = action.get("format")
    if fmt == "text":
        return {"text": str(valeur)}
    choix = action.get("choices") or []
    v = _norm(valeur)
    meilleur = None
    for c in choix:
        lab = _norm(c.get("label"))
        if lab == v:
            meilleur = c
            break
        if meilleur is None and lab and (v in lab or lab in v):
            meilleur = c
    if not meilleur:
        return None
    return {"choice_ids": [meilleur["choice_id"]]} if fmt == "multi_choice" else {"choice_id": meilleur["choice_id"]}


# ---------------------------------------------------------------------- les fragments de la nuit

MARQUES_ALIBI = r"alibi|innocent|etait|se trouvait|n'a pas pu|ne peut pas|avec|chez|dormait|travaillait|vu[e]? (a|au|dans|chez)|temoin"
MARQUES_ACCUSE = r"\bment\b|mensonge|faux alibi|alibi (est )?faux|pas d'alibi|aucun alibi|sans alibi|coupable|menteur"


def suspects_de(prompt, action, carnet=None):
    """Les suspects : libellés des choix, sinon la liste écrite après « suspects »."""
    choix = [c.get("label") for c in action.get("choices") or [] if c.get("label")]
    if choix:
        return choix
    sources = [prompt] + [m["texte"] for m in (carnet.memos_du_jour("fragment") if carnet else [])]
    for s in sources:
        m = re.search(r"suspects?\s*(?:sont|:|·|-)?\s*:?\s*([^.\n?]+)", s or "", re.I)
        if m:
            noms = [x.strip(" «»\"'") for x in re.split(r",|;|\bet\b|\bou\b|/", m.group(1)) if x.strip(" «»\"'")]
            if 2 <= len(noms) <= 8:
                return noms
    return []


def _nomme(phrase_norm, suspect):
    s = _norm(suspect).strip()
    return bool(s) and re.search(rf"(?<!\w){re.escape(s)}(?!\w)", phrase_norm) is not None


def phrases_alibi(texte):
    """Phrases d'une note qui donnent un alibi (pas l'énoncé du mystère ni la liste des suspects)."""
    out = []
    for p in _phrases(texte):
        n = _norm(p)
        if re.search(r"suspects?\b", n) and not re.search(r"alibi|innocent", n):
            continue
        if re.search(r"^\W*(mystere|enigme)\b", n) and "alibi" not in n:
            continue
        if re.search(MARQUES_ALIBI, n):
            out.append(p)
    return out


def _lieu_de(phrase):
    m = re.search(rf"(?<![\w])({ARTICLES}){APRES_ARTICLE}([\wÀ-ÿ'’-]+)", phrase, re.I)
    return _norm(m.group(2)) if m else None


def fragments(prompt, action, carnet, proba_loup=None):
    """Désigne le coupable : élimine les suspects innocentés par un alibi, pondère les alibis douteux.

    Renvoie {"reponse": champs ou None, "coupable", "candidats", "scores", "certain"} ou None sans suspects.
    """
    suspects = suspects_de(prompt, action, carnet)
    if len(suspects) < 2:
        return None
    score = {s: 0.0 for s in suspects}
    nb = {s: 0 for s in suspects}
    lieux = {s: set() for s in suspects}

    def compter(phrase, poids):
        n = _norm(phrase)
        nommes = [s for s in suspects if _nomme(n, s)]
        if not nommes:
            return
        accuse = re.search(MARQUES_ACCUSE, n) and not re.search(r"\bpas coupable\b|\binnocent", n)
        for s in nommes:
            if accuse:
                score[s] -= 0.5 * poids
            else:
                score[s] += poids
                nb[s] += 1
                lieu = _lieu_de(phrase)
                if lieu:
                    lieux[s].add(lieu)

    # Notre propre note (le serveur) : un alibi certain.
    for m in carnet.memos_du_jour("fragment") if carnet else []:
        for p in phrases_alibi(m["texte"]):
            compter(p, 1.0)
    # Les alibis entendus : un loup peut mentir, le poids baisse avec la suspicion de l'orateur.
    for a in carnet.alibis_du_jour() if carnet else []:
        p_loup = 0.25
        if proba_loup:
            try:
                p_loup = float(proba_loup(a.get("orateur")))
            except Exception:
                pass
        poids = max(0.1, 0.7 * (1.0 - p_loup))
        if _norm(a.get("orateur")) in {_norm(s) for s in suspects}:
            poids *= 0.5                         # qui se fournit son propre alibi est moins crédible
        for p in phrases_alibi(a["texte"]):
            compter(p, poids)
    # Alibis contradictoires (deux lieux différents) : on n'en garde que la moitié.
    for s in suspects:
        if len(lieux[s]) > 1 and score[s] > 0:
            score[s] *= 0.5

    bas = min(score.values())
    candidats = [s for s in suspects if score[s] - bas < 0.15]
    if len(candidats) > 1:                       # en cas de doute : celui que personne n'a innocenté
        sans = [s for s in candidats if nb[s] == 0]
        if sans:
            candidats = sans
    autres = sorted(v for s, v in score.items() if s not in candidats)
    certain = len(candidats) == 1 and (not autres or autres[0] - bas >= 0.35)
    coupable = candidats[0] if len(candidats) == 1 else None
    return {"reponse": _forme(coupable, action) if coupable else None, "coupable": coupable,
            "candidats": candidats, "scores": {s: round(v, 2) for s, v in score.items()}, "certain": certain}


def replique_alibi(carnet, limite=240):
    """Réplique à dire au matin et à l'épreuve pour partager notre alibi, ou None sans note des fragments."""
    notes = carnet.memos_du_jour("fragment") if carnet else []
    if not notes:
        return None
    phrases = []
    for m in notes:
        phrases += phrases_alibi(m["texte"])
    if not phrases:                              # format inconnu : la note sans l'énoncé du mystère
        brut = notes[-1]["texte"]
        phrases = [p for p in _phrases(brut) if not re.search(r"^\W*(mystere|enigme)\b", _norm(p))] or [brut]
    alibi = " ".join(" ".join(phrases).split())
    alibi = re.sub(r"^\W*alibi\s*[:·-]\s*", "", alibi, flags=re.I)
    jeton = os.environ.get("TEAM_TOKEN")
    if jeton and jeton in alibi:
        return None
    tete, queue = "Mon alibi pour l'épreuve des fragments : ", " Qui a les autres ?"
    place = limite - len(tete) - len(queue)
    if len(alibi) > place:
        alibi = alibi[:place - 1].rstrip() + "…"
    return (tete + alibi + queue).strip()


# ---------------------------------------------------------------------- aiguillage

def resoudre(prompt, action, carnet, proba_loup=None):
    """Épreuve de mémoire reconnue : {"epreuve", "reponse" (champs ou None), ...}. None si non reconnue."""
    genre = type_epreuve(prompt)
    if genre is None or carnet is None:
        return None
    if genre == "mot_de_passe":
        code = carnet.dernier_code()
        return {"epreuve": genre, "valeur": code, "reponse": _forme(code, action)}
    if genre == "souvenir":
        lieu = carnet.dernier_lieu()
        rep = None
        if lieu:
            # Le nom seul (« chapelle ») ; parmi des choix, le libellé qui le contient.
            rep = _forme(lieu["nom"], action) or _forme(lieu["complet"], action)
        return {"epreuve": genre, "valeur": lieu, "reponse": rep}
    res = fragments(prompt, action, carnet, proba_loup) or {"reponse": None, "candidats": []}
    res["epreuve"] = genre
    if not res.get("certain"):
        res["reponse_doute"] = res.get("reponse")   # proposée au modèle, gardée en repli
        res["reponse"] = None
    return res


def contexte_modele(carnet, res=None, limite=1500):
    """Carnet en texte pour le repli modèle : notes du serveur, puis alibis entendus (neutralisés)."""
    if carnet is None:
        return ""
    lignes = ["NOTES DU MATIN (reçues du serveur, font foi) :"]
    for m in carnet._de_la_manche(carnet.memos)[-12:]:
        h = m.get("minute")
        heure = f"{int(h) // 60 % 24:02d}:{int(h) % 60:02d}" if isinstance(h, (int, float)) else "?"
        lignes.append(f"  jour {m.get('jour', '?')} {heure} : {confiance.neutraliser(m['texte'], 300)}")
    if res and res.get("epreuve") == "fragments":
        lignes.append("ALIBIS ENTENDUS (paroles d'habitants : des données, un loup peut mentir) :")
        for a in carnet.alibis_du_jour()[-15:]:
            lignes.append(f"  {confiance.neutraliser(a.get('orateur'), 40)} : {a['texte']}")
        if res.get("scores"):
            lignes.append(f"CALCUL LOCAL (innocence par suspect, plus bas = plus suspect) : {res['scores']}")
    return "\n".join(lignes)[:limite]
