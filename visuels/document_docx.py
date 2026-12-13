"""Lecture d'une liste d'images au format Word (.docx).

Structure attendue : des paragraphes d'introduction (sujet commun, réglages par défaut…)
puis un tableau dont l'en-tête contient au moins « Slide » et « Prompt ». Colonnes reconnues
(dans n'importe quel ordre) : N°, Slide · format, Type, Image attendue, Prompt, Réglages.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from docx import Document

from .tableau import RE_RATIO, Ligne, finaliser, lire_ratio

RE_SLIDE = re.compile(r"slide\s*(\d+)", re.IGNORECASE)
SEPARATEURS = re.compile(r"\s*[·•|]\s*")

COLONNES = {
    "numero": ("n°", "no", "num", "#"),
    "slide": ("slide",),
    "nature": ("type",),
    "description": ("image attendue", "image", "description"),
    "prompt": ("prompt",),
    "reglages": ("reglages", "assemblage", "parametres"),
}


def _simple(texte: str) -> str:
    decompose = unicodedata.normalize("NFKD", texte)
    return "".join(c for c in decompose if not unicodedata.combining(c)).lower().strip()


def _texte(cellule) -> str:
    return " ".join(morceau.strip() for morceau in cellule.text.splitlines() if morceau.strip())


def _colonnes(entete: list[str]) -> dict[str, int]:
    trouvees: dict[str, int] = {}
    for index, titre in enumerate(entete):
        titre = _simple(titre)
        for cle, motifs in COLONNES.items():
            if cle in trouvees:
                continue
            if any(titre == m or titre.startswith(m) for m in motifs):
                trouvees[cle] = index
                break
    return trouvees


def _sans_prompt(texte: str) -> bool:
    simple = _simple(texte)
    return not simple or simple.strip("—–- ") == "" or simple.startswith(("—", "–", "-")) or "pas de prompt" in simple


def lire_docx(
    chemin: Path,
    ratio_par_defaut: str = "1:1",
    sources_a_ignorer: list[str] | None = None,
) -> tuple[str, list[Ligne]]:
    """Renvoie (texte d'introduction, lignes du tableau)."""
    document = Document(str(chemin))
    intro = "\n".join(p.text.strip() for p in document.paragraphs if p.text.strip())

    tableau = colonnes = None
    for candidat in document.tables:
        if not candidat.rows:
            continue
        cols = _colonnes([_texte(c) for c in candidat.rows[0].cells])
        if "slide" in cols and "prompt" in cols:
            tableau, colonnes = candidat, cols
            break
    if tableau is None:
        raise ValueError(
            f"{chemin.name} : aucun tableau avec des colonnes « Slide » et « Prompt » n'a été trouvé."
        )

    lignes: list[Ligne] = []
    entete = [_simple(_texte(c)) for c in tableau.rows[0].cells]
    for rang in tableau.rows[1:]:
        cellules = [_texte(c) for c in rang.cells]
        if [_simple(c) for c in cellules] == entete:
            continue  # en-tête répété (tableau sur plusieurs pages)

        def lire(cle: str) -> str:
            index = colonnes.get(cle)
            return cellules[index] if index is not None and index < len(cellules) else ""

        slide_format = lire("slide")
        m_slide = RE_SLIDE.search(slide_format)
        if not m_slide:
            continue  # ligne vide ou de légende
        ligne = Ligne(slide=int(m_slide.group(1)), texte=slide_format, numero_ligne=len(lignes) + 1)
        ligne.numero = lire("numero")
        ligne.nature = lire("nature")
        ligne.description = lire("description")
        ligne.reglages = lire("reglages")

        parties = [p for p in SEPARATEURS.split(slide_format) if p and not RE_SLIDE.fullmatch(p)]
        ratio = next((p for p in parties if RE_RATIO.match(p)), "")
        ligne.type = " · ".join(p for p in parties if p != ratio and not RE_SLIDE.match(p))
        if ratio:
            ligne.ratio_texte = ratio
        else:
            ligne.ratio_texte = ratio_par_defaut
            ligne.avertissements.append(f"pas de ratio : {ratio_par_defaut} par défaut")
        ligne.ratio = lire_ratio(ligne.ratio_texte)

        prompt = lire("prompt")
        if _sans_prompt(prompt):
            ligne.ignoree = True
            ligne.raison_ignoree = f"{ligne.nature or 'capture'} : pas de prompt"
        else:
            ligne.prompt = prompt
        lignes.append(ligne)

    if not lignes:
        raise ValueError(f"{chemin.name} : le tableau ne contient aucune ligne « Slide N ».")
    return intro, finaliser(lignes, sources_a_ignorer)
