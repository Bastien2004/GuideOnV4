"""
redaction.py — Rédige des réponses qui ont l'air écrites sur le moment, sans modèle génératif.

Méthode (celle de chatbots de recherche sans LLM, comme TacoBot ou Gunrock) : une réponse est un
ASSEMBLAGE de morceaux, chacun disponible en plusieurs formulations tirées au hasard, dont les trous
sont remplis avec des faits sûrs (nom de la commande, description, options, niveau, lien d'aide),
tous lus dans le vrai code du bot et sur le site (voir savoir.py). Résultat : des milliers de
combinaisons possibles, mais aucune information inventée.

  [ouverture] + [cœur] + 0 à 3 ajouts parmi [niveau / permission] [options] [bon à savoir] [lien]
  + parfois une question de relance (« Tu veux aussi voir /mod unban ? ») à laquelle « oui » répond.
"""

import random
import re

_r = random.Random()

OUVERTURES = ["", "", "", "", "Bien sûr ! ", "Ok, je t'explique 👇\n", "Facile 😉 ", "Bonne question ! ",
              "Avec plaisir{nom} ! ", "Yes{nom} ! ", "Alors, "]

COEUR_SANS_TEXTE = [
    "Utilise `{cmd}` : {desc}.",
    "C'est `{cmd}` qu'il te faut : {desc}.",
    "La commande à connaître, c'est `{cmd}` → {desc}.",
    "Tape `{cmd}` : {desc}.",
]
OPTIONS = ["Tu pourras préciser : {liste}.", "Options utiles : {liste}.", "Elle prend : {liste}.",
           "Côté options : {liste}."]
NIVEAU = {
    "VIP": ["💎 Elle est réservée aux membres VIP.", "💎 Petite précision : c'est une commande VIP."],
    "OP": ["🔒 Réservée aux OP du staff.", "🔒 Seuls les OP du staff peuvent l'utiliser."],
    "M+": ["🔒 Réservée aux modérateurs+ du staff."],
    "DEV": ["🛠️ Réservée à l'équipe de GuideOn.", "🛠️ Commande interne de l'équipe GuideOn."],
}
ASTUCE = ["💡 Bon à savoir : {texte}", "💡 D'après le guide : {texte}", "💡 À noter : {texte}"]
LIEN = ["📖 Guide complet : {url}", "📖 Tout est détaillé ici : {url}", "👉 Plus de détails sur {url}",
        "📖 Le pas-à-pas est sur {url}"]
RELANCE = ["Tu veux que je t'explique aussi `{cmd}` ?", "Besoin de `{cmd}` aussi ?",
           "Et si tu veux, je te parle de `{cmd}` ensuite.", "Je peux aussi t'expliquer `{cmd}`, si tu veux."]


def _premiere_minuscule(t):
    return t[:1].lower() + t[1:] if t and not t[:2].isupper() else t


def permission_lisible(perm):
    """Traduit le détail technique de permissions.py en phrase pour l'utilisateur (ou None)."""
    if not perm or perm.get("type") == "aucune":
        return None
    d, t = perm.get("detail", ""), perm.get("type")
    if t == "discord_admin" or "check_admin" in d:
        return _r.choice(["🔒 Réservée aux administrateurs du serveur.", "🔒 Il faut être administrateur du serveur."])
    if "check_mod_permission" in d:
        return _r.choice(["🔒 Il faut une permission de modération (réglable avec `/mod permissions`).",
                          "🔒 Accessible aux rôles autorisés dans `/mod permissions`."])
    if "is_staff" in d:
        return "🔒 Réservée au staff des tickets."
    if "is_vip" in d:
        return "💎 Réservée aux membres VIP."
    if "is_gold" in d:
        return "✨ Réservée aux serveurs Gold+."
    if "equipe_guideon" in d or "DEV" in d or "commande dev" in d or "is_creator" in d:
        return "🛠️ Réservée à l'équipe de GuideOn."
    if "[OP]" in d:
        return "🔒 Réservée aux OP du staff."
    if "[M+]" in d:
        return "🔒 Réservée aux modérateurs+ du staff."
    return None


_PAS_UNE_ASTUCE = re.compile(r"maquette|réinitialiser|démonstration|cliquez sur un onglet|aperçu", re.I)


