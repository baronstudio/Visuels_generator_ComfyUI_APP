"""Mise au format final (JPG, grand côté en pixels fixe) et métadonnées intégrées à l'image."""

from __future__ import annotations

import io
import json
from pathlib import Path

from PIL import Image

# Balises EXIF lues par l'Explorateur Windows (Propriétés → Détails), en UTF-16.
XP_TITRE = 0x9C9B
XP_COMMENTAIRE = 0x9C9C
XP_MOTS_CLES = 0x9C9E
XP_SUJET = 0x9C9F
LOGICIEL = 0x0131


def _utf16(texte: str) -> bytes:
    return texte.encode("utf-16-le") + b"\x00\x00"


def recadrer(image: Image.Image, largeur: int, hauteur: int) -> Image.Image:
    """Agrandit/réduit pour couvrir largeur × hauteur puis recadre au centre."""
    if image.size == (largeur, hauteur):
        return image
    echelle = max(largeur / image.width, hauteur / image.height)
    taille = (max(largeur, round(image.width * echelle)), max(hauteur, round(image.height * echelle)))
    image = image.resize(taille, Image.Resampling.LANCZOS)
    gauche = (image.width - largeur) // 2
    haut = (image.height - hauteur) // 2
    return image.crop((gauche, haut, gauche + largeur, haut + hauteur))


def enregistrer_jpg(
    contenu: bytes,
    chemin: Path,
    largeur: int,
    hauteur: int,
    metadonnees: dict,
    qualite: int = 95,
    recadrer_image: bool = True,
) -> None:
    """Enregistre en JPG ; avec recadrer_image=False, l'image garde sa taille d'origine."""
    image = Image.open(io.BytesIO(contenu))
    image.load()
    if image.mode != "RGB":
        fond = Image.new("RGB", image.size, "white")
        rgba = image.convert("RGBA")
        fond.paste(rgba, mask=rgba.getchannel("A"))
        image = fond
    if recadrer_image:
        image = recadrer(image, largeur, hauteur)

    exif = Image.Exif()
    prompt = str(metadonnees.get("prompt", ""))
    titre = f"Slide {metadonnees.get('slide', '?')}"
    if metadonnees.get("type"):
        titre += f" · {metadonnees['type']}"
    exif[XP_TITRE] = _utf16(titre)
    exif[XP_SUJET] = _utf16(prompt)
    exif[XP_COMMENTAIRE] = _utf16(json.dumps(metadonnees, ensure_ascii=False, indent=1))
    exif[XP_MOTS_CLES] = _utf16(f"seed {metadonnees.get('seed', '')};{metadonnees.get('modele', '')}")
    exif[LOGICIEL] = "Visuels generator ComfyUI"

    chemin.parent.mkdir(parents=True, exist_ok=True)
    temporaire = chemin.with_suffix(".tmp")
    image.save(
        temporaire,
        "JPEG",
        quality=qualite,
        optimize=True,
        subsampling=0 if qualite >= 90 else 2,
        exif=exif,
        comment=json.dumps(metadonnees, ensure_ascii=False).encode("utf-8"),
    )
    temporaire.replace(chemin)


def lire_metadonnees(chemin: Path) -> dict:
    """Relit les métadonnées écrites par enregistrer_jpg (commentaire JPEG)."""
    with Image.open(chemin) as image:
        commentaire = image.info.get("comment", b"")
    if isinstance(commentaire, bytes):
        commentaire = commentaire.decode("utf-8", errors="replace")
    return json.loads(commentaire) if commentaire else {}
