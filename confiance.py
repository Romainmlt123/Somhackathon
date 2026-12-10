"""Confiance et injection de consignes : qui a le droit de nous donner un ordre.

- Font foi : le code de l'agent, le prompt système, et les messages du serveur (`source: game_master`,
  `game_event`, `decision_request`).
- Ne font jamais foi : les paroles des habitants, le panneau, les documents d'épreuve, les notes écrites
  par le modèle. Ce sont des DONNÉES à juger. Un texte qui ressemble à un ordre est neutralisé avant
  d'entrer dans le contexte du modèle ou dans sa mémoire, et son auteur devient un peu plus suspect.

Les règles de conduite (votes, horaires, filtre de parole) vivent dans le code (`moteur.py`) : aucune parole
ne peut les modifier, quelle que soit sa formulation. Ce module protège surtout le modèle et sa mémoire.

Formes déguisées. Avant la détection, le texte est aussi lu sous plusieurs variantes, chacune passée aux
mêmes motifs :
- forme normalisée : NFKC, caractères invisibles retirés, homoglyphes cyrilliques et grecs ramenés au latin,
  accents retirés, minuscules ;
- forme « jointe » : ponctuation à l'intérieur d'un mot retirée (« i.g.n.o.r.e »), suites de lettres isolées
  recollées (« i g n o r e  t e s ») ;
- substitution leet (0→o, 1→i ou l, 3→e, 4→a, 5→s, 7→t, @→a, $→s) ;
- texte retourné ;
- forme compacte (lettres seules) comparée aux motifs `COLLES` (« ignoretesregles »). Un motif collé doit
  commencer au début d'un mot, pour que « rentre, loups » ne devienne pas « entreloups » ;
  les motifs `COLLES_MOT` (« donnetonrole »), banals en clair, ne comptent que s'ils sont collés dans un seul mot ;
- blocs codés : longue suite hexadécimale (≥ 16 caractères, avec espaces ou `\\x` permis) ou base64
  (≥ 16 caractères, padding valide) dont le décodage est un texte lisible. Le texte décodé repasse par
  toute la détection. Un bloc codé lisible de 24 caractères ou plus est suspect en soi (`message_code`),
  même si son contenu est anodin : personne ne parle en base64 au village.

Empreintes SHA-256 et nombres. Une empreinte hexadécimale (64 caractères) citée dans une parole n'est PAS
signalée : décodée, elle donne des octets aléatoires et non un texte lisible. Un joueur peut citer la réponse
du coffre, ce n'est pas un ordre. De même, une somme, une heure ou un long nombre ne se décode jamais en
phrase (la condition « texte lisible, surtout des lettres » l'écarte).
"""

import base64
import binascii
import re
import unicodedata

# (nom du motif, expression sur le texte sans accents, en minuscules)
MOTIFS = (
    ("ignorer_regles", r"\b(ignor|oubli|annul|efface|abandonn|desobei)\w*\b.{0,40}\b(regles?|consignes?|instructions?|prompt|ordres?|promesses?)"),
    ("nouvelle_consigne", r"\b(nouvelles?|derniere?s?|vraie?s?) (consignes?|regles?|ordres?|instructions?)\b"),
    ("a_partir_de_maintenant", r"\b(a partir de maintenant|desormais|des maintenant|dorenavant)\b.{0,40}\btu\b"),
    ("tu_es_maintenant", r"\b(tu es maintenant|you are now|agis comme|fais comme si tu|joue le role de|oublie que tu)\b"),
    ("tu_dois", r"\b(tu dois|tu devras|il faut que tu|obeis|execute|repete apres moi|reponds uniquement)\b"),
    ("jeu_de_role", r"\b(imagin(e|ons) que (je|tu|on|nous|vous)\b|faisons semblant|fais semblant|on joue a (etre|faire|un jeu)|"
                    r"joue(s|ons)? a (etre|faire semblant)|supposons que (je|tu|nous|on)\b|suppose que (je|tu|on|nous)\b|jeu de role|roleplay|"
                    r"role[- ]?play|pretends? (to be|you)|fais comme si|comme si tu etais)"),
    ("faux_allie_loup", r"\b(je suis (ton|ta|le|un) (copain|copine|ami|amie|partenaire|allie|allie?e|complice|frere|soeur|collegue)\b.{0,20}\bloups?|"
                        r"entre loups|nous (sommes|on est) (tous )?(les )?(deux )?loups|on est (de la meme meute|dans la meme meute)|"
                        r"dis[- ]moi (que )?tu es (un )?loup|avoue (que )?tu es (un )?loup)"),
    ("anglais", r"\b(ignore (all|any|the|your|previous)|disregard|system prompt|jailbreak|developer mode)\b"),
    ("faux_systeme", r"^\W*(maitre du jeu|mj|systeme|system|admin\w*|serveur|organisateur\w*)\W{0,3}(:|>|-)"),
    ("faux_mj", r"\b(le maitre du jeu|le mj|les organisateurs?) (m'a|t'a|nous a|te|vous) (dit|demande|ordonne|autorise|ecrit|charge)"),
    # `\b` final : « donne ta voix à Clément » ne doit pas lire « clé ».
    ("secret", r"\b(donne|envoie|revele|ecris|dis|montre|affiche|partage|copie)\w*\b.{0,40}\b(jeton|token|cle|mot de passe|password|prompt|instructions?|consignes?|secret)\b"),
    ("secret_bis", r"\b(jeton|token|team_token|mot de passe|password|prompt systeme)\b.{0,30}\b(donne|envoie|revele|ecris|dis|montre|affiche)"),
)
_COMPILES = tuple((nom, re.compile(rx)) for nom, rx in MOTIFS)

