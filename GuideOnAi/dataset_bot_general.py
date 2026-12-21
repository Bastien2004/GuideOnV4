"""
dataset_bot_general.py — Questions générales sur le bot GuideOn (pas une commande précise).

Avant, « comment marche le bot ? » partait sur `/report` et « que vaut le bot ? » sur `/dev health` :
le modèle n'avait aucune intention pour ces questions et choisissait la commande la plus proche.

  - info        : présentation (c'est quoi, à quoi il sert, comment il marche)   -> déjà existante, enrichie
  - bot_avis    : est-il bien, que vaut-il, pourquoi le choisir
  - bot_ajouter : comment l'ajouter / l'inviter sur SON serveur Discord
  - bot_prix    : gratuit ou payant, VIP, Gold+

Après modification : python train.py
"""

NEW_INTENTS_BOT = ["bot_avis", "bot_ajouter", "bot_prix", "site_web"]

BOT_GENERAL = [
    # ---- site_web : le site internet de GuideOn ----
    ("comment marche le site internet", "site_web"),
    ("comment marche le site", "site_web"),
    ("comment fonctionne le site", "site_web"),
    ("à quoi sert le site", "site_web"),
    ("c'est quoi le site de guideon", "site_web"),
    ("il y a un site internet", "site_web"),
    ("c'est quoi l'adresse du site", "site_web"),
    ("le lien du site", "site_web"),
    ("on peut faire quoi sur le site", "site_web"),
    ("explique moi le site web", "site_web"),
    ("comment utiliser le site", "site_web"),
    ("le panel web c'est quoi", "site_web"),
    ("comment configurer le bot depuis le site", "site_web"),
    ("comment je me connecte au site", "site_web"),
    ("le dashboard du site", "site_web"),
    ("où est le panel de configuration en ligne", "site_web"),
    ("le site sert à quoi exactement", "site_web"),
    ("présente moi le site", "site_web"),

    # ---- info : présentation ----
    ("comment marche le bot", "info"),
    ("comment fonctionne guideon", "info"),
    ("à quoi sert le bot", "info"),
    ("à quoi sert guideon", "info"),
    ("il fait quoi ce bot", "info"),
    ("explique moi le bot guideon", "info"),
    ("c'est quoi ce bot", "info"),
    ("qu'est-ce que guideon", "info"),
    ("le bot sert à quoi exactement", "info"),
    ("dis m'en plus sur guideon", "info"),
    ("quelles sont les fonctionnalités du bot", "info"),
    ("guideon c'est pour quoi", "info"),

    # ---- bot_avis : est-ce qu'il est bien ----
    ("que vaut le bot", "bot_avis"),
    ("le bot est bien", "bot_avis"),
    ("il est bien ce bot", "bot_avis"),
    ("guideon est bon", "bot_avis"),
    ("pourquoi choisir guideon", "bot_avis"),
    ("pourquoi utiliser guideon plutôt qu'un autre", "bot_avis"),
    ("guideon est mieux que mee6", "bot_avis"),
    ("c'est quoi les points forts du bot", "bot_avis"),
    ("ça vaut le coup d'installer guideon", "bot_avis"),
    ("tu recommandes ce bot", "bot_avis"),
    ("le bot est fiable", "bot_avis"),
    ("avis sur guideon", "bot_avis"),
    ("il vaut quoi ce bot", "bot_avis"),
    ("ça vaut quoi guideon", "bot_avis"),
    ("le bot vaut le coup", "bot_avis"),

    # ---- bot_ajouter : l'inviter sur son serveur ----
    ("comment ajouter le bot sur mon serveur", "bot_ajouter"),
    ("comment inviter guideon", "bot_ajouter"),
    ("je veux guideon sur mon discord", "bot_ajouter"),
    ("installer le bot sur mon serveur discord", "bot_ajouter"),
    ("lien pour ajouter le bot", "bot_ajouter"),
    ("comment avoir guideon", "bot_ajouter"),
    ("mettre le bot sur mon serveur", "bot_ajouter"),
    ("ajoute guideon à mon serveur", "bot_ajouter"),
    ("où trouver le lien d'invitation du bot", "bot_ajouter"),
    ("comment je récupère le bot pour ma commu", "bot_ajouter"),
    ("installation de guideon", "bot_ajouter"),

    # ---- bot_prix : gratuit / payant ----
    ("le bot est gratuit", "bot_prix"),
    ("guideon est payant", "bot_prix"),
    ("combien coûte le bot", "bot_prix"),
    ("c'est quoi le prix de guideon", "bot_prix"),
    ("il faut payer pour utiliser le bot", "bot_prix"),
    ("c'est quoi le vip", "bot_prix"),
    ("c'est quoi gold plus", "bot_prix"),
    ("combien coûte le gold+", "bot_prix"),
    ("quels sont les abonnements du bot", "bot_prix"),
    ("le premium apporte quoi", "bot_prix"),
    ("tarif de guideon", "bot_prix"),
    ("c'est gratuit", "bot_prix"),
    ("guideon gratuit", "bot_prix"),
    ("est-ce que le bot est gratuit", "bot_prix"),

    # ---- contrastes : l'ÉTAT du bot (dev_health) n'est pas sa présentation (info) ----
    ("le bot est en ligne en ce moment", "dev_health"),
    ("est-ce que le bot marche bien là", "dev_health"),
    ("le bot a un problème actuellement", "dev_health"),
    ("le bot est down", "dev_health"),
    ("état de santé du bot", "dev_health"),
    ("le bot fonctionne correctement en ce moment", "dev_health"),
    ("est-ce que le bot fonctionne là", "dev_health"),
    ("le bot répond normalement ?", "dev_health"),
    ("tout marche bien côté bot ?", "dev_health"),

    # ---- contrastes : ban avec une durée = tempban ; dégager quelqu'un du serveur = kick ----
    ("ban le 3 jours", "mod_tempban"),
    ("bannis ce membre pendant une semaine", "mod_tempban"),
    ("ban temporaire de 24h", "mod_tempban"),
    ("bannis-le pour 2 jours", "mod_tempban"),
    ("ban le pendant 48 heures", "mod_tempban"),
    ("bannis ce membre pour 12h", "mod_tempban"),
    ("exclus le pour 2 heures du serveur", "mod_tempban"),
    ("dégage ce membre du serveur", "mod_kick"),
    ("vire le du discord", "mod_kick"),
    ("fais le sortir du serveur", "mod_kick"),
]
