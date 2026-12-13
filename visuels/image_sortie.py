"""Mise au format final et métadonnées intégrées à l'image.

PNG (par défaut) : l'image garde les champs « prompt » / « workflow » écrits par ComfyUI ;
glisser le fichier dans ComfyUI recharge le graphe du workflow avec les réglages de l'image.
JPG : plus léger, mais sans graphe ComfyUI (seulement nos informations).
"""

from __future__ import annotations

import io
import json
from pathlib import Path

from PIL import Image
from PIL.PngImagePlugin import PngInfo

# Balises EXIF lues par l'Explorateur Windows (Propriétés → Détails), en UTF-16.
XP_TITRE = 0x9C9B
XP_COMMENTAIRE = 0x9C9C
XP_MOTS_CLES = 0x9C9E
XP_SUJET = 0x9C9F
LOGICIEL = 0x0131

CHAMPS_COMFYUI = ("prompt", "workflow")
CHAMP_VISUELS = "visuels"  # nos informations (slide, variante, réglages…), JSON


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


def _exif(metadonnees: dict) -> Image.Exif:
    exif = Image.Exif()
    titre = f"Slide {metadonnees.get('slide', '?')}"
    if metadonnees.get("type"):
        titre += f" · {metadonnees['type']}"
    if metadonnees.get("variante"):
        titre += f" · {metadonnees['variante']}"
    exif[XP_TITRE] = _utf16(titre)
    exif[XP_SUJET] = _utf16(str(metadonnees.get("prompt", "")))
    exif[XP_COMMENTAIRE] = _utf16(json.dumps(metadonnees, ensure_ascii=False, indent=1))
    exif[XP_MOTS_CLES] = _utf16(f"seed {metadonnees.get('seed', '')};{metadonnees.get('modele', '')}")
    exif[LOGICIEL] = "Visuels generator ComfyUI"
    return exif


def enregistrer_image(
    contenu: bytes,
    chemin: Path,
    largeur: int,
    hauteur: int,
    metadonnees: dict,
    format_sortie: str = "png",
    qualite: int = 95,
    recadrer_image: bool = True,
) -> None:
    """Enregistre l'image (PNG ou JPG) ; avec recadrer_image=False, elle garde sa taille d'origine."""
    image = Image.open(io.BytesIO(contenu))
    image.load()
    textes_comfyui = {k: v for k, v in image.info.items() if k in CHAMPS_COMFYUI and isinstance(v, str)}
    if recadrer_image:
        if image.mode not in ("RGB", "RGBA"):
            image = image.convert("RGBA" if "A" in image.getbands() else "RGB")
        image = recadrer(image, largeur, hauteur)

    chemin.parent.mkdir(parents=True, exist_ok=True)
    temporaire = chemin.with_name(chemin.name + ".tmp")
    if format_sortie.lower() == "png":
        infos = PngInfo()
        for cle, valeur in textes_comfyui.items():  # graphe ComfyUI, recopié tel quel
            infos.add_text(cle, valeur)
        infos.add_text(CHAMP_VISUELS, json.dumps(metadonnees, ensure_ascii=True))
        image.save(temporaire, "PNG", pnginfo=infos, exif=_exif(metadonnees), compress_level=6)
    else:
        if image.mode != "RGB":
            fond = Image.new("RGB", image.size, "white")
            rgba = image.convert("RGBA")
            fond.paste(rgba, mask=rgba.getchannel("A"))
            image = fond
        image.save(
            temporaire,
            "JPEG",
            quality=qualite,
            optimize=True,
            subsampling=0 if qualite >= 90 else 2,
            exif=_exif(metadonnees),
            comment=json.dumps(metadonnees, ensure_ascii=False).encode("utf-8"),
        )
    temporaire.replace(chemin)


def enregistrer_jpg(contenu: bytes, chemin: Path, largeur: int, hauteur: int, metadonnees: dict, **options) -> None:
    """Compatibilité : enregistrement en JPG."""
    enregistrer_image(contenu, chemin, largeur, hauteur, metadonnees, format_sortie="jpg", **options)


def lire_metadonnees(chemin: Path) -> dict:
    """Relit nos informations (champ « visuels » d'un PNG, commentaire d'un JPG)."""
    with Image.open(chemin) as image:
        brut = image.info.get(CHAMP_VISUELS) or image.info.get("comment", b"")
    if isinstance(brut, bytes):
        brut = brut.decode("utf-8", errors="replace")
    return json.loads(brut) if brut else {}


def graphe_comfyui(chemin: Path) -> dict:
    """Champs ComfyUI d'un PNG : {"prompt": {...}, "workflow": {...}} selon ce qui est présent."""
    with Image.open(chemin) as image:
        return {k: json.loads(v) for k, v in image.info.items() if k in CHAMPS_COMFYUI and isinstance(v, str)}
