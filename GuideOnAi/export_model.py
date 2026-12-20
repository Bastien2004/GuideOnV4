"""
export_model.py — Convertit model.pth (torch) en model.npz (numpy), le seul fichier utilisé par le bot.

Pourquoi : torch pèse environ 200 Mo de RAM et plusieurs centaines de Mo dans l'image Docker, alors
que le calcul du modèle (2 multiplications de matrices) se fait très bien avec numpy. torch ne sert
donc plus qu'à ENTRAÎNER, sur ton PC. train.py appelle export() tout seul à la fin.

À la main :  python export_model.py
"""

from pathlib import Path

import numpy as np

HERE = Path(__file__).parent


def export(pth=HERE / "model.pth", npz=HERE / "model.npz"):
    import torch                       # seulement ici : le bot n'en a pas besoin

    ck = torch.load(pth, map_location="cpu")
    state = ck["model_state"]
    vocab = ck["vocabulary"]
    words = sorted(vocab, key=vocab.get) if isinstance(vocab, dict) else list(vocab)
    np.savez_compressed(
        npz,
        W1=state["layer1.weight"].numpy().T.astype(np.float32),   # (vocabulaire, cachée)
        b1=state["layer1.bias"].numpy().astype(np.float32),
        W2=state["layer2.weight"].numpy().T.astype(np.float32),   # (cachée, intentions)
        b2=state["layer2.bias"].numpy().astype(np.float32),
        vocabulary=np.array(words),
        intents=np.array(ck["intents"]),
    )
    print(f"[export] {Path(npz).name} écrit : {len(words)} mots, {len(ck['intents'])} intentions")


if __name__ == "__main__":
    export()
