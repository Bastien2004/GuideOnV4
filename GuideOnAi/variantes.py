"""
variantes.py — Plusieurs façons de répondre aux messages de conversation, pour que l'IA ne répète pas
toujours la même phrase. Aucun réentraînement nécessaire : ce sont juste des textes.

La réponse de response.py fait toujours partie du tirage ; ces variantes s'y ajoutent.
predict.py évite de redonner la même phrase deux fois de suite dans une conversation.
`{nom}` est remplacé par le prénom de la personne si elle l'a donné (« je m'appelle Léa ») ;
une variante avec `{nom}` n'est tirée que si le prénom est connu.
"""

VARIANTES = {
    "greeting": [
        "Hey ! 👋 Une question sur GuideOn ? Je suis là pour ça.",
        "Coucou ! Tu cherches une commande en particulier ?",
        "Salut {nom} ! Content de te revoir 😄 Je peux t'aider ?",
        "Yo {nom} ! Qu'est-ce que je peux faire pour toi ?",
    ],
    "how_are_you": [
        "Ça roule ! Mes serveurs tournent, mes commandes répondent, la vie est belle 😎 Et toi ?",
        "Toujours en forme, je ne dors jamais 🤖 Et de ton côté ?",
        "Très bien {nom}, merci ! Et toi, ça va ?",
    ],
    "thanks": [
        "De rien ! 😊",
        "Avec plaisir {nom} !",
        "Pas de quoi, c'est mon job 😎",
        "Toujours un plaisir d'aider !",
    ],
    "goodbye": [
        "Bye ! 👋",
        "À plus {nom} ! Bon jeu 🎮",
        "Ciao ! Reviens quand tu veux.",
    ],
    "who_are_you": [
        "Moi c'est GuideOn 🤖 : je connais toutes les commandes du bot et le wiki NationsGlory.",
        "Je suis l'IA de GuideOn. Pose-moi une question sur le bot et je te donne la bonne commande !",
    ],
    "what_can_you_do": [
        "Je t'explique les commandes du bot (tickets, modération, giveaways, économie, niveaux, rappels...) et je cherche dans le wiki NationsGlory. Essaie : « comment créer un ticket ? »",
        "Demande-moi comment faire quelque chose sur ton serveur avec GuideOn, je te donne la commande et la permission qu'il faut 😉",
    ],
    "joke": [
        "Pourquoi les bots Discord ne prennent jamais de vacances ? Parce qu'ils ont peur du timeout 😄",
        "Un modo entre dans un bar. Il ne dit rien, il `/mod clear` tout le monde 🍺",
        "Quelle est la commande préférée d'un fantôme ? `/ticket close`... boouuuh 👻",
        "Combien de devs faut-il pour changer une ampoule ? Aucun, c'est un problème matériel 💡",
        "J'ai voulu raconter une blague sur l'UDP, mais je ne suis pas sûr que tu la reçoives 📦",
    ],
    "compliment_bot": [
        "Oh merci, je rougis... enfin, mes LED rougissent 😳",
        "Trop gentil ! Toi aussi tu gères {nom} 😎",
        "Merci ! Je transmets les compliments à mon créateur 😄",
    ],
    "insult_bot": [
        "Aïe 😅 Je fais de mon mieux ! Dis-moi ce qui ne va pas, je vais essayer de t'aider.",
        "Ok ok, je prends note 😶 Si une réponse était fausse, reformule et je réessaie.",
    ],
    "bored": [
        "Tu t'ennuies ? Lance un `/giveaway` sur ton serveur, ça réveille tout le monde 🎉",
        "Va faire un tour sur les jeux du site GuideOn, il y en a pour tous les goûts 🎮",
    ],
    "are_you_there": [
        "Toujours là ! 🙋",
        "Présent ! Je t'écoute {nom}.",
    ],
    "no_deny": [
        "D'accord ! Dis-le-moi autrement et je réessaie 🙂",
        "Ok, oublions ça. Qu'est-ce que tu cherches exactement ?",
    ],
    "bot_avis": [
        "Franchement ? Un seul bot, en français, gratuit, qui fait tickets, modération, giveaways, niveaux, économie et plus encore 😎 Et tout se règle aussi depuis https://guideonbot.fr",
    ],
    "hors_sujet": [
        "Je suis spécialisé dans GuideOn et NationsGlory, donc là je passe mon tour 😅 Une question sur le bot ?",
        "Ça, ce n'est pas mon rayon ! Moi, je connais les commandes de GuideOn et le wiki NationsGlory 🤖",
        "Bonne question, mais je ne réponds qu'aux questions sur le bot GuideOn et NationsGlory. Essaie : « comment créer un giveaway ? »",
    ],
}

# Réponse quand la personne donne son prénom (« je m'appelle Léa »).
ENCHANTE = [
    "Enchanté {nom} ! 😊 Moi c'est GuideOn. Comment je peux t'aider ?",
    "Ravi de te connaître {nom} ! Une question sur le bot ?",
]
