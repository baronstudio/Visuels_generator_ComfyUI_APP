"""Chargement du workflow ComfyUI (format API) et injection des valeurs de chaque ligne."""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from pathlib import Path

CLASSES_SAMPLER = {"KSampler", "KSamplerAdvanced"}
CLASSES_SORTIE = {"SaveImage"}


class ErreurWorkflow(Exception):
    pass


@dataclass
class Noeuds:
    """Identifiants des nœuds que l'app modifie."""

    prompt: str
    latent: str
    sampler: str
    sortie: str
    champ_seed: str = "seed"


def charger(chemin: Path) -> dict:
    try:
        donnees = json.loads(chemin.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise ErreurWorkflow(f"workflow introuvable : {chemin}") from None
    except json.JSONDecodeError as e:
        raise ErreurWorkflow(f"workflow illisible ({chemin.name}) : {e}") from None
    if isinstance(donnees, dict) and "nodes" in donnees and "links" in donnees:
        raise ErreurWorkflow(
            f"{chemin.name} est au format « interface » de ComfyUI. "
            "Exporte-le avec le menu Workflow → Export (API)."
        )
    if not isinstance(donnees, dict) or not all(
        isinstance(n, dict) and "class_type" in n for n in donnees.values()
    ):
        raise ErreurWorkflow(f"{chemin.name} n'est pas un workflow ComfyUI au format API.")
    return donnees


def _lien(valeur) -> str | None:
    if isinstance(valeur, list) and len(valeur) == 2 and isinstance(valeur[0], str):
        return valeur[0]
    return None


def trouver_noeuds(wf: dict, forces: dict | None = None) -> Noeuds:
    """Repère automatiquement prompt, taille, seed et sortie ; `forces` permet d'imposer des ids."""
    forces = {k: str(v) for k, v in (forces or {}).items() if v}

    samplers = [i for i, n in wf.items() if n["class_type"] in CLASSES_SAMPLER]
    sampler = forces.get("sampler") or (samplers[0] if len(samplers) == 1 else None)
    if not sampler:
        raise ErreurWorkflow(
            f"{len(samplers)} KSampler trouvés : indique lequel utiliser dans config.json (noeuds.sampler)."
        )
    entrees = wf[sampler]["inputs"]

    prompt = forces.get("prompt") or _lien(entrees.get("positive"))
    if not prompt or "text" not in wf.get(prompt, {}).get("inputs", {}):
        raise ErreurWorkflow(
            "impossible de trouver le nœud du prompt (un CLIPTextEncode relié à « positive »). "
            "Indique son id dans config.json (noeuds.prompt)."
        )

    latent = forces.get("latent") or _lien(entrees.get("latent_image"))
    if not latent or not {"width", "height"} <= set(wf.get(latent, {}).get("inputs", {})):
        raise ErreurWorkflow(
            "impossible de trouver le nœud de taille d'image (Empty Latent Image). "
            "Indique son id dans config.json (noeuds.latent)."
        )

    sorties = [i for i, n in wf.items() if n["class_type"] in CLASSES_SORTIE]
    sortie = forces.get("sortie") or (sorties[0] if len(sorties) == 1 else None)
    if not sortie:
        raise ErreurWorkflow(
            f"{len(sorties)} nœuds Save Image trouvés : indique lequel garder dans config.json (noeuds.sortie)."
        )

    champ_seed = "noise_seed" if "noise_seed" in entrees else "seed"
    return Noeuds(prompt=prompt, latent=latent, sampler=sampler, sortie=sortie, champ_seed=champ_seed)


def preparer(
    wf: dict,
    noeuds: Noeuds,
    prompt: str,
    largeur: int,
    hauteur: int,
    seed: int,
    nom: str,
    reglages: dict | None = None,
) -> dict:
    """Copie du workflow avec le prompt, la taille, la graine et le nom de sortie de la ligne.

    `reglages` peut aussi fixer steps, cfg, sampler_name, scheduler et end_at_step. Avec
    end_at_step > 0, le KSampler devient un KSampler (Advanced) qui s'arrête à ce pas en
    gardant le bruit restant (image partiellement débruitée).
    """
    wf = copy.deepcopy(wf)
    reglages = reglages or {}
    wf[noeuds.prompt]["inputs"]["text"] = prompt
    latent = wf[noeuds.latent]["inputs"]
    latent["width"] = largeur
    latent["height"] = hauteur
    if "batch_size" in latent:
        latent["batch_size"] = 1
    entrees = wf[noeuds.sampler]["inputs"]
    entrees[noeuds.champ_seed] = seed
    for champ in ("steps", "cfg", "sampler_name", "scheduler"):
        if reglages.get(champ) not in (None, ""):
            entrees[champ] = reglages[champ]

    fin = int(reglages.get("end_at_step") or 0)
    if fin > 0 and wf[noeuds.sampler]["class_type"] == "KSamplerAdvanced":
        entrees.update(start_at_step=0, end_at_step=fin, return_with_leftover_noise="enable")
    elif fin > 0:
        avance = {
            "add_noise": "enable",
            "noise_seed": seed,
            "steps": entrees["steps"],
            "cfg": entrees["cfg"],
            "sampler_name": entrees["sampler_name"],
            "scheduler": entrees["scheduler"],
            "positive": entrees["positive"],
            "negative": entrees["negative"],
            "latent_image": entrees["latent_image"],
            "start_at_step": 0,
            "end_at_step": fin,
            "return_with_leftover_noise": "enable",
            "model": entrees["model"],
        }
        wf[noeuds.sampler] = {
            "inputs": avance,
            "class_type": "KSamplerAdvanced",
            "_meta": {"title": "KSampler (Advanced)"},
        }

    if "filename_prefix" in wf[noeuds.sortie]["inputs"]:
        wf[noeuds.sortie]["inputs"]["filename_prefix"] = nom
    return wf


def nom_modele(wf: dict) -> str:
    for noeud in wf.values():
        entrees = noeud.get("inputs", {})
        for champ in ("unet_name", "ckpt_name"):
            if isinstance(entrees.get(champ), str):
                return entrees[champ]
    return ""
