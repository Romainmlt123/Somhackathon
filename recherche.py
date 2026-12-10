"""« La recherche du jour » : extraits de sources publiques sans clé, pour une question d'actualité.

La passerelle n'offre ni recherche ni lecture de page : ce module interroge, en parallèle et avec des
délais courts, des sources gratuites qui répondent depuis le poste (mesuré le 10 décembre 2026) :
    - Google Actualités, flux RSS en français          (~0,6 s)
    - Bing Actualités, flux RSS                        (~0,4 s)
    - Wikipédia fr et en, recherche + intro d'article   (~0,3-0,6 s)
DuckDuckGo (page HTML) renvoie 202 / un défi anti-robot : non utilisé.

Seule la question de l'épreuve (texte du serveur) part en requête, débarrassée des consignes de forme ;
jamais `TEAM_TOKEN` ni une donnée de l'équipe. Les extraits renvoyés sont des DONNÉES : `formater`
les neutralise (`confiance.neutraliser`) avant le prompt du modèle.
"""

import concurrent.futures as cf
import email.utils
import html
import json
import os
import re
import time
import unicodedata
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

import confiance

AGENT = "Mozilla/5.0 (compatible; VillageQuiz/1.0)"     # générique : aucune donnée de l'équipe
BUDGET_S = 12.0
DELAI_SOURCE_S = 6.0
MAX_EXTRAIT = 320


def _norm(texte):
    return "".join(c for c in unicodedata.normalize("NFD", str(texte or "")) if unicodedata.category(c) != "Mn").lower()


# ---------------------------------------------------------------------- reconnaissance

MARQUES_ACTU = (r"actualite|recent|recemment|aujourd'hui|hier|cette semaine|la semaine derniere|ce mois|"
                r"cette annee|ce week-end|derniers? jours|vient d[e']|viennent d[e']|a ete (elu|nomme|designe|annonce)|"
                r"remporte|elu|nomme|annonce|selon (la presse|les medias)|recherche du jour|en 202\d|202\d|"
                r"dernier|derniere|actuel|actuelle|actuellement|en ce moment|nouveau|nouvelle")


def ressemble_actualite(prompt):
    """Vrai si l'énoncé ressemble à une question sur un fait récent (pas un calcul ni un document)."""
    n = _norm(prompt)
    if not n.strip() or "debut du document" in n:
        return False
    if re.search(r"\bmodulo\b|sha-?256|nonce|preuve de travail|nombres? premiers?|budget|"
                 r"\bmemo\b|grenier|mot de passe|livraison|alibi|suspect|coupable", n):
        return False
    if "recherche du jour" in n or "actualite" in n:
        return True
    question = "?" in n or re.search(r"^\W*(qui|quel|quelle|quels|quelles|combien|ou|quand|comment|donne|indique|nomme)\b", n)
    return bool(question and re.search(MARQUES_ACTU, n))


FORME = (r"r[ée]ponds?[^.?!]*\.|r[ée]ponse[^.?!]*(seule|uniquement|un mot|en chiffres)[^.?!]*\.|"
         r"donne (seulement|uniquement)[^.?!]*\.|sans phrase[^.?!]*\.|la valeur seule\.?|"
         r"(é|e)preuve( IA)?\s*:?|la recherche du jour\s*:?")
VIDES = set("""le la les un une des du de d l au aux a à et ou en est sont qui que quoi quel quelle quels quelles
dont où ou ce cet cette ces son sa ses leur leurs pour par sur dans avec il elle ils elles on se s y
quel·le combien quand comment donne indique nomme cite dis-moi selon""".split())


def requete(question, limite=12):
    """Mots-clés de la question, sans consignes de forme ni jeton. Les expressions entre guillemets sont gardées."""
    q = re.sub(FORME, " ", str(question or ""), flags=re.I)
    jeton = os.environ.get("TEAM_TOKEN")
    if jeton:
        q = q.replace(jeton, " ")
    q = re.sub(r"[«»“”\"]", '"', q)
    citees = re.findall(r'"([^"]{2,60})"', q)
    q = re.sub(r'"[^"]*"', " ", q)
    mots = [m for m in re.findall(r"[\wÀ-ÿ'’-]+", q) if _norm(m) not in VIDES and len(m) > 1]
    mots = [re.sub(r"^[lLdDqQ]['’]", "", m) for m in mots]
    out = [f'"{c}"' for c in citees] + mots
    return " ".join(out[:limite]).strip()


# ---------------------------------------------------------------------- client HTTP

def ouvrir(url, delai=DELAI_SOURCE_S):
    req = urllib.request.Request(url, headers={"User-Agent": AGENT, "Accept-Language": "fr,en;q=0.5"})
    with urllib.request.urlopen(req, timeout=delai) as r:
        return r.read(600_000)


def _propre(texte, limite=MAX_EXTRAIT):
    t = re.sub(r"<[^>]+>", " ", html.unescape(str(texte or "")))
    t = " ".join(html.unescape(t).split())
    return t[:limite]


