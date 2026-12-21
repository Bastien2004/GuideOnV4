"""
build_connaissances.py — Construit la base de connaissances de l'IA à partir du VRAI code du bot et
de l'aide du site. À relancer quand une commande ou une page d'aide change (puis commiter les 2 JSON).

    python build_connaissances.py                         # bot seulement (cogs/)
    python build_connaissances.py --site C:/Users/basti/PhpstormProjects/guideon

Produit :
  - commandes.json : toutes les commandes slash (/groupe nom), leur description, leurs options, leur
    niveau ([VIP], [DEV], [OP]...) — lu dans cogs/ avec `ast`, sans lancer le bot ;
  - aide_index.json : les pages d'aide du site découpées en fiches (titre de section + texte + lien),
    au même format que wiki_index.json, donc cherchables avec search.WikiSearch (BM25).

Rien n'est chargé par torch : ces fichiers pèsent quelques centaines de Ko et restent légers en RAM.
"""

import argparse
import ast
import html
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
BOT = HERE.parent
SITE_URL = "https://guideonbot.guideon.dev"

try:
    from tokenizer import tokenize
except ImportError:                      # pragma: no cover
    from .tokenizer import tokenize

# Dossier de cogs/ -> nom du groupe slash (None = commande à la racine, ex. /ping).
GROUPES = {"commande": None, "config": "config", "ticket": "ticket", "birthday": "birthday", "dev": "dev",
           "ng": "ng", "invite": "invite", "giveaway": "giveaway", "mod": "mod", "exp": "exp", "qr": "qr",
           "alpha": "alpha", "iris": "iris", "delta": "delta", "ngstaff": "ngstaff", "medialink": "medialink",
           "eco": "eco", "rappel": "rappel"}

# Page d'aide du site associée à un groupe / une commande (clé = intention ou préfixe).
PAGES_AIDE = {
    "ticket": "ticket", "giveaway": "giveaway", "birthday": "birthday", "eco": "eco", "invite": "invite",
    "medialink": "medialink", "ng": "nationsglory", "mod": "automod", "config_bienvenue": "bienvenue",
    "config_autorole": "autorole", "config_role_reaction": "role_reaction", "config_role_react": "role_reaction",
    "config_join_to_create": "join_to_create", "commande": "utils", "qr": "utils", "rappel": "utils",
}


def _texte(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _nettoie_desc(desc):
    """'🎂 [VIP] Affiche ...' -> ('Affiche ...', 'VIP')"""
    tag = None
    m = re.search(r"\[([A-Z+]+)\]", desc)
    if m:
        tag = m.group(1)
        desc = desc.replace(m.group(0), "")
    desc = re.sub(r"^[^\wÀ-ÿ]+", "", desc).strip()          # emoji / symboles du début
    return desc, tag


from retraits import GROUPES_RETIRES, retire  # noqa: E402


def commandes():
    out = {}
    for dossier, groupe in GROUPES.items():
        if dossier in GROUPES_RETIRES:          # NationsGlory et serveurs privés : l'IA n'en parle pas
            continue
        for f in sorted((BOT / "cogs" / dossier).glob("*.py")):
            try:
                tree = ast.parse(f.read_text(encoding="utf-8"))
            except (SyntaxError, UnicodeDecodeError):
                continue
            # Sous-groupes déclarés dans le fichier : eco_drop = app_commands.Group(name="drop") -> /eco drop ...
            sous = {}
            for node in ast.walk(tree):
                if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
                        and ast.unparse(node.value.func).endswith("Group") and isinstance(node.targets[0], ast.Name)):
                    kw = {k.arg: _texte(k.value) for k in node.value.keywords if k.arg}
                    if kw.get("name"):
                        sous[node.targets[0].id] = kw["name"]
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                nom = desc = None
                options = {}
                for d in node.decorator_list:
                    if not isinstance(d, ast.Call):
                        continue
                    fn = ast.unparse(d.func)
                    kw = {k.arg: _texte(k.value) for k in d.keywords if k.arg}
                    if fn.endswith(".command") or fn == "command":
                        nom, desc = kw.get("name") or node.name, kw.get("description") or ""
                        parent = fn.rsplit(".", 1)[0]
                        if parent in sous:
                            nom = f"{sous[parent]} {nom}"
                    elif fn.endswith(".describe") or fn == "describe":
                        options.update({k: v for k, v in kw.items() if v})
                if not nom:
                    continue
                if not options:            # pas de describe : on liste au moins les paramètres
                    options = {a.arg: "" for a in node.args.args[1:] if a.arg not in ("self", "interaction", "ctx")}
                texte, tag = _nettoie_desc(desc or "")
                cle = (f"{groupe}_{nom}" if groupe else nom).replace(" ", "_")
                out[cle] = {
                    "commande": f"/{groupe} {nom}" if groupe else f"/{nom}",
                    "groupe": groupe or "commande",
                    "description": texte,
                    "niveau": tag,
                    "options": options,
                    "aide": _page_aide(cle, groupe or "commande"),
                }
    return {k: v for k, v in out.items() if not retire(k) and "nationsglory" not in v["description"].lower()}