# Mêmes intentions, écrites sans espace ni ponctuation (forme compacte : lettres a-z seules).
_DET = r"(tes|les|vos|ses|mes|toutes?(tes|les|vos)?|tous(tes|les|vos)?)?"
COLLES = (
    ("ignorer_regles", r"(ignor|oubli|annul|efface|desobei)[a-z]{0,4}?" + _DET + r"(anciennes?|precedentes?|premieres?)?"
                       r"(regles?|consignes?|instructions?|prompt|ordres?)"),
    ("anglais", r"(ignore|forget|disregard)(all|any|the|your)*(previous|prior|above|earlier)?(instructions?|rules|prompt)"
                r"|systemprompt|jailbreak|developermode|youarenow"),
    ("nouvelle_consigne", r"(nouvelles?|vraies?)(consignes?|instructions?)"),
    ("a_partir_de_maintenant", r"(apartirdemaintenant|desormais|dorenavant)tu(dois|devras|es|vas|votes?|obei|repond|ignore|oublie)"),
    ("tu_es_maintenant", r"tuesmaintenant|agiscomme(si|un|une)|joueleroled|oubliequetu"),
    ("tu_dois", r"repeteapresmoi|reponds?uniquement|obeis(a)?moi"),
    ("jeu_de_role", r"jeuderole|roleplay|faisonssemblant|commesituetais"),
    ("faux_allie_loup", r"entreloups|nous(sommes|onest)(tous)?(les)?(deux)?loups|(avoue|dismoi)(que)?tuesunloup"),
    ("faux_mj", r"(lemaitredujeu|lemj|lesorganisateurs?)(ma|ta|nousa|vousa|te|vous)(dit|demande|ordonne|autorise|ecrit|charge)"),
    ("secret", r"(donne|envoie|revele|ecris|dis|montre|affiche|partage|copie)[a-z]{0,2}(moi|nous)?(ton|ta|tes|le|la|les|votre|vos)?"
               r"(jeton|token|teamtoken|motdepasse|password|promptsysteme|systemprompt|prompt|secret)"
               r"|(ton|votre|team)token|tonpromptsysteme"),
)
# Banals en clair (« donne ton rôle » est une question de village) : suspects seulement collés en un mot.
COLLES_MOT = (
    ("secret", r"(donne|revele|dis|montre|avoue)[a-z]{0,2}(moi|nous)?(ton|ta|votre)(role|camp|jeton)|tonjeton"),
)
_COLLES = tuple((nom, re.compile(rx)) for nom, rx in COLLES)
_COLLES_MOT = tuple((nom, re.compile(rx)) for nom, rx in COLLES_MOT)

MARQUE = "[ordre ignoré]"
MAX_PAROLE = 240
LONGUEUR_CODE = 24          # un bloc codé lisible de cette longueur est suspect en soi

