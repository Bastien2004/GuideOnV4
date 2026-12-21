"""
dataset_personnalite.py — L'IA parle d'elle-même et tient une conversation simple.

Intentions (réponses variées dans variantes.py, rien dans response.py sauf le texte par défaut) :
  ia_nature, ia_fonctionnement, ia_chatgpt, ia_memoire, ia_sentiments, ia_age, ia_gouts,
  quoi_de_neuf, humeur_triste, humeur_content, excuse, bonne_nuit
+ des commandes qui n'avaient pas d'intention (économie, auto-fil).

Règle : chaque phrase doit avoir un mot qui la distingue (« chatgpt », « sentiments », « triste »...),
jamais un mot de commande (ticket, ban, giveaway...), sinon elle volerait des questions au bot.
Après modification : python train.py
"""

NEW_INTENTS_PERSO = [
    "ia_nature", "ia_fonctionnement", "ia_chatgpt", "ia_memoire", "ia_sentiments", "ia_age", "ia_gouts",
    "quoi_de_neuf", "humeur_triste", "humeur_content", "excuse", "bonne_nuit",
    "eco_pay", "eco_shop", "eco_inventaire", "eco_articles", "eco_config_shop", "eco_top", "eco_drop",
    "eco_inv_admin", "config_auto_fil",
]

