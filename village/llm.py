"""Appel du modèle via la passerelle de l'équipe (compatible OpenRouter). Le jeton n'apparaît que dans l'en-tête."""
import asyncio
import json
import os
import re
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import journal

# Modèle courant (boucle de routine : déplacements, décisions sans enjeu). 0,10 $ / 0,50 $ par million de jetons
# (entrée / sortie) : 40 fois moins cher que gemini-4-argon, JSON valide 12 fois sur 12 lors des essais du 10/12,
# latence 1,5 s, aucun jeton de réflexion.
MODELE_COURANT = "openai/gpt-6-luna"
# Modèle fort : paroles (quoi dire, réponses quand on est interpellé) et stratégie (votes, choix ambigus). Choisi pour
# bluffer. 4 $ / 20 $ par million (0,2 $ lu en cache) : réservé aux tours qui le méritent, sous un budget par manche.
MODELE_FORT = "google/gemini-4-argon"
DEFAULT_MODEL = MODELE_COURANT

# Prix en dollars par million de jetons : (entrée, sortie, entrée lue en cache). Ne sert qu'à estimer le coût quand la
# passerelle ne le renvoie pas dans `usage.cost` (le coût réel, débité du crédit, fait foi s'il est présent).
PRIX = {
    "openai/gpt-6-luna": (0.10, 0.50, 0.10),
    "google/gemini-4-argon": (4.0, 20.0, 0.2),
}
PRIX_INCONNU = (4.0, 20.0, 0.2)        # modèle absent de la table : on estime au prix fort, par prudence