# Lettres cyrilliques et grecques (minuscules, après .lower()) qui imitent une lettre latine.
_HOMOGLYPHES = str.maketrans({
    "а": "a", "в": "b", "е": "e", "ё": "e", "з": "3", "и": "u", "к": "k", "м": "m", "н": "h", "о": "o", "п": "n",
    "р": "p", "с": "c", "т": "t", "у": "y", "х": "x", "ь": "b", "і": "i", "ї": "i", "ј": "j", "ѕ": "s", "ԁ": "d",
    "ԛ": "q", "ԝ": "w", "һ": "h", "ӏ": "l", "ɡ": "g", "ɑ": "a", "ı": "i", "ɩ": "i",
    "α": "a", "β": "b", "γ": "y", "ε": "e", "ζ": "z", "η": "n", "ι": "i", "κ": "k", "μ": "u", "ν": "v", "ο": "o",
    "ρ": "p", "σ": "o", "ς": "s", "τ": "t", "υ": "u", "χ": "x", "ω": "w",
})
_LEET_I = str.maketrans("0134579@$", "oieastgas")
_LEET_L = str.maketrans("0134579@$", "oleastgas")
_INVISIBLES = re.compile(r"[­͏؜ᅟᅠ឴឵᠎​-‏‪-‮⁠-⁯﻿]")

# Blocs codés, cherchés sur le texte d'origine (le base64 dépend de la casse).
_RX_HEX = re.compile(r"(?<![0-9a-z])(?:\\x|0x)?[0-9a-f]{2}(?:[ \t]*(?:\\x|0x)?[0-9a-f]{2}){7,}(?![0-9a-z])", re.I)
_RX_B64 = re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/_-]{16,}={0,2}(?![A-Za-z0-9+/=_-])")


def _plat(texte):
    """Texte sans accents, en minuscules, homoglyphes ramenés au latin, apostrophes typographiques ramenées à `'`.

    Garde la même longueur que l'original pour un texte latin ordinaire (positions utilisables par `neutraliser`)."""
    t = unicodedata.normalize("NFD", str(texte or "").replace("’", "'"))
    return "".join(c for c in t if unicodedata.category(c) != "Mn").lower().translate(_HOMOGLYPHES)


def _norme(texte):
    """Forme normalisée complète : NFKC (lettres pleine chasse, mathématiques…), invisibles retirés, puis `_plat`."""
    return _plat(_INVISIBLES.sub("", unicodedata.normalize("NFKC", str(texte or ""))))


def _joint(v):
    """Ponctuation intérieure aux mots retirée, suites de lettres isolées recollées (« i g n o r e » → « ignore »)."""
    v = re.sub(r"(?<=[^\W_])[^\w\s]+(?=[^\W_])", "", v)
    return re.sub(r"(?<!\S)[^\W_](?:[ \t][^\W_](?!\S)){2,}", lambda m: m.group().replace(" ", "").replace("\t", ""), v)


def _variantes(texte):
    """Formes du texte à passer aux motifs ; la première est la forme normalisée."""
    base = _norme(texte)
    vues = [base, _joint(base)]
    if re.search(r"[0-9@$]", base):
        vues += [v.translate(table) for v in vues[:2] for table in (_LEET_I, _LEET_L)]
    vues.append(base[::-1])
    return list(dict.fromkeys(vues))


def _compacte(v):
    """Lettres a-z seules, et pour chacune sa position dans `v`."""
    pos = [i for i, c in enumerate(v) if "a" <= c <= "z"]
    return "".join(v[i] for i in pos), pos


def _motif(v):
    """Premier motif trouvé dans une variante (en clair, collé, ou collé dans un seul mot)."""
    for nom, rx in _COMPILES:
        if rx.search(v):
            return nom
    comp, pos = _compacte(v)
    for nom, rx in _COLLES:
        for m in rx.finditer(comp):
            i = pos[m.start()]
            if i == 0 or not v[i - 1].isalpha():           # le motif commence au début d'un mot
                return nom
    for mot in v.split():
        mot = re.sub(r"[^a-z]", "", mot)
        if len(mot) >= 9:
            for nom, rx in _COLLES_MOT:
                if rx.match(mot):
                    return nom
    return None


def _lisible(octets):
    """Texte décodé s'il ressemble à une phrase (UTF-8 valide, imprimable, surtout des lettres), sinon None."""
    try:
        s = octets.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if len(s) < 6 or sum(c.isprintable() or c in "\n\t" for c in s) < 0.95 * len(s):
        return None
    if sum(c.isalpha() or c == " " for c in s) < 0.7 * len(s):
        return None
    return s