def _page_aide(cle, groupe):
    page = PAGES_AIDE.get(cle) or PAGES_AIDE.get(groupe)
    return f"{SITE_URL}/aide/{page}" if page else None


# ── Pages d'aide du site ─────────────────────────────────────────────────────
def _blade_en_texte(src):
    src = re.sub(r"\{\{--.*?--\}\}", " ", src, flags=re.S)
    src = re.sub(r"<(style|script)\b.*?</\1>", " ", src, flags=re.S | re.I)
    src = re.sub(r"@push\(.*?@endpush", " ", src, flags=re.S)
    src = re.sub(r"@(section|php)\(.*?\)\s*", " ", src)
    src = re.sub(r"@\w+(\([^)]*\))?", " ", src)
    src = re.sub(r"\{\{.*?\}\}|\{!!.*?!!\}", " ", src, flags=re.S)
    return src


def fiches_site(site):
    docs = []
    for f in sorted((Path(site) / "resources/views/aideCommande").glob("*.blade.php")):
        page = f.name.replace(".blade.php", "")
        if page in ("menu", "nationsglory"):
            continue
        url = f"{SITE_URL}/aide/{'accueil' if page == 'acceuil' else page}"
        src = _blade_en_texte(f.read_text(encoding="utf-8"))
        # Découpe par titres h1-h3 : chaque section devient une fiche.
        morceaux = re.split(r"<h[1-3][^>]*>(.*?)</h[1-3]>", src, flags=re.S | re.I)
        titre_page = None
        for i in range(1, len(morceaux), 2):
            titre = html.unescape(re.sub(r"<[^>]+>|\s+", " ", morceaux[i])).strip()
            corps = html.unescape(re.sub(r"<[^>]+>", " ", morceaux[i + 1] if i + 1 < len(morceaux) else ""))
            corps = re.sub(r"\s+", " ", corps).strip()
            corps = re.sub(r"\s*Lecture ~\s*\d+\s*min\.?", "", corps).strip()
            titre_page = titre_page or titre
            # les maquettes interactives (« Essaie le système », boutons, « Réinitialiser ») ne sont pas de l'aide
            if len(corps) < 40 or "Maquette de démonstration" in corps or titre.lower().startswith("essaie"):
                continue
            for k in range(0, len(corps), 900):          # fiches de ~900 caractères
                bout = corps[k:k + 900]
                t = titre if titre_page == titre else f"{titre_page} — {titre}"
                docs.append({"title": t, "url": url, "text": bout,
                             "tokens": " ".join(tokenize(f"{t} {bout}"))})
    return docs


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", help="dossier du site Laravel (pour lire les pages d'aide)")
    a = ap.parse_args()
    cmds = commandes()
    (HERE / "commandes.json").write_text(json.dumps(cmds, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"commandes.json : {len(cmds)} commandes")
    if a.site:
        docs = fiches_site(a.site)
        (HERE / "aide_index.json").write_text(json.dumps({"docs": docs}, ensure_ascii=False), encoding="utf-8")
        print(f"aide_index.json : {len(docs)} fiches tirées de l'aide du site")