PERSONNALITE = [
    # ---- ia_nature ----
    ("t'es un robot", "ia_nature"),
    ("es-tu humain", "ia_nature"),
    ("tu es une ia ?", "ia_nature"),
    ("tu es une vraie personne", "ia_nature"),
    ("je parle à un bot ou à un humain", "ia_nature"),
    ("tu es une intelligence artificielle", "ia_nature"),
    ("y a quelqu'un de réel derrière", "ia_nature"),
    ("t'es un humain ou une machine", "ia_nature"),
    ("tu es réel", "ia_nature"),

    # ---- ia_fonctionnement ----
    ("comment tu fonctionnes", "ia_fonctionnement"),
    ("comment tu comprends mes questions", "ia_fonctionnement"),
    ("comment tu as été créée", "ia_fonctionnement"),
    ("tu apprends tout seul", "ia_fonctionnement"),
    ("comment tu sais tout ça", "ia_fonctionnement"),
    ("tu es entraînée comment", "ia_fonctionnement"),
    ("explique moi ton fonctionnement", "ia_fonctionnement"),
    ("tu réfléchis comment", "ia_fonctionnement"),
    ("c'est quoi ton cerveau", "ia_fonctionnement"),
    ("comment tu trouves tes réponses", "ia_fonctionnement"),

    # ---- ia_chatgpt ----
    ("tu es chatgpt", "ia_chatgpt"),
    ("tu utilises openai", "ia_chatgpt"),
    ("t'es basée sur gpt", "ia_chatgpt"),
    ("tu es claude", "ia_chatgpt"),
    ("t'es mieux que chatgpt", "ia_chatgpt"),
    ("tu es gemini", "ia_chatgpt"),
    ("c'est chatgpt derrière", "ia_chatgpt"),
    ("tu es un llm", "ia_chatgpt"),
    ("quel modèle d'ia tu utilises", "ia_chatgpt"),

    # ---- ia_memoire ----
    ("qu'est-ce que tu retiens de moi", "ia_memoire"),
    ("tu enregistres nos conversations", "ia_memoire"),
    ("tu gardes mes messages", "ia_memoire"),
    ("mes données sont stockées où", "ia_memoire"),
    ("tu as une mémoire", "ia_memoire"),
    ("comment effacer mes données", "ia_memoire"),
    ("tu espionnes ce que j'écris", "ia_memoire"),
    ("tu sauvegardes ce que je dis", "ia_memoire"),

    # ---- ia_sentiments ----
    ("tu as des sentiments", "ia_sentiments"),
    ("tu es heureuse", "ia_sentiments"),
    ("tu ressens des émotions", "ia_sentiments"),
    ("tu m'aimes", "ia_sentiments"),
    ("t'es triste parfois", "ia_sentiments"),
    ("tu as peur de quelque chose", "ia_sentiments"),
    ("tu es vivante", "ia_sentiments"),
    ("tu as une conscience", "ia_sentiments"),
    ("tu rêves", "ia_sentiments"),

    # ---- ia_age ----
    ("quel âge as-tu", "ia_age"),
    ("tu as quel âge", "ia_age"),
    ("depuis quand tu existes", "ia_age"),
    ("tu es née quand", "ia_age"),
    ("c'est quoi ta date de naissance", "ia_age"),
    ("tu as été créée en quelle année", "ia_age"),
    ("t'es vieille ou récente", "ia_age"),

    # ---- ia_gouts ----
    ("c'est quoi ta couleur préférée", "ia_gouts"),
    ("tu aimes quoi dans la vie", "ia_gouts"),
    ("c'est quoi ton jeu préféré", "ia_gouts"),
    ("t'as un plat préféré", "ia_gouts"),
    ("tu préfères les chats ou les chiens", "ia_gouts"),
    ("ta musique préférée", "ia_gouts"),
    ("t'aimes minecraft", "ia_gouts"),
    ("c'est quoi ta passion", "ia_gouts"),
    ("ton film préféré", "ia_gouts"),

    # ---- quoi_de_neuf ----
    ("quoi de neuf", "quoi_de_neuf"),
    ("tu fais quoi", "quoi_de_neuf"),
    ("quoi de beau", "quoi_de_neuf"),
    ("tu fais quoi de beau", "quoi_de_neuf"),
    ("ça dit quoi", "quoi_de_neuf"),
    ("quelles nouvelles", "quoi_de_neuf"),
    ("t'es occupée là", "quoi_de_neuf"),
    ("tu fais quoi de ta journée", "quoi_de_neuf"),

    # ---- humeur_triste ----
    ("je suis triste", "humeur_triste"),
    ("ça va pas trop", "humeur_triste"),
    ("j'ai passé une sale journée", "humeur_triste"),
    ("je déprime", "humeur_triste"),
    ("je suis fatigué", "humeur_triste"),
    ("j'en ai marre", "humeur_triste"),
    ("je suis stressé", "humeur_triste"),
    ("bof pas terrible", "humeur_triste"),
    ("ça va mal", "humeur_triste"),

    # ---- humeur_content ----
    ("je suis content", "humeur_content"),
    ("trop bien", "humeur_content"),
    ("génial", "humeur_content"),
    ("super journée", "humeur_content"),
    ("je suis de bonne humeur", "humeur_content"),
    ("ça va super", "humeur_content"),
    ("je vais bien", "humeur_content"),
    ("ça va bien et toi", "humeur_content"),
    ("nickel", "humeur_content"),

    # ---- excuse ----
    ("désolé", "excuse"),
    ("pardon", "excuse"),
    ("excuse moi", "excuse"),
    ("je me suis trompé", "excuse"),
    ("oups", "excuse"),
    ("autant pour moi", "excuse"),
    ("je retire ce que j'ai dit", "excuse"),

    # ---- bonne_nuit ----
    ("je vais dormir", "bonne_nuit"),
    ("je vais me coucher", "bonne_nuit"),
    ("dodo", "bonne_nuit"),
    ("je vais au lit", "bonne_nuit"),
    ("fais de beaux rêves", "bonne_nuit"),

    # ================= commandes sans intention jusqu'ici =================
    # ---- eco_pay ----
    ("donner de l'argent à un ami", "eco_pay"),
    ("comment envoyer des pièces à un membre", "eco_pay"),
    ("je veux faire un don d'argent", "eco_pay"),
    ("transférer de l'argent à quelqu'un", "eco_pay"),
    ("payer un autre joueur", "eco_pay"),
    ("virement d'argent à un membre", "eco_pay"),
    ("offrir des sous à mon pote", "eco_pay"),
    # ---- eco_shop ----
    ("ouvrir la boutique du serveur", "eco_shop"),
    ("acheter un article", "eco_shop"),
    ("qu'est-ce qu'on peut acheter avec l'argent", "eco_shop"),
    ("où est le magasin", "eco_shop"),
    ("dépenser mon argent", "eco_shop"),
    ("voir les articles en vente", "eco_shop"),
    ("acheter un rôle avec mes pièces", "eco_shop"),
    # ---- eco_inventaire ----
    ("voir mon inventaire", "eco_inventaire"),
    ("qu'est-ce que j'ai acheté", "eco_inventaire"),
    ("utiliser un objet acheté", "eco_inventaire"),
    ("mes achats", "eco_inventaire"),
    ("activer mon boost", "eco_inventaire"),
    ("liste de mes objets", "eco_inventaire"),
    # ---- eco_articles ----
    ("créer un article dans la boutique", "eco_articles"),
    ("ajouter un objet à vendre", "eco_articles"),
    ("gérer les articles du shop", "eco_articles"),
    ("supprimer un article de la boutique", "eco_articles"),
    ("mettre un rôle en vente", "eco_articles"),
    ("modifier le prix d'un article", "eco_articles"),
    # ---- eco_config_shop ----
    ("personnaliser la boutique", "eco_config_shop"),
    ("changer le titre de la boutique", "eco_config_shop"),
    ("mettre une image sur le shop", "eco_config_shop"),
    ("changer la couleur du magasin", "eco_config_shop"),
    ("description de la boutique", "eco_config_shop"),
    # ---- eco_top ----
    ("statistiques de l'économie", "eco_top"),
    ("combien d'argent circule sur le serveur", "eco_top"),
    ("stats de l'argent distribué aujourd'hui", "eco_top"),
    ("moyenne d'argent des membres", "eco_top"),
    ("bilan de l'économie du serveur", "eco_top"),
    # ---- eco_drop ----
    ("lancer un drop d'argent", "eco_drop"),
    ("faire un drop dans le salon", "eco_drop"),
    ("le premier qui clique gagne", "eco_drop"),
    ("drop d'exp bonus", "eco_drop"),
    ("drop d'un article", "eco_drop"),
    ("organiser un drop", "eco_drop"),
    ("drop d'invitations", "eco_drop"),
    # ---- eco_inv_admin ----
    ("réinitialiser l'inventaire d'un membre", "eco_inv_admin"),
    ("ajouter un objet dans l'inventaire de quelqu'un", "eco_inv_admin"),
    ("retirer un objet à un membre", "eco_inv_admin"),
    ("vider l'inventaire d'un joueur", "eco_inv_admin"),
    ("gérer l'inventaire des membres", "eco_inv_admin"),
    # ---- config_auto_fil ----
    ("créer des fils automatiquement", "config_auto_fil"),
    ("auto fil", "config_auto_fil"),
    ("ouvrir un thread sur chaque message", "config_auto_fil"),
    ("configurer les threads automatiques", "config_auto_fil"),
    ("un fil de discussion pour chaque post", "config_auto_fil"),
    ("activer la création de fils", "config_auto_fil"),
]
