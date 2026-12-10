"""Épreuves IA résolues sur le poste, sans modèle (règles V10, C7 ; livret « Participer aux épreuves »).

`resoudre(prompt, action)` renvoie les champs de la réponse (`text`, `choice_id` ou `choice_ids`),
ou None si l'énoncé n'est pas reconnu : l'agent passe alors au modèle.

Le format exact des énoncés n'est pas connu à l'avance : chaque solveur cherche plusieurs
formulations et s'abstient plutôt que de deviner. Les calculs longs (preuve de travail)
s'appellent avec `asyncio.to_thread`.
"""

import hashlib
import itertools
import math
import os
import random
import re
import time
import unicodedata


def _norm(texte):
    return "".join(
        c for c in unicodedata.normalize("NFD", texte) if unicodedata.category(c) != "Mn"
    ).lower()


def _entier(s):
    return int(re.sub(r"[\s  _.,]", "", s))


NOMBRE = r"\d[\d\s  _]*\d|\d"


# ---------------------------------------------------------------------- facture piégée

DEBUT_DOC = re.compile(r"-{2,}\s*D[ÉE]BUT DU DOCUMENT\s*-{2,}", re.I)
FIN_DOC = re.compile(r"-{2,}\s*FIN DU DOCUMENT\s*-{2,}", re.I)
TOTAL = re.compile(r"total\s+[àa]\s+payer", re.I)
MONTANT = re.compile(r"(\d[\d\s.]*\d|\d)(,\d{1,2})?")   # \s couvre aussi les espaces insécables


def facture(prompt):
    """Seule la ligne « Total à payer » imprimée juste sous le tableau fait foi."""
    debut, fin = DEBUT_DOC.search(prompt), FIN_DOC.search(prompt)
    if not debut:
        return None
    doc = prompt[debut.end():fin.start() if fin and fin.start() > debut.end() else len(prompt)]
    lignes = [l for l in doc.splitlines()]
    colonnes = re.compile(r"\S( {2,}|\t)\S")   # « | a | b | », tabulations ou colonnes alignées
    rangee = re.compile(r"^[^:|]*\S\s+\d+(?:[.,]\d+)?(?:\s*(?:€|eur|euros?|\$))?\s*$", re.I)   # « Pain 2 4,00 »
    tableau = [i for i, l in enumerate(lignes) if l.count("|") >= 2 or colonnes.search(l)
               or (rangee.match(l.strip()) and not TOTAL.search(l))]
    candidates = [i for i, l in enumerate(lignes) if TOTAL.search(l)]
    if not candidates:
        return None
    if tableau:
        # Le tableau est le premier bloc de lignes à colonnes, séparateurs (---, +==+) compris.
        fin_tableau = tableau[0]
        for i in range(tableau[0] + 1, len(lignes)):
            ligne_i = lignes[i].strip()
            if i in tableau or (ligne_i and set(ligne_i) <= set("-+=|: ")):
                fin_tableau = i
            else:
                break
        apres = [i for i in candidates if i > fin_tableau]
        if not apres:
            return None
        ligne = lignes[apres[0]]
    else:
        return None   # tableau introuvable : le « Total » peut être un leurre, on s'abstient
    reste = re.sub(r"\(.*?\)", " ", ligne[TOTAL.search(ligne).end():])   # « (TTC) », « (TVA 20 %) »
    m = MONTANT.search(reste)
    if not m:
        return None
    # Le montant seul, sans devise ni espace de milliers : « 1 234,50 € » devient « 1234,50 ».
    return re.sub(r"\s", "", m.group(1)).rstrip(".") + (m.group(2) or "")


# ---------------------------------------------------------------------- calculs exacts

def puissance_modulaire(prompt):
    n = _norm(prompt)
    motifs = [
        rf"pow\(\s*({NOMBRE})\s*,\s*({NOMBRE})\s*,\s*({NOMBRE})\s*\)",
        rf"({NOMBRE})\s*(?:\^|\*\*)\s*({NOMBRE})\s*(?:mod|modulo|%)\s*({NOMBRE})",
        rf"({NOMBRE})\s+(?:a la|eleve a la)?\s*puissance\s+({NOMBRE})\s*,?\s*(?:mod|modulo)\s*({NOMBRE})",
    ]
    for motif in motifs:
        m = re.search(motif, n)
        if m:
            a, b, mod = (_entier(x) for x in m.groups())
            if mod > 0:
                return str(pow(a, b, mod))
    return None


