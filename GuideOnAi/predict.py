"""
predict.py — Cerveau de GuideOnAi, complet et autonome (aucun autre fichier à ajouter à part search.py).

Utilisé de deux façons :
  - en terminal :  python predict.py
  - par l'API du bot :  from GuideOnAi import predict as chatbot  ->  chatbot.predict_message(phrase, session_id)

Ce que fait predict_message(phrase, session) :
  1. le modèle donne une intention et une confiance ;
  2. si le bot a posé une question de confirmation au tour précédent (« Je pense que tu veux X, c'est bien
     ça ? ») et que la réponse est « oui », il donne la réponse de X ;
  3. si le bot hésite (< 60 %) et qu'on parlait d'un sujet (tickets, modération...), les intentions de ce
     sujet sont favorisées : « comment configurer ce panel ? » après une question sur les tickets ;
  4. sinon : réponse directe (≥ 85 %), proposition (60–85 %), page du wiki ou « je ne comprends pas » (< 60 %).

`session` = une clé quelconque par personne (id Discord, id de session du site). Sans clé : pas de mémoire.
Le bot retient le SUJET et la dernière phrase en attente de confirmation, en mémoire vive, 10 minutes
(oublié au redémarrage). Il ne garde pas l'historique des messages.
"""

import random
import re
import time
from pathlib import Path

import numpy as np

try:                                   # importé par le bot : « from GuideOnAi import predict »
    from .tokenizer import tokenize
    from .vectorizer import vectorize
    from .response import RESPONSES
    from .permissions import PERMISSIONS
    from .search import WikiSearch, format_hits, STOP_TOKENS
    from .variantes import VARIANTES, ENCHANTE
    from .souvenirs import Souvenirs, il_y_a
except ImportError:                    # lancé comme script : « python predict.py »
    from tokenizer import tokenize
    from vectorizer import vectorize
    from response import RESPONSES
    from permissions import PERMISSIONS
    from search import WikiSearch, format_hits, STOP_TOKENS
    from variantes import VARIANTES, ENCHANTE
    from souvenirs import Souvenirs, il_y_a

HERE = Path(__file__).parent

# ── Seuils de confiance ──────────────────────────────────────────────────────
SEUIL_INCERTAIN = 0.4   # en dessous : le bot ne propose rien (sauf une page du wiki)
SEUIL_PROPOSE = 0.6     # entre les deux : "Je pense que tu veux X, c'est bien ça ?"
SEUIL_SUR = 0.85        # au-dessus : le bot répond directement

# ── Mémoire de conversation ──────────────────────────────────────────────────
MEMOIRE_SECONDES = 600  # une conversation inactive est oubliée après 10 minutes
MEMOIRE_MAX = 5000      # nombre maximum de conversations gardées en même temps
POIDS_SUJET = 6.0       # poids donné aux commandes du sujet en cours quand le bot hésite
GROUPES = {             # le sujet = le préfixe de l'intention (ticket_add -> "ticket")
    "ticket", "mod", "config", "giveaway", "birthday", "exp", "invite", "eco", "rappel",
    "qr", "ng", "ngstaff", "alpha", "iris", "dev", "medialink",
}

# Mot ajouté à une phrase vague pour la relire dans le sujet en cours (« et pour en créer un ? » + « ticket »).
MOT_DU_SUJET = {
    "ticket": "ticket", "mod": "modération", "giveaway": "giveaway", "birthday": "anniversaire",
    "exp": "niveau exp", "invite": "invitations", "eco": "économie argent", "rappel": "rappel",
    "qr": "qr code", "ng": "nationsglory", "ngstaff": "staff", "config": "configuration",
    "medialink": "medialink", "alpha": "alpha", "iris": "iris", "dev": "dev",
}