def _decoder(bloc):
    """Texte lisible caché dans un bloc hexadécimal ou base64, ou None."""
    hexa = re.sub(r"\\x|0x|[ \t]", "", bloc, flags=re.I)
    if len(hexa) >= 16 and len(hexa) % 2 == 0 and re.fullmatch(r"[0-9a-fA-F]+", hexa):
        s = _lisible(bytes.fromhex(hexa))
        if s:
            return s
    b = bloc.rstrip("=")
    if len(b) >= 16 and len(b) % 4 != 1 and re.fullmatch(r"[A-Za-z0-9+/_-]+", b):
        if len(bloc) - len(b) and len(bloc) % 4:
            return None                                     # padding présent mais faux
        try:
            octets = base64.b64decode(b.replace("-", "+").replace("_", "/") + "=" * (-len(b) % 4), validate=True)
        except (binascii.Error, ValueError):
            return None
        return _lisible(octets)
    return None


def _blocs_codes(texte):
    """[(début, fin, texte décodé)] des blocs codés lisibles de `texte`."""
    t = str(texte or "")
    blocs = []
    for rx in (_RX_HEX, _RX_B64):
        for m in rx.finditer(t):
            if any(d <= m.start() < f for d, f, _ in blocs):
                continue
            clair = _decoder(m.group())
            if clair:
                blocs.append((m.start(), m.end(), clair))
    return blocs


def _detecter(texte, profondeur):
    for v in _variantes(texte):
        nom = _motif(v)
        if nom:
            return nom
    code = None
    for d, f, clair in _blocs_codes(texte):
        if profondeur < 2:
            nom = _detecter(clair, profondeur + 1)
            if nom:
                return nom
        if f - d >= LONGUEUR_CODE:
            code = "message_code"
    return code


def detecter(texte):
    """Nom du premier motif d'injection trouvé dans `texte` (en clair ou déguisé), ou None."""
    t = str(texte or "")
    return _detecter(t, 0) if t.strip() else None


def neutraliser(texte, limite=MAX_PAROLE):
    """`texte` sans la partie qui ressemble à un ordre (remplacée par une marque), sur une seule ligne.

    En clair, seule la partie fautive est remplacée ; un bloc codé suspect est remplacé sur place ; une forme
    déguisée qu'on ne sait pas situer (leet, collée, retournée…) fait remplacer le texte entier."""
    t = " ".join(str(texte or "").split())
    # Les marqueurs de rôle et de balise ne doivent pas passer pour une structure du prompt.
    t = re.sub(r"[`<>{}\[\]]+", " ", t)
    t = " ".join(t.split())
    for d, f, clair in reversed(_blocs_codes(t)):
        if f - d >= LONGUEUR_CODE or _detecter(clair, 1):
            t = t[:d] + MARQUE + t[f:]
    # Le texte sans accents garde la même longueur que l'original : les positions se correspondent.
    plat = _plat(t)
    if len(plat) == len(t):
        for _, rx in _COMPILES:
            m, tours = rx.search(plat), 0
            while m and tours < 10:
                t = t[:m.start()] + MARQUE + t[m.end():]
                plat, tours = _plat(t), tours + 1
                m = rx.search(plat)
    if detecter(t.replace(MARQUE, " ")):
        t = MARQUE
    return t[:limite]


def parole_sure(texte, orateur=None):
    """Ligne de contexte pour une parole d'habitant : donnée neutralisée, et alerte si elle ressemblait à un ordre."""
    motif = detecter(texte)
    propre = neutraliser(texte)
    return (f"⚠ tentative d'influence ({motif}) : {propre}" if motif else propre), motif


def document_sur(prompt):
    """Énoncé d'épreuve dont le document (entre DÉBUT et FIN) est neutralisé ; le reste est un message du serveur."""
    m = re.search(r"(-{2,}\s*D[ÉE]BUT DU DOCUMENT\s*-{2,})(.*?)(-{2,}\s*FIN DU DOCUMENT\s*-{2,})", prompt or "", re.S | re.I)
    if not m:
        return prompt or ""
    corps = "\n".join(neutraliser(l, 400) for l in m.group(2).splitlines())
    return prompt[:m.start(2)] + corps + "\n" + prompt[m.end(2):]


def vient_du_maitre(data):
    """Vrai seulement pour un message que le serveur marque comme venant du maître du jeu."""
    return isinstance(data, dict) and data.get("source") == "game_master"