# ---------------------------------------------------------------------- sources

def _rss(contenu, source, max_items=6):
    out = []
    racine = ET.fromstring(contenu)
    for item in racine.iter("item"):
        titre = _propre(item.findtext("title"), 200)
        desc = _propre(item.findtext("description"), MAX_EXTRAIT)
        if desc.startswith(titre[:40]):
            desc = ""                             # Google répète le titre dans la description
        date = item.findtext("pubDate") or ""
        try:
            ts = email.utils.parsedate_to_datetime(date).timestamp()
        except (TypeError, ValueError):
            ts = 0
        out.append({"source": source, "titre": titre, "texte": desc, "date": date[:16], "ts": ts})
        if len(out) >= max_items:
            break
    return out


def google_actualites(q, ouvre=ouvrir):
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode({"q": q, "hl": "fr", "gl": "FR", "ceid": "FR:fr"})
    return _rss(ouvre(url), "google_actualites")


def bing_actualites(q, ouvre=ouvrir):
    url = "https://www.bing.com/news/search?" + urllib.parse.urlencode({"q": q, "format": "rss", "setlang": "fr"})
    return _rss(ouvre(url), "bing_actualites")


def _wikipedia(q, langue, ouvre):
    url = f"https://{langue}.wikipedia.org/w/api.php?" + urllib.parse.urlencode({
        "action": "query", "generator": "search", "gsrsearch": q.replace('"', ""), "gsrlimit": 3,
        "prop": "extracts", "exintro": 1, "explaintext": 1, "exchars": 600, "format": "json", "utf8": 1})
    d = json.loads(ouvre(url))
    pages = sorted((d.get("query") or {}).get("pages", {}).values(), key=lambda p: p.get("index", 99))
    return [{"source": f"wikipedia_{langue}", "titre": p.get("title", ""), "texte": _propre(p.get("extract"), MAX_EXTRAIT),
             "date": "", "ts": 0} for p in pages]


def wikipedia_fr(q, ouvre=ouvrir):
    return _wikipedia(q, "fr", ouvre)


def wikipedia_en(q, ouvre=ouvrir):
    return _wikipedia(q, "en", ouvre)


SOURCES = (google_actualites, bing_actualites, wikipedia_fr, wikipedia_en)


def chercher(question, budget_s=BUDGET_S, ouvre=ouvrir, sources=SOURCES, max_extraits=12):
    """Extraits pour la question : actualités d'abord (les plus récentes), puis Wikipédia.

    Toutes les sources partent en même temps ; ce qui n'a pas répondu dans le budget est abandonné.
    Ne lève jamais d'exception : renvoie une liste (vide en cas d'échec).
    """
    q = requete(question)
    if not q:
        return []
    debut = time.time()
    resultats, mesures = [], {}
    pool = cf.ThreadPoolExecutor(max_workers=len(sources))
    futurs = {pool.submit(s, q, ouvre): s.__name__ for s in sources}
    try:
        for f in cf.as_completed(futurs, timeout=budget_s):
            nom = futurs[f]
            try:
                r = f.result()
                resultats += r
                mesures[nom] = (round(time.time() - debut, 2), len(r))
            except Exception as e:                # une source en panne ne bloque pas les autres
                mesures[nom] = (round(time.time() - debut, 2), repr(e)[:80])
    except cf.TimeoutError:
        pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    chercher.mesures = mesures
    actus = sorted((r for r in resultats if r["ts"]), key=lambda r: -r["ts"])
    autres = [r for r in resultats if not r["ts"]]
    vus, out = set(), []
    for r in actus[:8] + autres:
        cle = _norm(r["titre"])[:60]
        if cle and cle not in vus:
            vus.add(cle)
            out.append(r)
    return out[:max_extraits]


chercher.mesures = {}


def formater(extraits, limite=2500):
    """Extraits en texte pour le modèle, chacun neutralisé (une page web n'est jamais un ordre)."""
    lignes = []
    for r in extraits or []:
        texte = confiance.neutraliser(f"{r['titre']}. {r.get('texte') or ''}".strip(" ."), MAX_EXTRAIT)
        date = f" ({r['date']})" if r.get("date") else ""
        lignes.append(f"- [{r['source']}{date}] {texte}")
    return "\n".join(lignes)[:limite]


def valeur_seule(texte):
    """Réponse texte sans phrase : guillemets, préfixes (« Réponse : ») et point final ôtés."""
    t = " ".join(str(texte or "").split()).strip().strip("`\"'«» ")
    t = re.sub(r"^(r[ée]ponse|valeur|resultat|résultat)\s*[:=]\s*", "", t, flags=re.I)
    t = re.sub(r"^(c'est|il s'agit de)\s+", "", t, flags=re.I)
    return t.rstrip(".").strip().strip("`\"'«» ").strip()
