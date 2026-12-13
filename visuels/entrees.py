"""Images d'entrée et masques : recherche sur le disque et préparation avant envoi."""

from __future__ import annotations

import io
from pathlib import Path

from PIL import Image

EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")
TYPES_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}


class Bibliotheque:
    """Index des images trouvées dans les dossiers d'entrée (sous-dossiers compris)."""

    def __init__(self, racines: list[Path], exclure: list[Path] | None = None):
        self.racines = [r.resolve() for r in racines if r and r.exists()]
        exclus = [e.resolve() for e in (exclure or [])]
        self.fichiers: list[Path] = []
        vus: set[Path] = set()
        for racine in self.racines:
            for chemin in racine.rglob("*"):
                if chemin.suffix.lower() not in EXTENSIONS or not chemin.is_file():
                    continue
                chemin = chemin.resolve()
                if chemin in vus or any(chemin.is_relative_to(e) for e in exclus):
                    continue
                vus.add(chemin)
                self.fichiers.append(chemin)

    def trouver(self, nom: str) -> Path | None:
        """slide_01.jpg → le fichier de ce nom (le PNG du même nom s'il existe à côté), sinon même nom de base."""
        nom = Path(nom.strip().strip("«»\"'")).name
        if not nom:
            return None
        exacts = [f for f in self.fichiers if f.name.lower() == nom.lower()]
        if exacts:
            choisi = max(exacts, key=lambda f: f.stat().st_mtime)
            png = choisi.with_suffix(".png")
            return png if png != choisi and png in self.fichiers else choisi
        base = Path(nom).stem.lower()
        memes = [f for f in self.fichiers if f.stem.lower() == base]
        if not memes:
            return None
        return min(memes, key=lambda f: (EXTENSIONS.index(f.suffix.lower()), -f.stat().st_mtime))

    def masque(self, base: str) -> Path | None:
        """Masque fourni pour une ligne : <base>_masque.png (ou .jpg…)."""
        return self.trouver(f"{base}_masque.png") if any(
            f.stem.lower() == f"{base}_masque".lower() for f in self.fichiers
        ) else None


def type_mime(chemin: Path) -> str:
    return TYPES_MIME.get(chemin.suffix.lower(), "image/png")


def preparer_masque(chemin: Path) -> bytes:
    """Masque en noir et blanc (blanc = zone à modifier), en PNG.

    Accepte un masque peint en blanc sur noir, ou une image dont la zone à modifier est
    transparente (comme le MaskEditor de ComfyUI).
    """
    with Image.open(chemin) as image:
        image.load()
        if "A" in image.getbands() and image.getchannel("A").getextrema()[0] < 250:
            masque = image.getchannel("A").point(lambda a: 255 if a < 128 else 0)
        else:
            masque = image.convert("L").point(lambda v: 255 if v > 127 else 0)
    tampon = io.BytesIO()
    masque.convert("RGB").save(tampon, "PNG")
    return tampon.getvalue()