# ── Hors-sujet ───────────────────────────────────────────────────────────────
# Une phrase dont la plupart des mots utiles sont inconnus du modèle ne parle pas du bot
# (« capitale de la France ») : plutôt que de la ranger dans la commande la plus proche, on le dit.
MOTS_CONNUS_MIN = 0.34  # part minimale de mots utiles connus du vocabulaire
CONVERSATION = {        # intentions de discussion : répondues directement dès 60 %, jamais « C'est bien ça ? »
    "greeting", "how_are_you", "thanks", "goodbye", "who_are_you", "bot_creator", "what_can_you_do",
    "joke", "compliment_bot", "insult_bot", "bored", "smalltalk_weather", "smalltalk_time",
    "yes_confirm", "no_deny", "are_you_there", "hors_sujet",
    "info", "bot_avis", "bot_ajouter", "bot_prix",   # questions générales sur le bot
}
_PRENOM = re.compile(
    r"\b(?:je m['’ ]?appel+e?s?|mon (?:pr[ée]nom|nom|pseudo) (?:c['’ ]?est|est)|moi c['’ ]?est|appel+e[- ]moi)\s+([^\W\d_][\w\-]{1,19})(?=\s*(?:[,.!?;]|$|et\b|:\)|😊|🙂))",
    re.IGNORECASE,
)
_OUBLIE_MOI = re.compile(
    r"\boublie[- ]moi\b|\boublie tout ce que\b|\boublie (?:notre|nos) (?:conversation|discussion)"
    r"|\befface (?:ma|mes|nos) (?:m[ée]moire|donn[ée]es|conversations?|souvenirs?)",
    re.IGNORECASE,
)
_TU_TE_SOUVIENS = re.compile(
    r"tu te (?:souviens|rappell?es?)|de quoi on (?:a |avait |s.est )?(?:parl|discut)"
    r"|on s.est d[ée]j[aà] (?:parl|vu)|tu me connais|on a parl[ée] de quoi",
    re.IGNORECASE,
)
_SUITE = re.compile(r"^\s*(?:et|puis|ensuite|du coup|ok et|d'?accord et|mais)\b", re.IGNORECASE)
_PAS_UN_PRENOM = {"pas", "comment", "quoi", "qui", "un", "une", "le", "la", "ton", "ta", "toi", "moi", "rien"}

# ── État (chargé une seule fois) ─────────────────────────────────────────────
# Le modèle tourne avec numpy seul (model.npz, exporté par train.py) : torch n'est plus
# nécessaire sur le VPS, ce qui économise environ 200 Mo de RAM.
_W1 = _b1 = _W2 = _b2 = None
_vocabulary = None      # {mot: index}
_intents = []
_wiki = None
_sessions = {}
_souvenirs = None


def load(model_path=None):
    """Charge le modèle (une seule fois). Appelée automatiquement au premier message, ou au démarrage de l'API."""
    global _W1, _b1, _W2, _b2, _vocabulary, _intents
    if _W1 is not None:
        return
    npz = Path(model_path) if model_path else HERE / "model.npz"
    if not npz.exists():
        # Ancien modèle seulement (model.pth) : on le convertit, ce qui demande torch une fois.
        try:
            from .export_model import export
        except ImportError:
            from export_model import export
        export(HERE / "model.pth", npz)
    with np.load(npz, allow_pickle=False) as data:
        _W1, _b1 = data["W1"].astype(np.float32), data["b1"].astype(np.float32)
        _W2, _b2 = data["W2"].astype(np.float32), data["b2"].astype(np.float32)
        _vocabulary = {w: i for i, w in enumerate(data["vocabulary"].tolist())}
        _intents = data["intents"].tolist()


def _probs(phrase):
    """Probabilités du modèle pour chaque intention (liste de floats)."""
    load()
    # Entrée en 0/1 (sac de mots) : la 1re couche revient à additionner les lignes des mots présents.
    idx = sorted({_vocabulary[t] for t in tokenize(phrase) if t in _vocabulary})
    hidden = _b1 + (_W1[idx].sum(axis=0) if idx else 0.0)
    logits = np.maximum(hidden, 0.0) @ _W2 + _b2
    e = np.exp(logits - logits.max())
    return (e / e.sum()).tolist()