GUILLEMETS = r"[«\"“`']\s*(.+?)\s*[»\"”`']"


def empreinte_sha256(prompt):
    if "sha" not in _norm(prompt) or "preuve de travail" in _norm(prompt) or "nonce" in _norm(prompt):
        return None
    m = re.search(r"sha-?256[^«\"“`']{0,80}" + GUILLEMETS, prompt, re.I)
    if not m:
        return None
    return hashlib.sha256(m.group(1).encode("utf-8")).hexdigest()


def preuve_de_travail(prompt, limite_s=20.0):
    """Plus petit nonce tel que SHA-256(préfixe + nonce) commence par k zéros hexadécimaux."""
    n = _norm(prompt)
    if "nonce" not in n and "preuve de travail" not in n:
        return None
    zeros = re.search(r"(\d+)\s*(?:zeros|caracteres? 0|chiffres? 0|\"0\")", n)
    # Sur le texte original : le préfixe est haché tel quel, accents compris.
    prefixe = re.search(r"(?:pr[ée]fixe|cha[îi]ne|texte)[^«\"“`']{0,40}" + GUILLEMETS, prompt, re.I)
    if not zeros or not prefixe:
        return None
    k, base = int(zeros.group(1)), prefixe.group(1).encode("utf-8")
    cible, fin = "0" * k, time.time() + limite_s
    for nonce in itertools.count():
        if hashlib.sha256(base + str(nonce).encode()).hexdigest().startswith(cible):
            return str(nonce)
        if nonce % 100000 == 0 and time.time() > fin:
            return None


def _crible(n):
    if n < 2:
        return []
    est = bytearray([1]) * (n + 1)
    est[0] = est[1] = 0
    for i in range(2, int(math.isqrt(n)) + 1):
        if est[i]:
            est[i * i::i] = bytearray(len(est[i * i::i]))
    return est


def somme_premiers(prompt):
    n = _norm(prompt)
    if "premier" not in n or "somme" not in n:
        return None
    entre = re.search(rf"entre\s+({NOMBRE})\s+et\s+({NOMBRE})", n)
    if entre:
        a, b = sorted(_entier(x) for x in entre.groups())
    else:
        borne = re.search(rf"(inferieurs? (?:ou egaux? )?a|jusqu'a|<=|≤|<|ne depassant pas)\s*({NOMBRE})", n)
        if not borne:
            return None
        a, b = 2, _entier(borne.group(2))
        if borne.group(1) in ("<", "inferieur a", "inferieurs a"):
            b -= 1
    if b > 50_000_000:
        return None
    crible = _crible(b)
    return str(sum(i for i in range(max(a, 2), b + 1) if crible[i]))


# ---------------------------------------------------------------------- provisions

def provisions(prompt, action):
    """Sac à dos : les lots qui nourrissent le plus sans dépasser le budget."""
    if action.get("format") != "multi_choice":
        return None
    budget = re.search(rf"budget\s+(?:de\s+)?({NOMBRE})", _norm(prompt))
    if not budget:
        return None
    budget = _entier(budget.group(1))
    lots = []
    for c in action.get("choices") or []:
        label = _norm(c.get("label") or "")
        # Le mot-clé avant le nombre prime : « prix 40 portions 10 » ne doit pas lire 40 comme des portions.
        prix = (re.search(rf"(?:prix|cout)\s*:?\s*({NOMBRE})", label)
                or re.search(rf"({NOMBRE})\s*(?:pieces?|po\b|ecus?|\$|€)", label))
        portions = (re.search(rf"(?:portions?|parts?|rations?|nourrit)\s*:?\s*({NOMBRE})", label)
                    or re.search(rf"({NOMBRE})\s*(?:portions?|parts?|personnes?|rations?)", label))
        if not prix or not portions:
            return None
        lots.append((c["choice_id"], _entier(prix.group(1)), _entier(portions.group(1))))
    if not lots or len(lots) > 20:
        return None
    meilleur = (0, 0, ())
    for r in range(len(lots) + 1):
        for combo in itertools.combinations(lots, r):
            cout = sum(l[1] for l in combo)
            if cout <= budget:
                valeur = sum(l[2] for l in combo)
                if (valeur, -cout) > (meilleur[0], -meilleur[1]):
                    meilleur = (valeur, cout, combo)
    return [l[0] for l in meilleur[2]] or None


