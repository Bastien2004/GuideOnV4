"""
souvenirs.py — Mémoire DURABLE de l'IA : elle se souvient des conversations passées, même après un
redémarrage du bot ou plusieurs jours sans parler.

Stockage : un petit fichier SQLite (module sqlite3, inclus dans Python : 0 dépendance, 0 €, quasi 0 RAM).
Par défaut dans  <bot>/data/guideonai_souvenirs.sqlite  — le dossier ./data est monté en volume Docker
(docker-compose.yml), donc il survit aux `docker compose up -d --build`.
Chemin modifiable avec la variable d'environnement GUIDEONAI_SOUVENIRS.

Ce qui est retenu, par personne (clé = session_id envoyé à l'API) :
  - son prénom, si elle l'a donné (« je m'appelle Léa ») ;
  - les SUJETS abordés (nom de l'intention + date), 30 au maximum ;
  - le nombre de messages et la date de la dernière visite.
Ce qui n'est PAS retenu : le texte des messages. On garde le sujet (« ticket_close »), pas la phrase :
c'est suffisant pour « la dernière fois on parlait des tickets » et ça limite les données personnelles.

RGPD : « oublie-moi » efface tout ce qui concerne la personne ; une personne inactive depuis
JOURS_CONSERVATION jours est effacée automatiquement.
"""

import json
import os
import sqlite3
import threading
import time
from pathlib import Path

CHEMIN = Path(os.environ.get(
    "GUIDEONAI_SOUVENIRS",
    Path(__file__).resolve().parent.parent / "data" / "guideonai_souvenirs.sqlite",
))
SUJETS_MAX = 30
JOURS_CONSERVATION = 180


class Souvenirs:
    def __init__(self, chemin=CHEMIN):
        self.chemin = Path(chemin)
        self._verrou = threading.Lock()
        self._db = None
        try:
            self.chemin.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(self.chemin, check_same_thread=False, timeout=5)
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS souvenirs ("
                " cle TEXT PRIMARY KEY, nom TEXT, sujets TEXT NOT NULL DEFAULT '[]',"
                " messages INTEGER NOT NULL DEFAULT 0, premiere REAL, derniere REAL)"
            )
            self._db.execute("DELETE FROM souvenirs WHERE derniere < ?", (time.time() - JOURS_CONSERVATION * 86400,))
            self._db.commit()
        except (sqlite3.Error, OSError) as e:          # pas de disque : l'IA marche, sans mémoire durable
            print(f"[souvenirs] mémoire durable désactivée : {e}")
            self._db = None

    def lire(self, cle):
        """{nom, sujets: [[intention, horodatage], ...], messages, premiere, derniere} ou None."""
        if self._db is None or cle is None:
            return None
        with self._verrou:
            row = self._db.execute(
                "SELECT nom, sujets, messages, premiere, derniere FROM souvenirs WHERE cle = ?", (str(cle),)
            ).fetchone()
        if not row:
            return None
        return {"nom": row[0], "sujets": json.loads(row[1]), "messages": row[2], "premiere": row[3], "derniere": row[4]}

    def noter(self, cle, intent=None, nom=None):
        """Compte un message ; retient le sujet (si `intent`) et le prénom (si `nom`)."""
        if self._db is None or cle is None:
            return
        now = time.time()
        with self._verrou:
            row = self._db.execute("SELECT nom, sujets FROM souvenirs WHERE cle = ?", (str(cle),)).fetchone()
            sujets = json.loads(row[1]) if row else []
            if intent:
                if sujets and sujets[-1][0] == intent:
                    sujets[-1][1] = now
                else:
                    sujets.append([intent, now])
                sujets = sujets[-SUJETS_MAX:]
            nom = nom or (row[0] if row else None)
            self._db.execute(
                "INSERT INTO souvenirs (cle, nom, sujets, messages, premiere, derniere) VALUES (?, ?, ?, 1, ?, ?)"
                " ON CONFLICT(cle) DO UPDATE SET nom = excluded.nom, sujets = excluded.sujets,"
                " messages = messages + 1, derniere = excluded.derniere",
                (str(cle), nom, json.dumps(sujets), now, now),
            )
            self._db.commit()

    def oublier(self, cle):
        if self._db is None or cle is None:
            return
        with self._verrou:
            self._db.execute("DELETE FROM souvenirs WHERE cle = ?", (str(cle),))
            self._db.commit()


def il_y_a(horodatage):
    """« tout à l'heure », « hier », « il y a 3 jours »..."""
    d = time.time() - horodatage
    if d < 3600:
        return "tout à l'heure"
    if d < 86400:
        return f"il y a {int(d // 3600)} h"
    jours = int(d // 86400)
    if jours == 1:
        return "hier"
    if jours < 30:
        return f"il y a {jours} jours"
    return f"il y a {jours // 30} mois"
