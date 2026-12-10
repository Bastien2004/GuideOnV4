"""
views/ticket/transcript.py — Génération de transcript + suppression des tickets.
"""

from __future__ import annotations

import asyncio
import datetime
import html
import io
import json
import logging

import discord
from discord.ui import File, LayoutView, Separator, TextDisplay

from utils.container_universel import error_container, success_container
from views.ticket._helpers import code_text
from utils.managers import ticket_manager as tm
from utils.ticket_limits import DELETE_DELAY_SECONDS, TRANSCRIPT_HISTORY_LIMIT
from utils.system_colors import system_container

log = logging.getLogger(__name__)

# ============================================================
# 🧱 Template HTML transcript
# ============================================================

HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="fr">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Transcript {base_name}</title>
    <style>
        :root {{
            --bg: #1e1e2e; --surface: #313244; --text: #cdd6f4;
            --subtext: #a6adc8; --accent: #89b4fa; --purple: #cba6f7;
            --green: #a6e3a1; --red: #f38ba8;
        }}
        body {{
            font-family: 'Whitney', 'Helvetica Neue', Helvetica, Arial, sans-serif;
            background: var(--bg); color: var(--text); margin: 0; padding: 40px 20px;
            display: flex; justify-content: center;
        }}
        .container {{ max-width: 900px; width: 100%; }}
        .header {{
            background: var(--surface); padding: 25px; border-radius: 12px;
            border-left: 5px solid var(--accent); margin-bottom: 30px;
            box-shadow: 0 4px 15px rgba(0,0,0,0.3);
        }}
        h1 {{ margin: 0 0 10px 0; color: var(--accent); font-size: 24px; }}
        .meta-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 15px; font-size: 14px; }}
        .meta-item b {{ color: var(--subtext); text-transform: uppercase; font-size: 11px; letter-spacing: 0.5px; }}
        .meta-item p {{ margin: 3px 0 0 0; font-weight: 500; }}

        .chat {{ display: flex; flex-direction: column; gap: 20px; }}
        .message-group {{ display: flex; gap: 16px; transition: background 0.2s; padding: 5px; border-radius: 8px; }}
        .message-group:hover {{ background: rgba(255,255,255,0.02); }}
        .avatar {{ width: 45px; height: 45px; border-radius: 50%; background: var(--surface); flex-shrink: 0; }}
        .content-wrapper {{ flex-grow: 1; }}
        .author-info {{ display: flex; align-items: center; gap: 8px; margin-bottom: 4px; }}
        .author-name {{ font-weight: 600; color: var(--purple); }}
        .timestamp {{ font-size: 12px; color: var(--subtext); }}
        .msg-text {{ font-size: 15px; line-height: 1.5; white-space: pre-wrap; word-break: break-word; }}

        .attachment-box {{
            margin-top: 10px; padding: 10px; background: #181825; border-radius: 8px;
            border: 1px solid var(--surface); display: inline-flex; align-items: center; gap: 10px;
        }}
        .attachment-box a {{ color: var(--accent); text-decoration: none; font-size: 13px; }}
        .attachment-box a:hover {{ text-decoration: underline; }}
        .img-preview {{ max-width: 100%; border-radius: 8px; margin-top: 10px; max-height: 400px; border: 1px solid var(--surface); }}

        footer {{ margin-top: 50px; text-align: center; color: var(--subtext); font-size: 12px; opacity: 0.6; }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1>🎫 Transcript : {base_name}</h1>
            <div class="meta-grid">
                <div class="meta-item"><b>ID Ticket</b><p>{ticket_num}</p></div>
                <div class="meta-item"><b>Créateur</b><p>{pseudo} ({creator_id})</p></div>
                <div class="meta-item"><b>Raison</b><p>{raison}</p></div>
                <div class="meta-item"><b>Date de fermeture</b><p>{date_now}</p></div>
            </div>
        </div>
        <div class="chat">
            {rows}
        </div>
        <footer>GuideOn Studio</footer>
    </div>
</body>
</html>"""


# ============================================================
# 📄 Génération du transcript
# ============================================================

async def generate_transcripts(channel: discord.TextChannel, ticket: dict) -> tuple:
    """Renvoie ((html_bytes, html_name), (json_bytes, json_name))."""
    messages_data = []

    async for msg in channel.history(limit=TRANSCRIPT_HISTORY_LIMIT, oldest_first=True):
        content_escaped = html.escape(msg.clean_content) if msg.clean_content else ""
        messages_data.append({
            "author": html.escape(str(msg.author)),
            "author_id": msg.author.id,
            "avatar": html.escape(str(msg.author.display_avatar.url), quote=True),
            "timestamp": msg.created_at.strftime("%d/%m/%Y %H:%M"),
            "content": content_escaped,
            "attachments": [
                {
                    "url": html.escape(a.url, quote=True),
                    "is_img": (a.content_type.startswith("image") if a.content_type else False),
                }
                for a in msg.attachments
            ],
        })

    ticket_num = ticket.get("ticket_number", "0000")
    base_name = f"ticket-{ticket_num}"
    pseudo = html.escape(ticket.get("pseudo") or str(ticket.get("creator_id", "?")))
    raison_html = html.escape(ticket.get("raison") or "Non précisée")

    json_bytes = io.BytesIO(
        json.dumps(
            {"ticket": ticket, "messages": messages_data},
            indent=2, ensure_ascii=False,
        ).encode("utf-8")
    )
    json_bytes.seek(0)

    rows = ""
    for m in messages_data:
        att_html = ""
        for att in m["attachments"]:
            if att["is_img"]:
                att_html += f'<img src="{att["url"]}" class="img-preview">'
            else:
                att_html += (
                    f'<div class="attachment-box">📎 '
                    f'<a href="{att["url"]}" target="_blank">Fichier joint</a></div>'
                )

        rows += f"""
        <div class="message-group">
            <img src="{m['avatar']}" class="avatar">
            <div class="content-wrapper">
                <div class="author-info">
                    <span class="author-name">{m['author']}</span>
                    <span class="timestamp">{m['timestamp']}</span>
                </div>
                <div class="msg-text">{m['content'] or "<i>Composant ou Embed</i>"}</div>
                {att_html}
            </div>
        </div>"""

    html_content = HTML_TEMPLATE.format(
        base_name=html.escape(base_name),
        ticket_num=html.escape(str(ticket_num)),
        pseudo=pseudo,
        creator_id=html.escape(str(ticket.get("creator_id", "?"))),
        raison=raison_html,
        date_now=datetime.datetime.now().strftime("%d/%m/%Y %H:%M:%S"),
        rows=rows,
    )
    html_bytes = io.BytesIO(html_content.encode("utf-8"))
    html_bytes.seek(0)

    return (html_bytes, f"{base_name}.html"), (json_bytes, f"{base_name}.json")


# ============================================================
# 🗑️ Suppression définitive
# ============================================================

async def do_delete_ticket(interaction: discord.Interaction, channel: discord.TextChannel, ticket: dict) -> None:
    """Archive (transcript) → supprime en DB → supprime le salon après délai."""
    if not interaction.response.is_done():
        await interaction.response.defer(ephemeral=True)

    guild_id = interaction.guild_id
    panel = await tm.get_panel(guild_id, ticket.get("panel_id", ""))
    await interaction.followup.send(
        "⌛ Archivage et génération du transcript en cours...", ephemeral=True
    )

    try:
        (h_bytes, h_name), (j_bytes, j_name) = await generate_transcripts(channel, ticket)

        if panel:
            tc_id = panel.get("transcript_channel_id")
            tc = interaction.guild.get_channel(int(tc_id)) if tc_id else None
            if tc:
                # Carte unique, compacte : les 2 fichiers (HTML lisible +
                # export JSON brut) sont intégrés comme composants natifs
                # « File » (chip compact avec icône de téléchargement),
                # au lieu d'être postés en pièces jointes brutes dans un
                # 2e message séparé (ancien rendu peu lisible, cf. audit
                # 2026-10-16 — « ne pas afficher les fichiers, juste un
                # bouton télécharger sur une interface moderne »).
                log_view = LayoutView(timeout=None)
                lc = system_container("ticket")
                lc.add_item(TextDisplay(f"# 📄 Transcript — Ticket #{ticket.get('ticket_number')}"))
                lc.add_item(Separator())
                lc.add_item(TextDisplay(
                    f"**Utilisateur :** <@{ticket['creator_id']}>\n"
                    f"**Fermé par :** {interaction.user.mention}\n"
                    f"**Raison :** {code_text(ticket.get('raison'), empty='Inconnue')}"
                ))
                lc.add_item(Separator())
                lc.add_item(TextDisplay("-# 📥 Transcript (HTML)"))
                lc.add_item(File(f"attachment://{h_name}"))
                lc.add_item(TextDisplay("-# 🗂️ Export brut (JSON)"))
                lc.add_item(File(f"attachment://{j_name}"))
                lc.add_item(Separator())
                lc.add_item(TextDisplay("-# GuideOn Studio"))
                log_view.add_item(lc)

                try:
                    await tc.send(
                        view=log_view,
                        allowed_mentions=discord.AllowedMentions.none(),
                        files=[
                            discord.File(fp=h_bytes, filename=h_name),
                            discord.File(fp=j_bytes, filename=j_name),
                        ],
                    )
                except discord.HTTPException:
                    log.exception(
                        "[TICKET] Envoi du transcript au salon %s échoué (guild=%s, ticket=%s).",
                        tc.id, guild_id, ticket.get("ticket_number"),
                    )
            else:
                log.warning("[TICKET] Salon transcript %s introuvable (guild=%s).", tc_id, guild_id)

        await tm.delete_ticket(channel.id)

        await interaction.followup.send(
            view=success_container(
                "Le transcript a été envoyé. Ce salon va maintenant être supprimé."
            ),
            ephemeral=True,
        )

        await asyncio.sleep(DELETE_DELAY_SECONDS)

        try:
            await channel.delete(
                reason=f"Ticket #{ticket.get('ticket_number')} supprimé par {interaction.user}"
            )
        except discord.NotFound:
            log.warning(
                "[TICKET] Salon %s déjà supprimé au moment du delete() (ticket #%s) — rien à faire.",
                channel.id, ticket.get("ticket_number"),
            )
        except discord.HTTPException:
            log.exception(
                "[TICKET] Erreur Discord lors de la suppression du salon %s (ticket #%s).",
                channel.id, ticket.get("ticket_number"),
            )
            try:
                await interaction.followup.send(
                    view=error_container(
                        "Le salon n'a pas pu être supprimé automatiquement (erreur Discord). "
                        "Vous pouvez le supprimer manuellement."
                    ),
                    ephemeral=True,
                )
            except discord.HTTPException:
                log.warning(
                    "[TICKET] Impossible d'envoyer le message d'erreur de suppression pour le ticket %s.",
                    channel.id,
                )

    except Exception:
        log.exception("Erreur critique pendant la suppression du ticket %s.", channel.id)
        try:
            await interaction.followup.send(
                view=error_container("Une erreur est survenue lors de la génération du transcript."),
                ephemeral=True,
            )
        except discord.HTTPException:
            log.warning(
                "[TICKET] Impossible d'envoyer le message d'erreur pour le ticket %s "
                "(salon probablement déjà supprimé).",
                channel.id,
            )