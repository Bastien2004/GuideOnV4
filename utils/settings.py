"""
utils/settings.py — Gestion des paramètres de configuration.
"""

from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Discord
    discord_token: str
    guild_alpha_id: int = 1496765275670839306
    guild_dev_id: int = 1400451664946794618
    guild_support_id: int = 1184114738813227059
    guild_anniv_id: int = 1411296579528294402

    report_channel_id: int = 1488233511277297976

    # Ping développeur
    dev_ping_channel_id: int = 1540659694807552051
    dev_ping_role_id: int = 1400451664971960410

    # Database
    database_url: str = "postgresql+asyncpg://guideon:guideon@localhost:5432/guideon"
    database_echo: bool = False

    # API FastAPI
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    # AUCUNE valeur par défaut (audit 2026-12) : l'ancien jeton écrit ici était
    # lisible par toute personne ayant accès au dépôt. Sans API_TOKEN dans
    # l'environnement, l'API refuse toutes les requêtes (cf. cogs/api/base.py).
    api_token: str = ""

    # NationsGlory
    ng_api_key: str = ""
    ng_api_base_url: str = "https://api.nationsglory.fr"

    youtube_api_key: str = ""

    twitch_client_id: str = ""
    twitch_client_secret: str = ""

    # URLs externes
    website_url: str = "https://guideonbot.guideon.dev/"
    # Pages du site : les offres (publique) et l'espace client (connexion requise).
    shop_url: str = "https://guideonbot.guideon.dev/offres"
    account_url: str = "https://guideonbot.guideon.dev/boutique"
    doc_url: str = "https://guideonbot.guideon.dev/aide"

    # Boutique GuideOn
    # Gold+ inclus dans un VIP. Le membre les attribue sur le site ; vip_slots_in_bot
    # ajoute les boutons dans /boutique (seulement si le site ne le fait plus, sinon
    # un VIP pourrait en attribuer des deux côtés).
    vip_gold_slots: int = 3
    vip_slots_in_bot: bool = False
    # Salon de l'équipe qui reçoit les ventes, résiliations et fins (0 = désactivé).
    shop_log_channel_id: int = 0

    # Logging
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["json", "console"] = "console"

settings = Settings()