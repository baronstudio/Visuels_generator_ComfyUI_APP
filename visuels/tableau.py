"""Lecture du tableau de production (texte mis en forme) et calcul des noms de fichiers.

Le tableau est une liste « Slide | Image attendue », copiée depuis un document.
On accepte plusieurs mises en forme :
  - une cellule par ligne, les colonnes séparées par une ligne contenant une tabulation ;
  - une ligne par image, colonnes séparées par des tabulations ;
  - un tableau Markdown (| 1 | Illustration · 16:9 · ... |).

Chaque cellule qui ne contient qu'un nombre ouvre une nouvelle ligne (= numéro de slide) ;
le texte qui suit est la description de l'image attendue.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

RE_NOMBRE = re.compile(r"^\d{1,4}$")
RE_RATIO = re.compile(r"^(\d+(?:[.,]\d+)?)\s*[:x×/]\s*(\d+(?:[.,]\d+)?)$", re.IGNORECASE)
RE_SOURCE = re.compile(r"^sources?\s*:\s*(.*)$", re.IGNORECASE)
RE_PROMPT = re.compile(r"^prompt\s*:\s*(.*)$", re.IGNORECASE)
RE_SEPARATEUR_MD = re.compile(r"^:?-{2,}:?$")
SEPARATEURS_PARTIES = re.compile(r"\s+[·•]\s+")


@dataclass
class Ligne:
    """Une image attendue dans le tableau."""

    slide: int
    texte: str  # texte brut de la cellule « Image attendue »
    numero_ligne: int  # position dans le tableau (1 = première image)
    type: str = ""
    ratio_texte: str = ""
    ratio: tuple[float, float] = (1.0, 1.0)
    description: str = ""
    prompt: str = ""  # partie « prompt : » ; si absente, la description est envoyée
    source: str = ""
    nature: str = ""  # colonne « Type » du .docx : Génération IA, Capture…
    reglages: str = ""  # colonne « Réglages et assemblage » du .docx (texte libre)
    rang_dans_slide: int = 1  # 1, 2, 3… si plusieurs images vont sur la même slide
    images_dans_slide: int = 1
    ignoree: bool = False
    raison_ignoree: str = ""
    avertissements: list[str] = field(default_factory=list)


def lire_fichier(chemin: Path) -> str:
    """Lit le tableau en UTF-8 (avec ou sans BOM), sinon en Windows-1252."""
    brut = chemin.read_bytes()
    for encodage in ("utf-8-sig", "cp1252"):
        try:
            return brut.decode(encodage)
        except UnicodeDecodeError:
            continue
    return brut.decode("utf-8", errors="replace")


def _cellules(texte: str) -> list[str]:
    cellules: list[str] = []
    for ligne in texte.splitlines():
        brut = ligne.strip()
        if not brut:
            continue
        if brut.startswith("|"):
            morceaux = [m.strip() for m in brut.strip("|").split("|")]
            if all(RE_SEPARATEUR_MD.match(m) or not m for m in morceaux):
                continue  # ligne |---|---| d'un tableau Markdown
        else:
            morceaux = [m.strip() for m in ligne.split("\t")]
        cellules.extend(m for m in morceaux if m)
    return cellules


def _analyser_texte(ligne: Ligne, ratio_par_defaut: str) -> None:
    parties = [p.strip() for p in SEPARATEURS_PARTIES.split(ligne.texte) if p.strip()]
    avant_ratio: list[str] = []
    apres_ratio: list[str] = []
    ratio_trouve = None
    prompt: list[str] | None = None  # tout ce qui suit « prompt : », jusqu'à « source : »
    for partie in parties:
        m_source = RE_SOURCE.match(partie)
        if m_source:
            ligne.source = m_source.group(1).strip()
            if prompt is not None:
                ligne.prompt = " · ".join(prompt).strip()
                prompt = None
            continue
        m_prompt = RE_PROMPT.match(partie)
        if m_prompt:
            prompt = [m_prompt.group(1).strip()]
            continue
        if RE_RATIO.match(partie) and ratio_trouve is None:
            ratio_trouve = partie
            continue
        if prompt is not None:
            prompt.append(partie)
            continue
        (apres_ratio if ratio_trouve else avant_ratio).append(partie)
    if prompt is not None:
        ligne.prompt = " · ".join(prompt).strip()

    if ratio_trouve:
        ligne.type = " · ".join(avant_ratio)
        description = apres_ratio
    elif len(avant_ratio) >= 2 and len(avant_ratio[0].split()) <= 4:
        ligne.type = avant_ratio[0]
        description = avant_ratio[1:]
    else:
        description = avant_ratio
    ligne.description = ", ".join(description).strip()
    if not ligne.description:
        ligne.description = ligne.type
        if not ligne.prompt:
            ligne.avertissements.append("pas de description : le type sert de prompt")

    if ratio_trouve:
        ligne.ratio_texte = ratio_trouve
    else:
        ligne.ratio_texte = ratio_par_defaut
        ligne.avertissements.append(f"pas de ratio : {ratio_par_defaut} par défaut")
    ligne.ratio = lire_ratio(ligne.ratio_texte)


def lire_ratio(texte: str) -> tuple[float, float]:
    m = RE_RATIO.match(texte.strip())
    if not m:
        raise ValueError(f"ratio illisible : {texte!r} (attendu par exemple 16:9)")
    largeur, hauteur = (float(v.replace(",", ".")) for v in m.groups())
    if largeur <= 0 or hauteur <= 0:
        raise ValueError(f"ratio invalide : {texte!r}")
    return largeur, hauteur


def _sans_accents(texte: str) -> str:
    decompose = unicodedata.normalize("NFKD", texte)
    return "".join(c for c in decompose if not unicodedata.combining(c)).lower()


def analyser_tableau(
    texte: str,
    ratio_par_defaut: str = "1:1",
    sources_a_ignorer: list[str] | None = None,
) -> list[Ligne]:
    """Transforme le texte du tableau en lignes prêtes à générer."""
    lignes: list[Ligne] = []
    courante: Ligne | None = None
    morceaux: list[str] = []

    def fermer() -> None:
        if courante is not None:
            courante.texte = " ".join(morceaux).strip()
            lignes.append(courante)

    for cellule in _cellules(texte):
        if RE_NOMBRE.match(cellule):
            fermer()
            courante = Ligne(slide=int(cellule), texte="", numero_ligne=len(lignes) + 1)
            morceaux = []
        elif courante is not None:
            morceaux.append(cellule)
        # sinon : en-tête du tableau (« Slide », « Image attendue »), ignoré
    fermer()

    lignes = [l for l in lignes if l.texte]  # un numéro seul n'est pas une image
    for i, ligne in enumerate(lignes, start=1):
        ligne.numero_ligne = i
        _analyser_texte(ligne, ratio_par_defaut)
    return finaliser(lignes, sources_a_ignorer)


def finaliser(lignes: list[Ligne], sources_a_ignorer: list[str] | None = None) -> list[Ligne]:
    """Numérote les images d'une même slide et marque les lignes à ignorer."""
    # Numérotation des images d'une même slide, dans l'ordre du tableau.
    par_slide: dict[int, list[Ligne]] = {}
    for ligne in lignes:
        par_slide.setdefault(ligne.slide, []).append(ligne)
    for groupe in par_slide.values():
        for rang, ligne in enumerate(groupe, start=1):
            ligne.rang_dans_slide = rang
            ligne.images_dans_slide = len(groupe)

    motifs = [_sans_accents(m) for m in (sources_a_ignorer or []) if m]
    for ligne in lignes:
        source = _sans_accents(ligne.source)
        for motif in motifs:
            if motif in source and not ligne.ignoree:
                ligne.ignoree = True
                ligne.raison_ignoree = f"source : {ligne.source}"
                break
    return lignes


