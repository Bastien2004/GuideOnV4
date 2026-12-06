"""
utils/text_wrap.py — Passage à la ligne automatique.

    wrap_text("Permet d'interviewer le développeur Ruixi62 pendant 20 minutes.", 60)
    → "Permet d'interviewer le développeur Ruixi62 pendant 20\\nminutes."

Règles :
  - une ligne fait au plus `width` caractères, espaces compris ;
  - on coupe sur les espaces : un mot n'est JAMAIS coupé en deux (un mot
    plus long que `width` reste entier, seul sur sa ligne) ;
  - les retours à la ligne déjà présents dans le texte sont conservés ;
  - un emoji Discord personnalisé (<:nom:id>) compte pour 1 caractère,
    comme à l'affichage (et n'est jamais coupé).
"""
from __future__ import annotations

import re

DEFAULT_WIDTH = 60

_CUSTOM_EMOJI = re.compile(r"<a?:\w+:\d+>")


def visible_length(text: str) -> int:
    """Longueur affichée : un emoji personnalisé Discord compte pour 1."""
    return len(_CUSTOM_EMOJI.sub("x", text))


def _wrap_line(line: str, width: int) -> list[str]:
    words = line.split()
    if not words:
        return [""]
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        if visible_length(current) + 1 + visible_length(word) <= width:
            current += " " + word
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def wrap_text(text: str | None, width: int = DEFAULT_WIDTH) -> str:
    """Insère des retours à la ligne pour qu'aucune ligne ne dépasse `width`
    caractères (espaces compris), sans jamais couper un mot."""
    if not text:
        return ""
    if width < 1:
        raise ValueError("width doit être >= 1")
    out: list[str] = []
    for line in text.replace("\r\n", "\n").split("\n"):
        out.extend(_wrap_line(line, width))
    return "\n".join(out)