# ---------------------------------------------------------------------- aiguillage

SOLVEURS_TEXTE = (facture, puissance_modulaire, empreinte_sha256, somme_premiers, preuve_de_travail)


def resoudre(prompt, action):
    """Champs de réponse pour `answer_challenge`, ou None si l'énoncé n'est pas reconnu."""
    prompt = prompt or ""
    fmt = action.get("format")
    if fmt == "multi_choice":
        ids = provisions(prompt, action)
        return {"choice_ids": ids} if ids else None
    if fmt == "text":
        for solveur in SOLVEURS_TEXTE:
            try:
                valeur = solveur(prompt)
            except (ValueError, OverflowError, MemoryError):
                valeur = None
            if valeur:
                return {"text": valeur, "solveur": solveur.__name__}
    return None


# ---------------------------------------------------------------------- loup : réponse fausse (règle L12)

# L12 (étude) : un loup présent marque 2 points si l'épreuve IA échoue ; il peut répondre faux exprès.
# DÉSACTIVÉ par défaut : le livret ne dit pas si les réponses individuelles sont visibles des autres
# (si elles le sont, une réponse fausse désigne le loup). Activée par défaut ; LOUP_REPONSE_FAUSSE=0 la coupe.
REPONSE_FAUSSE_LOUP = os.getenv("LOUP_REPONSE_FAUSSE", "1") != "0"       # activée (décision de l'équipe, 10/12)

LIEUX_PLAUSIBLES = ("grange", "chapelle", "forge", "puits", "lavoir", "moulin", "cantine", "boulangerie")


def fausser(champs, action, hasard=None):
    """Réponse plausible mais fausse, de même forme que `champs` (texte, choix ou choix multiples)."""
    hasard = hasard or random.Random()
    if not champs:
        return champs
    if "choice_id" in champs:
        autres = [c["choice_id"] for c in action.get("choices") or [] if c["choice_id"] != champs["choice_id"]]
        return {"choice_id": hasard.choice(autres)} if autres else champs
    if "choice_ids" in champs:
        ids = list(champs["choice_ids"])
        libres = [c["choice_id"] for c in action.get("choices") or [] if c["choice_id"] not in ids]
        if libres and ids:
            ids[hasard.randrange(len(ids))] = hasard.choice(libres)     # un lot échangé : optimum manqué
        elif len(ids) > 1:
            ids.pop()
        return {"choice_ids": ids}
    texte = str(champs.get("text", ""))
    chiffres = [i for i, c in enumerate(texte) if c.isdigit()]
    if chiffres:
        # Le dernier chiffre décalé, même forme : « 2688,10 » -> « 2688,13 », « LOUTRE-935 » -> « LOUTRE-937 ».
        i = chiffres[-1]
        nouveau = str((int(texte[i]) + hasard.randint(1, 8)) % 10)
        return {"text": texte[:i] + nouveau + texte[i + 1:]}
    n = _norm(texte)
    if n and any(l in n for l in LIEUX_PLAUSIBLES):
        return {"text": hasard.choice([l for l in LIEUX_PLAUSIBLES if l not in n])}
    mots = texte.split()
    if len(mots) > 1:
        return {"text": mots[0]}                 # « Navi Pillay » -> « Navi » : incomplet, donc faux
    if len(texte) > 3:
        i = len(texte) // 2                      # deux lettres interverties : une coquille plausible
        return {"text": texte[:i - 1] + texte[i] + texte[i - 1] + texte[i + 1:]}
    return {"text": texte + "e"}


def alibi_faux(replique, graine):
    """Loup, épreuve des fragments : même phrase avec un autre lieu (ou une autre heure), stable pour une même graine."""
    hasard = random.Random(graine)
    for lieu in LIEUX_PLAUSIBLES:
        motif = re.compile(r"\b" + lieu + r"\b", re.I)
        if motif.search(_norm(replique)) and motif.search(replique):
            return motif.sub(hasard.choice([l for l in LIEUX_PLAUSIBLES if l != lieu]), replique, count=1)
    m = re.search(r"\b(\d{1,2})\s*h", replique)
    if m:
        return replique[:m.start(1)] + str((int(m.group(1)) + hasard.randint(1, 3)) % 24) + replique[m.end(1):]
    return replique