def nom_de_base(ligne: Ligne, prefixe: str, chiffres_slide: int) -> str:
    """slide_04, ou slide_01_2 si plusieurs images vont sur la slide 1."""
    nom = f"{prefixe}{ligne.slide:0{chiffres_slide}d}"
    if ligne.images_dans_slide > 1:
        nom += f"_{ligne.rang_dans_slide}"
    return nom


def chemin_libre(dossier: Path, base: str, extension: str = ".jpg") -> Path:
    """Renvoie slide_04.jpg, ou slide_04_v2.jpg, _v3… si le fichier existe déjà."""
    candidat = dossier / f"{base}{extension}"
    version = 2
    while candidat.exists():
        candidat = dossier / f"{base}_v{version}{extension}"
        version += 1
    return candidat


def tailles(
    ratio: tuple[float, float],
    cote_finale: int,
    megapixels_max: float,
    multiple: int = 16,
    cote_min: int = 256,
) -> tuple[tuple[int, int], tuple[int, int]]:
    """Taille finale (grand côté = cote_finale) et taille de génération.

    La génération garde le même ratio mais reste sous megapixels_max ; ses côtés sont
    des multiples de `multiple`. L'image est ensuite agrandie et recadrée à la taille finale.
    """
    rl, rh = ratio
    if rl >= rh:
        finale = (cote_finale, max(1, round(cote_finale * rh / rl)))
    else:
        finale = (max(1, round(cote_finale * rl / rh)), cote_finale)
    largeur, hauteur = finale
    echelle = min(1.0, math.sqrt(megapixels_max * 1_000_000 / (largeur * hauteur)))

    def arrondir(v: float) -> int:
        return max(cote_min, int(round(v / multiple)) * multiple)

    generation = (arrondir(largeur * echelle), arrondir(hauteur * echelle))
    return finale, generation