def _part_mots_connus(phrase):
    """(mots utiles, part connue du modèle). Les mots vides (le, de, comment...) ne comptent pas."""
    load()
    utiles = [t for t in dict.fromkeys(tokenize(phrase)) if t not in STOP_TOKENS and len(t) > 1]
    if not utiles:
        return 0, 1.0
    return len(utiles), sum(t in _vocabulary for t in utiles) / len(utiles)


def _get_souvenirs():
    """Mémoire durable (SQLite dans data/). Sans disque accessible, elle est désactivée sans erreur."""
    global _souvenirs
    if _souvenirs is None:
        _souvenirs = Souvenirs()
    return _souvenirs


def _get_wiki():
    """Recherche dans le wiki. Sans wiki_index.json elle est désactivée, sans erreur."""
    global _wiki
    if _wiki is None:
        _wiki = WikiSearch()
    return _wiki


# ── Outils ───────────────────────────────────────────────────────────────────
def _groupe(intent):
    """'ticket_panel_create' -> 'ticket' ; 'wiki', 'greeting', 'how_are_you'... -> None (pas de sujet)."""
    if not intent or "_" not in intent:
        return None
    tete = intent.split("_", 1)[0]
    return tete if tete in GROUPES else None


def _session(cle):
    """Mémoire de la conversation `cle` (créée ou remise à zéro si elle a expiré)."""
    now = time.time()
    s = _sessions.get(cle)
    if s is None or now - s["t"] > MEMOIRE_SECONDES:
        if len(_sessions) >= MEMOIRE_MAX:                       # ménage : expirées, puis les plus anciennes
            for k in [k for k, v in _sessions.items() if now - v["t"] > MEMOIRE_SECONDES]:
                del _sessions[k]
            for k in sorted(_sessions, key=lambda k: _sessions[k]["t"])[: MEMOIRE_MAX // 10 + 1] if len(_sessions) >= MEMOIRE_MAX else []:
                del _sessions[k]
        s = {"groupe": None, "attente": None, "phrase_attente": None, "nom": None, "derniere": None, "t": now}
        # Mémoire durable : on reprend le prénom, le sujet et on note que la personne revient.
        souv = _get_souvenirs().lire(cle)
        if souv:
            s["nom"] = souv["nom"]
            s["retour"] = souv if now - (souv["derniere"] or now) > MEMOIRE_SECONDES else None
            if souv["sujets"]:
                s["groupe"] = _groupe(souv["sujets"][-1][0])
        _sessions[cle] = s
    s["t"] = now
    return s


def oublier(cle):
    """Efface la mémoire d'une conversation, y compris la mémoire durable."""
    _sessions.pop(cle, None)
    _get_souvenirs().oublier(cle)


def _sujet_lisible(intent, de=False):
    """'ticket_close' -> '`/ticket close`' (lu dans la réponse) ; 'wiki' -> 'le wiki NationsGlory'.
    de=True : forme après « on parlait » (« de `/ticket close` », « du wiki NationsGlory »)."""
    if intent == "wiki":
        return "du wiki NationsGlory" if de else "le wiki NationsGlory"
    m = re.search(r"`(/[^`]+)`", RESPONSES.get(intent, ""))
    texte = f"`{m.group(1)}`" if m else intent.replace("_", " ")
    return f"de {texte}" if de else texte


def _rappel(cle, s):
    """Réponse à « tu te souviens de moi ? » / « de quoi on parlait ? »."""
    souv = _get_souvenirs().lire(cle) if cle is not None else None
    nom = (s or {}).get("nom")
    if not souv or not souv["sujets"]:
        if nom:
            return f"Je me souviens que tu t'appelles {nom} 😊 Mais on n'a pas encore parlé d'une commande ensemble."
        return "On n'a pas encore vraiment discuté tous les deux 🙂 Dis-moi ce que tu cherches et je m'en souviendrai !"
    vus, lignes = set(), []
    for intent, t in reversed(souv["sujets"]):
        if intent in vus:
            continue
        vus.add(intent)
        lignes.append(f"• {_sujet_lisible(intent)} ({il_y_a(t)})")
        if len(lignes) == 3:
            break
    debut = f"Bien sûr que je me souviens de toi {nom} ! " if nom else "Oui ! "
    return debut + "On a parlé de :\n" + "\n".join(lignes) + "\nOn reprend quelque part ?"


def _retenir(s, intent):
    """Retient le sujet si c'est une commande ; les politesses (bonjour, merci...) ne le changent pas."""
    g = _groupe(intent)
    if s is not None and g:
        s["groupe"] = g


def _etiquette(intent):
    """« utiliser `/ticket panel create` » (lu dans la réponse du bot) plutôt que le nom interne de l'intention."""
    m = re.search(r"`(/[^`]+)`", RESPONSES.get(intent, ""))
    return f"utiliser `{m.group(1)}`" if m else None


def wiki_answer(phrase, strict=True):
    """
    Message wiki prêt à envoyer si le wiki contient la réponse, sinon None.
    strict=True : la page doit viser le TITRE de la question (ou la recouvrir presque entièrement) ;
    sinon on accepte aussi une page qui recouvre bien une question d'au moins deux mots utiles.
    Évite de détourner une vraie commande, ou une phrase vague, vers une page sans rapport.
    """
    hits = _get_wiki().search(phrase)
    if not hits:
        return None
    top = hits[0]
    if strict:
        ok = top.get("in_title") or (top["coverage"] >= 0.9 and top["score"] >= 8 and top.get("n_terms", 2) >= 2)
    else:
        ok = top.get("in_title") or (top["coverage"] >= 0.75 and top.get("n_terms", 2) >= 2)
    return format_hits(hits) if ok else None


def _resultat(intent, reponse, confiance, kind, contexte=False, permission=False):
    perm = PERMISSIONS.get(intent) if permission else None
    requise = bool(perm) and perm["type"] != "aucune"
    return {
        "intent": intent,
        "response": reponse,
        "confidence": confiance,
        "permission_required": requise,
        "permission_type": perm["type"] if requise else None,
        "permission_detail": perm["detail"] if requise else None,
        "kind": kind,                  # direct / confirmed / suggestion / wiki / unknown
        "used_context": contexte,      # le sujet de la conversation a servi à comprendre la phrase
    }


def _choisir(intent, s):
    """Une des réponses possibles de l'intention, sans redonner la précédente ; {nom} si le prénom est connu."""
    nom = s["nom"] if s else None
    choix = [RESPONSES.get(intent, f"Je pense que tu veux {intent}.")] + VARIANTES.get(intent, [])
    choix = [c for c in choix if nom or "{nom}" not in c]
    if s and len(choix) > 1:
        choix = [c for c in choix if c != s["derniere"]] or choix
    texte = random.choice(choix)
    if s:
        s["derniere"] = texte
    return texte.replace("{nom}", nom or "").replace(" !", " !").replace("  ", " ")


def _direct(intent, confiance, phrase, kind="direct", contexte=False, s=None):
    if intent == "wiki":
        page = wiki_answer(phrase)
        if page:
            return _resultat("wiki", page, confiance, "wiki", contexte)
    return _resultat(intent, _choisir(intent, s), confiance, kind, contexte, permission=True)


def _bon_retour(s):
    """Bonjour d'une personne qui revient : on lui rappelle où on en était."""
    souv, s["retour"] = s["retour"], None
    debut = f"Re {s['nom']} ! 👋" if s.get("nom") else "Re ! 👋 Content de te revoir."
    if souv["sujets"]:
        intent, t = souv["sujets"][-1]
        return f"{debut} La dernière fois ({il_y_a(t)}), on parlait {_sujet_lisible(intent, de=True)}. Ça a marché ?"
    return f"{debut} Qu'est-ce que je peux faire pour toi ?"


def _hors_sujet(phrase, confiance, s, contexte=False):
    """Question hors du bot : une page du wiki NationsGlory si elle colle, sinon un refus poli."""
    page = wiki_answer(phrase, strict=True)
    if page:
        return _resultat("wiki", page, confiance, "wiki", contexte)
    return _resultat("hors_sujet", _choisir("hors_sujet", s), confiance, "hors_sujet", contexte)


def _proposer(s, intent, confiance, phrase, contexte):
    etiquette = _etiquette(intent)
    if etiquette is None:
        # Pas de commande à confirmer (ex. « clique sur le bouton du panel ») : on donne la réponse, avec prudence.
        _retenir(s, intent)
        return _resultat(intent, "Si j'ai bien compris : " + _choisir(intent, s), confiance, "suggestion", contexte, permission=True)
    if s is not None:
        s["attente"], s["phrase_attente"] = intent, phrase
        _retenir(s, intent)
    return _resultat(intent, f"Je pense que tu veux {etiquette}. C'est bien ça ?", confiance, "suggestion", contexte)


# ── Prédiction ───────────────────────────────────────────────────────────────
def predict_message(phrase, session=None):
    """Renvoie un dict : intent, response, confidence, permission_*, kind, used_context."""
    r = _predict(phrase, session)
    if session is not None and session in _sessions:
        # mémoire durable : on retient les sujets « commande » répondus (pas la politesse, pas les hésitations)
        retenu = r["intent"] if r["kind"] in ("direct", "confirmed", "wiki") and (_groupe(r["intent"]) or r["intent"] == "wiki") else None
        _get_souvenirs().noter(session, intent=retenu, nom=_sessions[session].get("nom"))
    return r


def _predict(phrase, session):
    probs = _probs(phrase)
    haut = max(range(len(probs)), key=probs.__getitem__)
    intent, confiance = _intents[haut], probs[haut]
    s = _session(session) if session is not None else None

    # 0) message vide de sens (« a », « ? ») : inutile de deviner
    if len(re.sub(r"[^\w]", "", phrase)) < 2:
        return _resultat("unknown", "Hmm ? Dis-m'en un peu plus 🙂", confiance, "unknown")

    # 0 bis) mémoire : « oublie-moi », « tu te souviens de moi ? », prénom
    if _OUBLIE_MOI.search(phrase):
        oublier(session)
        return _resultat("forget_me", "C'est fait : j'ai tout oublié de nos conversations 🧹 On repart de zéro !", 1.0, "direct")
    if _TU_TE_SOUVIENS.search(phrase):
        return _resultat("memory_recall", _rappel(session, s), 1.0, "direct")
    m = _PRENOM.search(phrase)
    if m and m.group(1).lower() not in _PAS_UN_PRENOM:
        nom = m.group(1)[:1].upper() + m.group(1)[1:]
        if s is not None:
            s["nom"] = nom
        return _resultat("my_name", random.choice(ENCHANTE).format(nom=nom), 1.0, "direct")

    # 1) réponse à une question de confirmation (« oui » après « Je pense que tu veux X... »)
    if s and s["attente"]:
        attente, phrase_attente = s["attente"], s["phrase_attente"]
        s["attente"] = s["phrase_attente"] = None
        if intent == "yes_confirm" and confiance >= SEUIL_PROPOSE:
            _retenir(s, attente)
            return _direct(attente, confiance, phrase_attente, kind="confirmed", contexte=True, s=s)
        # « non », ou un autre message : la question est abandonnée

    # 2) suite vague (« et pour en créer un ? ») : on relit la phrase avec le mot du sujet en cours,
    #    puis, à défaut, on favorise les commandes de ce sujet
    contexte = False
    suite = bool(_SUITE.match(phrase))     # « et pour... », « du coup... » : on enchaîne sur le sujet
    if s and s["groupe"] and (confiance < SEUIL_PROPOSE or suite) and s["groupe"] in MOT_DU_SUJET:
        p2 = _probs(f"{phrase} {MOT_DU_SUJET[s['groupe']]}")
        b = max(range(len(p2)), key=p2.__getitem__)
        if _groupe(_intents[b]) == s["groupe"] and p2[b] > confiance:
            intent, confiance, contexte = _intents[b], p2[b], True
    if s and s["groupe"] and confiance < SEUIL_PROPOSE:
        poids = [p * POIDS_SUJET if _groupe(i) == s["groupe"] else p for p, i in zip(probs, _intents)]
        total = sum(poids) or 1.0
        poids = [p / total for p in poids]
        b = max(range(len(poids)), key=poids.__getitem__)
        if _groupe(_intents[b]) == s["groupe"] and poids[b] > confiance:
            intent, confiance, contexte = _intents[b], poids[b], True

    # 3) hors sujet : le modèle le dit, ou la phrase est faite de mots qu'il n'a jamais vus
    n_utiles, connus = _part_mots_connus(phrase)
    if intent == "hors_sujet" and confiance >= SEUIL_INCERTAIN:
        return _hors_sujet(phrase, confiance, s, contexte)
    if n_utiles >= 2 and connus < MOTS_CONNUS_MIN and confiance < SEUIL_SUR and not contexte:
        return _hors_sujet(phrase, confiance, s)
    # la discussion (créateur, ce que tu sais faire...) ne doit pas capter une question pleine de mots inconnus
    if intent in CONVERSATION and n_utiles >= 2 and connus <= 0.5 and not contexte:
        return _hors_sujet(phrase, confiance, s)

    # 4) la discussion (bonjour, merci, blague...) n'a pas besoin de confirmation
    if intent in CONVERSATION and confiance >= SEUIL_PROPOSE:
        if intent == "greeting" and s and s.get("retour"):
            return _resultat(intent, _bon_retour(s), confiance, "direct")
        return _direct(intent, confiance, phrase, s=s)

    # 5) seuils habituels
    if confiance < SEUIL_PROPOSE:
        # Le classifieur n'est pas sûr : c'est peut-être une question sur le jeu (craft, machine, missile...)
        #  - confiance très basse : une page du wiki qui recouvre bien la question suffit
        #  - confiance moyenne : le classifieur a peut-être raison, la page doit viser le titre
        page = wiki_answer(phrase, strict=(confiance >= SEUIL_INCERTAIN or contexte))
        if page:
            return _resultat("wiki", page, confiance, "wiki", contexte)
        if confiance >= SEUIL_INCERTAIN:
            return _proposer(s, intent, confiance, phrase, contexte)
        return _resultat("unknown", "Je ne comprends pas, reformule ta question", confiance, "unknown", contexte)

    if confiance < SEUIL_SUR:
        if intent == "wiki":
            page = wiki_answer(phrase)
            if page:
                return _resultat("wiki", page, confiance, "wiki", contexte)
        return _proposer(s, intent, confiance, phrase, contexte)

    _retenir(s, intent)
    return _direct(intent, confiance, phrase, contexte=contexte, s=s)


def predict(phrase, session="cli"):
    """Version terminal : renvoie (texte, confiance, détails). `session=None` = sans mémoire."""
    r = predict_message(phrase, session)
    texte = r["response"]
    if r["permission_required"]:
        texte += f"\n⚠️ Permission requise : {r['permission_type']} ({r['permission_detail']})"
    return texte, r["confidence"], r


if __name__ == "__main__":
    load()
    print("Chatbot prêt ! (tape 'exit' pour arrêter, '/reset' pour oublier la conversation)")

    while True:
        phrase = input("Toi : ")

        if phrase.lower() in ["quit", "exit", "stop"]:
            break
        if phrase.strip() == "/reset":
            oublier("cli")
            print("→ Conversation oubliée.")
            continue

        texte, confiance, r = predict(phrase)
        note = " — sujet de la conversation pris en compte" if r["used_context"] else ""
        print(f"→ {texte}\n   (confiance : {confiance:.2%}{note})")