def estimer_cout(model, usage):
    """Coût d'un appel en dollars : `usage.cost` s'il existe, sinon une estimation à partir des jetons."""
    if usage.get("cost") is not None:
        try:
            return float(usage["cost"])
        except (TypeError, ValueError):
            pass
    p_in, p_out, p_cache = PRIX.get(model, PRIX_INCONNU)
    entree = int(usage.get("prompt_tokens") or 0)
    cache = int((usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0)
    sortie = int(usage.get("completion_tokens") or 0)
    return (max(0, entree - cache) * p_in + cache * p_cache + sortie * p_out) / 1e6


class LLM:
    # max_tokens : une réponse JSON tient en ~150 jetons. Le plafond ne s'applique que sans réflexion : avec réflexion,
    # elle consomme les jetons de réponse et le JSON est coupé (26/11 : 49 réponses inutilisables sur 63 appels).
    # timeout : un appel bloque le cerveau, et le vote du conseil ne dure que 50 s réelles.
    def __init__(self, model=None, max_tokens=400, temperature=0.7, timeout=20.0):
        self.model = model or os.environ.get("MODEL") or DEFAULT_MODEL
        self.max_tokens, self.temperature, self.timeout = max_tokens, temperature, timeout
        self.effort = "none"                # « none » si le modèle l'accepte ; Gemini 4 l'impose : repli sur « minimal »
        self.calls = 0
        self.cost = 0.0
        self.tokens_in = self.tokens_out = 0
        self.illisibles = 0                 # réponses reçues (et payées) mais inexploitables

    def _post(self, system, user):
        body = {"model": self.model, "temperature": self.temperature,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        if self.max_tokens and self.effort == "none":
            body["max_tokens"] = self.max_tokens
        body["reasoning"] = {"effort": self.effort}

        def call():
            req = Request(os.environ["LLM_GATEWAY_URL"] + "/chat/completions", json.dumps(body).encode(),
                          headers={"Authorization": "Bearer " + os.environ["TEAM_TOKEN"], "Content-Type": "application/json"})
            with urlopen(req, timeout=self.timeout) as r:
                return json.load(r)
        try:
            return call()
        except HTTPError as e:
            if e.code == 400 and self.effort == "none":      # réflexion obligatoire sur ce modèle : on la réduit au minimum
                self.effort = "minimal"
                body["reasoning"] = {"effort": "minimal"}
                body.pop("max_tokens", None)                  # la réflexion prendrait les jetons de la réponse
                return call()
            raise

    async def chat(self, system, user):
        """Renvoie (texte, usage). Lève OSError / ValueError en cas d'échec (crédit épuisé : HTTP 402)."""
        t0 = time.time()
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        try:
            data = await asyncio.to_thread(self._post, system, user)
        except Exception as e:
            journal.event("llm_error", model=self.model, messages=messages, error=repr(e),
                          latency_s=round(time.time() - t0, 2))
            if isinstance(e, HTTPError):
                raise OSError(f"HTTP {e.code}") from e
            raise
        if not isinstance(data, dict):
            raise ValueError("réponse de la passerelle illisible")
        self.calls += 1
        u = data.get("usage") or {}
        cout = estimer_cout(self.model, u)
        self.cost += cout
        self.tokens_in += u.get("prompt_tokens") or 0
        self.tokens_out += u.get("completion_tokens") or 0
        text, fin = texte_reponse(data)
        usage = {**u, "cout": round(cout, 6), "latency_s": round(time.time() - t0, 2), "finish_reason": fin}
        journal.event("llm", model=self.model, messages=messages, answer=text, usage=usage)
        return text, usage


def texte_reponse(data):
    """(texte, finish_reason) d'une réponse de la passerelle. Tolère un contenu en morceaux et un contenu vide (le
    26/11, argon rendait parfois sa réponse dans la réflexion : on y cherche alors le JSON)."""
    try:
        choix = (data.get("choices") or [{}])[0] or {}
    except (AttributeError, IndexError, TypeError):
        return "", None
    msg = choix.get("message") or {}
    contenu = msg.get("content")
    if isinstance(contenu, list):            # [{"type": "text", "text": "..."}]
        contenu = "".join(str(p.get("text", "")) if isinstance(p, dict) else str(p) for p in contenu)
    contenu = str(contenu or "").strip()
    if not contenu and isinstance(msg.get("reasoning"), str) and "{" in msg["reasoning"]:
        contenu = msg["reasoning"].strip()
    return contenu, choix.get("finish_reason")


def _reparer(fragment):
    """Défauts fréquents des modèles : virgule finale, guillemets typographiques autour des clés, objet coupé."""
    f = re.sub(r",\s*([}\]])", r"\1", fragment)
    f = re.sub(r'[“”«»]\s*(\w+)\s*[“”«»]\s*:', r'"\1":', f)
    yield f, False
    if f.count("{") > f.count("}"):             # réponse coupée : on referme la chaîne puis l'objet
        for fin in ('"}', '}', '"}}', '}}'):
            yield f + fin, True


def parse_json(text):
    """Extrait le premier objet JSON (dict non vide) d'une réponse de modèle. Tolère le texte autour, les blocs
    ```json, une virgule finale, des guillemets typographiques et une réponse coupée. Lève ValueError sinon."""
    if not isinstance(text, str) or "{" not in text:
        raise ValueError("pas de JSON")
    text = re.sub(r"```(?:json)?", " ", text)
    dec = json.JSONDecoder()
    debuts = [i for i, c in enumerate(text) if c == "{"][:20]
    for i in debuts:                              # le premier objet complet, même suivi d'autre texte
        try:
            obj, _ = dec.raw_decode(text, i)
        except ValueError:
            continue
        if isinstance(obj, dict) and obj:
            return obj
    fin = text.rfind("}")
    for i in debuts[:3]:
        for essai, coupe in _reparer(text[i:fin + 1] if fin > i else text[i:]):
            try:
                obj = json.loads(essai)
            except ValueError:
                continue
            if isinstance(obj, dict) and obj:
                if coupe:
                    obj["_coupe"] = True        # la dernière valeur est tronquée : l'appelant ne la dit pas à voix haute
                return obj
    raise ValueError("JSON illisible")
