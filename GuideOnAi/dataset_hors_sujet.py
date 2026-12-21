"""
dataset_hors_sujet.py — Intention « hors_sujet » : tout ce qui ne concerne ni le bot GuideOn ni son site (NationsGlory compris).

Pourquoi : un classificateur range TOUJOURS une phrase dans une intention connue. Sans intention
« hors sujet », « fais-moi une recette de crêpes » partait en `joke` à 96 % de confiance.
Avec elle, le modèle a le droit de répondre « ce n'est pas pour moi ».

Règles pour enrichir :
  - des sujets variés (cuisine, devoirs, code, sport, culture générale, santé, argent réel...) ;
  - éviter les mots qui sont des commandes du bot (ticket, ban, giveaway, niveau, serveur, rôle...),
    sinon on apprend au modèle à refuser de vraies questions ;
  - après modification : python train.py
"""

HORS_SUJET = [
    # culture générale
    ("quelle est la capitale de la france", "hors_sujet"),
    ("qui a gagné la coupe du monde de foot", "hors_sujet"),
    ("qui est le président des états-unis", "hors_sujet"),
    ("en quelle année a eu lieu la révolution française", "hors_sujet"),
    ("combien d'habitants en chine", "hors_sujet"),
    ("quelle est la plus haute montagne du monde", "hors_sujet"),
    ("explique moi la théorie de la relativité", "hors_sujet"),
    ("pourquoi le ciel est bleu", "hors_sujet"),
    ("explique moi comment se forme un trou noir", "hors_sujet"),
    ("qui a peint la joconde", "hors_sujet"),
    # cuisine
    ("fais moi une recette de crêpes", "hors_sujet"),
    ("comment cuire des pâtes", "hors_sujet"),
    ("donne moi une recette de gâteau au chocolat", "hors_sujet"),
    ("qu'est-ce que je mange ce soir", "hors_sujet"),
    ("combien de temps cuire un oeuf dur", "hors_sujet"),
    # devoirs, maths
    ("fais mes devoirs de maths", "hors_sujet"),
    ("résous cette équation x au carré plus deux", "hors_sujet"),
    ("combien font 25 fois 48", "hors_sujet"),
    ("écris moi une dissertation sur victor hugo", "hors_sujet"),
    ("traduis cette phrase en anglais", "hors_sujet"),
    ("aide moi pour mon exposé d'histoire", "hors_sujet"),
    ("corrige mon orthographe", "hors_sujet"),
    # programmation (pas les commandes du bot)
    ("écris moi un code python", "hors_sujet"),
    ("comment faire une boucle en javascript", "hors_sujet"),
    ("code moi un site web en html", "hors_sujet"),
    ("explique moi les pointeurs en c", "hors_sujet"),
    ("fais moi un script pour trier une liste", "hors_sujet"),
    # sport, loisirs, médias
    ("qui va gagner le match ce soir", "hors_sujet"),
    ("conseille moi un film à regarder", "hors_sujet"),
    ("quelle série netflix regarder", "hors_sujet"),
    ("recommande moi une musique", "hors_sujet"),
    ("quel livre lire cet été", "hors_sujet"),
    ("tu connais le dernier album de jul", "hors_sujet"),
    ("quel est le meilleur jeu sur ps5", "hors_sujet"),
    ("comment battre le boss final de elden ring", "hors_sujet"),
    # vie quotidienne, santé, argent réel
    ("j'ai mal à la tête qu'est-ce que je prends", "hors_sujet"),
    ("comment perdre du poids rapidement", "hors_sujet"),
    ("dans quoi investir mon argent", "hors_sujet"),
    ("est-ce que je dois acheter du bitcoin", "hors_sujet"),
    ("comment draguer une fille", "hors_sujet"),
    ("ma copine m'a quitté que faire", "hors_sujet"),
    ("comment réparer ma voiture", "hors_sujet"),
    ("quel téléphone acheter", "hors_sujet"),
    ("comment trouver un travail", "hors_sujet"),
    ("où partir en vacances", "hors_sujet"),
    ("quelle heure est le train pour paris", "hors_sujet"),
    # politique, religion, actualité
    ("tu votes pour qui", "hors_sujet"),
    ("tu crois en dieu", "hors_sujet"),
    ("que penses-tu de la guerre", "hors_sujet"),
    ("donne moi les infos du jour", "hors_sujet"),
    # demandes de génération
    ("écris moi un poème d'amour", "hors_sujet"),
    ("invente moi une histoire de dragons", "hors_sujet"),
    ("dessine moi un chat", "hors_sujet"),
    ("génère une image de paysage", "hors_sujet"),
    ("rédige ma lettre de motivation", "hors_sujet"),
    # sciences, école
    ("explique moi la gravité", "hors_sujet"),
    ("comment fonctionne le corps humain", "hors_sujet"),
    ("c'est quoi l'adn", "hors_sujet"),
    ("aide moi à réviser mon bac", "hors_sujet"),
    ("conjugue le verbe aller au passé simple", "hors_sujet"),
    ("quelle est la formule de l'aire d'un cercle", "hors_sujet"),
    ("qui était napoléon", "hors_sujet"),
    ("résume moi la seconde guerre mondiale", "hors_sujet"),
    ("apprends moi l'anglais", "hors_sujet"),
    # musique, art, loisirs
    ("donne moi les paroles d'une chanson", "hors_sujet"),
    ("comment jouer de la guitare", "hors_sujet"),
    ("quel est ton chanteur préféré", "hors_sujet"),
    ("propose moi une activité pour ce week-end", "hors_sujet"),
    ("comment dessiner un visage", "hors_sujet"),
    ("quel est le meilleur anime", "hors_sujet"),
    # sport
    ("qui a gagné le tour de france", "hors_sujet"),
    ("donne moi un programme de musculation", "hors_sujet"),
    ("c'est quand le prochain match du psg", "hors_sujet"),
    # tech hors bot, achats, vie pratique
    ("mon ordinateur est lent que faire", "hors_sujet"),
    ("comment installer windows", "hors_sujet"),
    ("quelle carte graphique acheter", "hors_sujet"),
    ("comment ouvrir un compte en banque", "hors_sujet"),
    ("combien coûte un billet d'avion pour new york", "hors_sujet"),
    ("comment déclarer mes impôts", "hors_sujet"),
    ("donne moi le numéro de la pizzeria", "hors_sujet"),
    ("quel cadeau offrir à ma mère", "hors_sujet"),
    ("comment s'occuper d'un chien", "hors_sujet"),
    ("comment faire pousser des tomates", "hors_sujet"),
    ("mon chat est malade", "hors_sujet"),
    ("comment arrêter de fumer", "hors_sujet"),
    # « qui a ... » / « aide moi en ... » : ne pas confondre avec le créateur du bot ou l'aide du bot
    ("qui a inventé internet", "hors_sujet"),
    ("qui a composé la cinquième symphonie", "hors_sujet"),
    ("qui a construit la tour eiffel", "hors_sujet"),
    ("aide moi pour mon devoir de svt", "hors_sujet"),
    ("aide moi en géographie", "hors_sujet"),
    ("aide moi à faire mon cv", "hors_sujet"),
]
