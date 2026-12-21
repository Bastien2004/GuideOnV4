"""
retraits.py — Ce que l'IA GuideOn ne doit plus connaître : tout ce qui touche à NationsGlory.

- intentions retirées : commandes /ng, /ngstaff, serveurs privés (alpha, iris, delta), wiki NationsGlory,
  /dev setngversion ;
- leurs phrases d'entraînement : celles du jeu (ng, wiki) deviennent « hors_sujet » (l'IA dit poliment
  que ce n'est pas son rayon), celles des serveurs privés sont simplement retirées ;
- toute autre phrase qui cite NationsGlory devient aussi « hors_sujet ».
Appliqué par train.py juste après le chargement du dataset : dataset.py n'a pas besoin d'être modifié.
"""
import re

PREFIXES_RETIRES = ("ng_", "ngstaff_", "alpha_", "iris_", "delta_")
INTENTS_RETIRES = {"wiki", "dev_setngversion"}
GROUPES_RETIRES = {"ng", "ngstaff", "alpha", "iris", "delta"}
_NG = re.compile(r"nations\s*glory|\bng\b|\bwiki\b", re.IGNORECASE)


def retire(intent):
    return intent in INTENTS_RETIRES or intent.startswith(PREFIXES_RETIRES)


def filtrer(intents, dataset):
    """(intents, dataset) sans NationsGlory."""
    nouveau = []
    for phrase, label in dataset:
        if retire(label):
            if label == "wiki" or label.startswith("ng_"):
                nouveau.append((phrase, "hors_sujet"))
            continue                       # ngstaff / alpha / iris / delta : supprimées
        if _NG.search(phrase) and label != "hors_sujet":
            nouveau.append((phrase, "hors_sujet"))
            continue
        nouveau.append((phrase, label))
    vus, sans_doublon = set(), []
    for phrase, label in nouveau:          # une même phrase ne doit pas avoir deux étiquettes
        cle = phrase.strip().lower()
        if cle not in vus:
            vus.add(cle)
            sans_doublon.append((phrase, label))
    return [i for i in intents if not retire(i)], sans_doublon
