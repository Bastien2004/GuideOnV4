"""
savoir.py — Ce que l'IA SAIT du bot et du site (base de connaissances, sans torch).

Données (construites par build_connaissances.py à partir du vrai code) :
  - commandes.json  : les 127 commandes slash, leur description, leurs options, leur niveau ;
  - aide_index.json : les pages d'aide du site découpées en fiches.

Sert à :
  - retrouver la commande d'une intention (mod_ban -> /mod ban) et ses détails ;
  - reconnaître une commande citée telle quelle (« c'est quoi /eco shop ? », « eco drop argent ») ;
  - chercher une commande par sa description quand le classifieur hésite (BM25) ;
  - trouver le passage de l'aide du site qui répond à la question (BM25).
"""

import json
import re
from pathlib import Path

try:
    from .search import WikiSearch
    from .tokenizer import tokenize
except ImportError:
    from search import WikiSearch
    from tokenizer import tokenize

HERE = Path(__file__).parent


def _norm(texte):
    return re.sub(r"\s+", " ", re.sub(r"[_/]", " ", texte.lower())).strip()


class Savoir:
    def __init__(self):
        p = HERE / "commandes.json"
        self.commandes = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        # « mod ban » -> mod_ban ; les plus longues d'abord pour que « eco drop argent » passe avant « eco drop »
        self._par_texte = sorted(((_norm(c["commande"]), k) for k, c in self.commandes.items()),
                                 key=lambda x: -len(x[0]))
        docs = [{
            "title": c["commande"],
            "url": k,                                      # la clé sert d'identifiant
            "text": c["description"] + ". " + ". ".join(f"{o} : {d}" for o, d in c["options"].items() if d),
            "tokens": " ".join(tokenize(f"{c['commande'].replace('_', ' ')} {c['description']} "
                                        + " ".join(c['options'].values()))),
        } for k, c in self.commandes.items() if c["niveau"] not in ("DEV",)]
        self.recherche_commandes = WikiSearch(docs=docs)
        self.recherche_aide = WikiSearch(HERE / "aide_index.json")

    # ── commandes ────────────────────────────────────────────────────────────
    def commande(self, intent):
        """Fiche de la commande d'une intention (ou None) : mod_ban, ping_command -> ping..."""
        if not intent:
            return None
        c = self.commandes.get(intent) or self.commandes.get(intent.removesuffix("_command"))
        if c is None:                      # eco_drop -> sa 1re sous-commande (eco_drop_argent) pour le lien et le groupe
            c = next((v for k, v in self.commandes.items() if k.startswith(intent + "_")), None)
        return c

    def cle(self, intent):
        if intent in self.commandes:
            return intent
        k = intent.removesuffix("_command") if intent else None
        return k if k in self.commandes else None

    def citee(self, phrase):
        """Clé de la commande citée dans la phrase (« /eco shop », « ticket panel_create ») ou None."""
        p = " " + _norm(phrase) + " "
        a_un_slash = "/" in phrase
        for texte, k in self._par_texte:
            if f" {texte} " in p:
                # une commande d'un seul mot (« info », « user », « ping ») n'est reconnue qu'avec le « / »
                if " " not in texte and not a_un_slash:
                    continue
                return k
        return None

    def voisines(self, cle, n=2):
        """Commandes du même groupe, la « contraire » d'abord (ban <-> unban, lock <-> unlock)."""
        c = self.commandes.get(cle)
        if not c or c["groupe"] == "commande":
            return []
        nom = cle.split("_", 1)[1] if "_" in cle else cle
        contraire = nom[2:] if nom.startswith("un") else "un" + nom
        meme = [k for k, v in self.commandes.items()
                if v["groupe"] == c["groupe"] and k != cle and v["niveau"] not in ("DEV",)]
        meme.sort(key=lambda k: (not k.endswith("_" + contraire), k))
        return meme[:n]

    def chercher_commande(self, phrase):
        hits = self.recherche_commandes.search(phrase, k=2)
        return [(h["url"], h) for h in hits]

    # ── aide du site ─────────────────────────────────────────────────────────
    def passage_aide(self, phrase, url=None):
        """Meilleur passage de l'aide du site pour la question (limité à une page si `url`)."""
        hits = self.recherche_aide.search(phrase, k=5, min_coverage=0.5)
        for h in hits:
            if url is None or h["url"] == url:
                return h
        return None