def _astuce_lisible(snippet, coeur):
    """Un vrai conseil : une phrase complète, pas du texte d'interface (maquettes, boutons) ni une redite."""
    return (len(snippet) >= 60 and not _PAS_UNE_ASTUCE.search(snippet) and snippet not in coeur
            and snippet.count(":") <= 2 and not snippet.startswith("Commande"))


def _deja_dit(texte, *mots):
    t = texte.lower()
    return any(m in t for m in mots)


def rediger_commande(intent, phrase, savoir, base=None, perm=None, nom=None, voisine_ok=None):
    """
    Réponse rédigée pour une commande. `base` = réponse écrite à la main (response.py), prioritaire
    car vérifiée ; sans elle, le cœur est construit à partir de commandes.json.
    Renvoie (texte, suggestions, relance) : relance = clé de la commande proposée en relance (ou None).
    """
    fiche = savoir.commande(intent)
    cle = savoir.cle(intent)
    ouverture = _r.choice(OUVERTURES).replace("{nom}", f" {nom}" if nom else "")

    if base:
        coeur = base
    elif fiche:
        coeur = _r.choice(COEUR_SANS_TEXTE).format(cmd=fiche["commande"],
                                                    desc=_premiere_minuscule(fiche["description"].rstrip(".")))
    else:
        return None, [], None

    ajouts = []
    if fiche and fiche.get("niveau") in NIVEAU and not _deja_dit(coeur, "vip", "réservé", "staff", "dev"):
        ajouts.append(_r.choice(NIVEAU[fiche["niveau"]]))
    else:
        p = permission_lisible(perm)
        if p and not _deja_dit(coeur, "réservé", "permission", "administrateur", "staff", "vip", "gold"):
            ajouts.append(p)

    if fiche:
        opts = [(o, d) for o, d in fiche["options"].items() if d][:3]
        if opts and _r.random() < 0.6:
            liste = ", ".join(f"`{o}` ({_premiere_minuscule(d.rstrip('.'))})" for o, d in opts)
            ajouts.append(_r.choice(OPTIONS).format(liste=liste))

    astuce_donnee = False
    if fiche and fiche.get("aide"):
        h = savoir.passage_aide(phrase, url=fiche["aide"])       # le conseil doit coller à LA question
        if h and h["coverage"] >= 0.6 and _r.random() < 0.7 and _astuce_lisible(h["snippet"], coeur):
            ajouts.append(_r.choice(ASTUCE).format(texte=h["snippet"]))
            astuce_donnee = True
        if not astuce_donnee or _r.random() < 0.5:
            ajouts.append(_r.choice(LIEN).format(url=fiche["aide"]))

    suggestions, relance = [], None
    if cle:
        voisines = savoir.voisines(cle)
        if voisine_ok:
            voisines = [v for v in voisines if voisine_ok(v)] or voisines
        for v in voisines:
            suggestions.append(f"À quoi sert {savoir.commandes[v]['commande']} ?")
        if voisines and _r.random() < 0.35:
            relance = voisines[0]
            ajouts.append(_r.choice(RELANCE).format(cmd=savoir.commandes[relance]["commande"]))

    if ouverture.endswith(", "):              # « Alors, utilise... » et pas « Alors, Utilise... »
        coeur = _premiere_minuscule(coeur)
    texte = ouverture + coeur
    if ajouts:
        texte += "\n" + "\n".join(ajouts)
    return texte, suggestions, relance


def rediger_doute(options, savoir, libelle):
    """Le modèle hésite entre plusieurs commandes : on les propose comme un humain le ferait."""
    noms = [libelle(i) for i in options]
    if len(noms) == 1:
        modele = _r.choice(["Tu parles de {a} ?", "Tu cherches {a}, c'est bien ça ?",
                            "Je crois que tu veux {a}. C'est ça ?"])
        return modele.format(a=noms[0])
    modele = _r.choice(["Hmm, tu parles de {a} ou de {b} ?", "J'hésite entre {a} et {b}. Lequel t'intéresse ?",
                        "Tu veux plutôt {a}, ou {b} ?"])
    return modele.format(a=noms[0], b=noms[1])


def nettoyer(texte):
    return re.sub(r"[ \t]+\n", "\n", re.sub(r"  +", " ", texte)).strip()
