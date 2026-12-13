"""Ateliers : les workflows ComfyUI (format API) que l'app sait construire et piloter.

- texte_image  : le WF de config.json (Z-Image Turbo), avec un LoRA de style en option.
- edition_klein : édition d'une image d'entrée par une phrase, FLUX.2 [klein] 4B.
- edition_qwen  : édition d'une image d'entrée par une phrase, Qwen-Image-Edit-2511 (Lightning 4 pas).
- angles_qwen   : nouvel angle de caméra, Qwen-Image-Edit-2511 + LoRA Multiple-angles (prompts « <sks> … »).
- relight_qwen  : nouvel éclairage décrit par un prompt, Qwen-Image-Edit-2509 + LoRA Relight.
- inpaint_qwen  : modification d'une zone masquée (masque fourni ou détecté par SAM2), denoise réglable.

Modèles et réglages repris des workflows de l'utilisateur (dépôt ComfyUI_WF : Qwen_relight,
qwen_modelsheet_rotation, Image_Edit_Klein). Les noms de fichiers sont ceux de Comfy Cloud.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field

from . import workflow as wfm


@dataclass(frozen=True)
class Atelier:
    id: str
    moteur: str  # nom du moteur, pour la légende IA
    description: str  # pour Claude
    entree: bool = False  # image d'entrée requise
    masque: bool = False  # zone masquée requise
    reglages: dict = field(default_factory=dict)  # pas, CFG, sampler, scheduler imposés


ATELIERS: dict[str, Atelier] = {
    a.id: a
    for a in (
        Atelier(
            "texte_image",
            "Z-Image Turbo",
            "génération texte → image (le WF du projet), avec un LoRA de style en option et son poids",
        ),
        Atelier(
            "edition_klein",
            "FLUX.2 klein 4B",
            "édition d'une image d'entrée par une phrase, sans masque (FLUX.2 [klein] 4B) : changer un objet, l'éclairage, le style…",
            entree=True,
            reglages={"steps": 4, "cfg": 1.0, "sampler_name": "euler", "scheduler": "simple"},
        ),
        Atelier(
            "edition_qwen",
            "Qwen-Image-Edit-2511",
            "édition d'une image d'entrée par une phrase, sans masque (Qwen-Image-Edit-2511, 4 pas)",
            entree=True,
            reglages={"steps": 4, "cfg": 1.0, "sampler_name": "euler", "scheduler": "simple"},
        ),
        Atelier(
            "angles_qwen",
            "Qwen-Image-Edit-2511 Multiple-angles",
            "même sujet vu sous un autre angle de caméra, à partir d'une image d'entrée (workflow qwen_modelsheet_rotation ; prompts « <sks> front-right quarter view eye-level shot … »)",
            entree=True,
            reglages={"steps": 4, "cfg": 1.0, "sampler_name": "euler", "scheduler": "simple"},
        ),
        Atelier(
            "relight_qwen",
            "Qwen-Image-Edit-2509 Relight",
            "nouvel éclairage d'une image d'entrée décrit par un prompt (workflow Qwen_relight, mode prompt)",
            entree=True,
            reglages={"steps": 4, "cfg": 1.0, "sampler_name": "euler", "scheduler": "simple"},
        ),
        Atelier(
            "inpaint_qwen",
            "Qwen-Image-Edit-2511 inpainting",
            "modification d'une seule zone d'une image d'entrée, délimitée par un masque (fourni, ou détecté automatiquement d'après le nom anglais de l'objet), avec un denoise réglable",
            entree=True,
            masque=True,
            reglages={"steps": 4, "cfg": 1.0, "sampler_name": "euler", "scheduler": "simple"},
        ),
    )
}

# Modèles (noms Comfy Cloud).
KLEIN = {"unet": "flux-2-klein-4b-fp8.safetensors", "clip": "qwen_3_4b.safetensors", "clip_type": "flux2", "vae": "flux2-vae.safetensors"}
QWEN_CLIP = "qwen_2.5_vl_7b_fp8_scaled.safetensors"
QWEN_VAE = "qwen_image_vae.safetensors"
QWEN_2511 = "qwen_image_edit_2511_fp8mixed.safetensors"
QWEN_2511_LIGHTNING = "Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors"
QWEN_2509 = "qwen_image_edit_2509_fp8_e4m3fn.safetensors"
QWEN_2509_LIGHTNING = "Qwen-Image-Edit-2509-Lightning-4steps-V1.0-bf16.safetensors"
LORA_ANGLES = ("qwen-image-edit-2511-multiple-angles-lora.safetensors", 0.9)
LORA_RELIGHT = ("Qwen-Image-Edit-2509-Relight.safetensors", 1.0)
DECLENCHEUR_RELIGHT = "重新照明,"  # mot déclencheur du LoRA Relight (repris du WF Qwen_relight)

NOEUD_SORTIE = "sortie"
NOEUD_MASQUE = "sortie_masque"


@dataclass
class Demande:
    """Tout ce qu'il faut pour construire le workflow d'une image."""

    atelier: str
    prompt: str
    seed: int
    nom: str  # préfixe des fichiers côté cloud
    reglages: dict = field(default_factory=dict)  # steps, cfg, sampler_name, scheduler, end_at_step
    largeur: int = 1024  # texte_image seulement
    hauteur: int = 1024
    image: dict | str | None = None  # référence de l'image d'entrée (core/ASSET)
    masque: dict | str | None = None  # référence d'un masque fourni (blanc = zone à modifier)
    cible_masque: str = ""  # sinon : nom de l'objet à masquer, pour SAM2
    denoise: float = 1.0
    lora: str = ""
    lora_poids: float = 1.0
    legende: str = ""  # texte incrusté (légende IA) ; vide = aucune


class Graphe:
    """Petit constructeur de workflow au format API."""

    def __init__(self) -> None:
        self.noeuds: dict[str, dict] = {}
        self._n = 0

    def ajouter(self, classe: str, id_: str | None = None, **entrees) -> str:
        if id_ is None:
            self._n += 1
            id_ = str(self._n)
        self.noeuds[id_] = {"class_type": classe, "inputs": entrees}
        return id_


def _sortie(noeud: str, index: int = 0) -> list:
    return [noeud, index]


def _legende_et_sauvegarde(g: Graphe, image: list, d: Demande, style: dict) -> None:
    if d.legende:
        image = _sortie(g.ajouter("TextOverlay", images=image, text=d.legende, **style))
    g.ajouter("SaveImage", NOEUD_SORTIE, images=image, filename_prefix=d.nom)


def _style_legende(wf_base: dict | None) -> dict:
    """Taille, couleur et position de la légende, reprises du WF du projet."""
    style = {"font_size": 0.8, "color": "#ffffff", "position": "bottom", "align": "right", "outline": False}
    for noeud in (wf_base or {}).values():
        if noeud.get("class_type") == "TextOverlay":
            style.update({k: v for k, v in noeud["inputs"].items() if k in style})
            break
    return style


def _image_entree(g: Graphe, ref) -> list:
    charge = g.ajouter("LoadImage", image=ref)
    return _sortie(
        g.ajouter("ImageScaleToTotalPixels", image=_sortie(charge), upscale_method="lanczos", megapixels=1.0, resolution_steps=16)
    )


def _modele_qwen(g: Graphe, unet: str, loras: list[tuple[str, float]], shift: float = 3.1) -> list:
    modele = _sortie(g.ajouter("UNETLoader", unet_name=unet, weight_dtype="default"))
    for nom, poids in loras:
        modele = _sortie(g.ajouter("LoraLoaderModelOnly", model=modele, lora_name=nom, strength_model=poids))
    modele = _sortie(g.ajouter("ModelSamplingAuraFlow", model=modele, shift=shift))
    return _sortie(g.ajouter("CFGNorm", model=modele, strength=1.0))


def _edition_qwen(d: Demande, style: dict, unet: str, loras: list[tuple[str, float]], prefixe_prompt: str = "") -> dict:
    g = Graphe()
    r = {**ATELIERS[d.atelier].reglages, **{k: v for k, v in d.reglages.items() if k in ("steps", "cfg")}}
    modele = _modele_qwen(g, unet, loras)
    clip = _sortie(g.ajouter("CLIPLoader", clip_name=QWEN_CLIP, type="qwen_image", device="default"))
    vae = _sortie(g.ajouter("VAELoader", vae_name=QWEN_VAE))
    image = _image_entree(g, d.image)
    texte = f"{prefixe_prompt}\n\n{d.prompt}" if prefixe_prompt else d.prompt
    positif = _sortie(g.ajouter("TextEncodeQwenImageEditPlus", clip=clip, prompt=texte, vae=vae, image1=image))
    negatif = _sortie(g.ajouter("TextEncodeQwenImageEditPlus", clip=clip, prompt="", vae=vae, image1=image))
    latent = _sortie(g.ajouter("VAEEncode", pixels=image, vae=vae))

    masque = None
    if d.atelier == "inpaint_qwen":
        if d.masque is not None:  # masque fourni : image noir et blanc, blanc = zone à modifier
            taille = g.ajouter("GetImageSize", image=image)
            brut = g.ajouter("LoadImage", image=d.masque)
            ajuste = g.ajouter(
                "ImageScale", image=_sortie(brut), upscale_method="bilinear",
                width=_sortie(taille, 0), height=_sortie(taille, 1), crop="disabled",
            )
            masque = _sortie(g.ajouter("ImageToMask", image=_sortie(ajuste), channel="red"))
        else:  # masque détecté d'après un nom d'objet (GroundingDINO + SAM 2.1)
            # SAM3Segment échoue sur Comfy Cloud (modèle illisible) : SAM2Segment, testé, fonctionne.
            # Toutes les entrées sont données : ces nœuds exigent parfois des entrées déclarées facultatives.
            segment = g.ajouter(
                "SAM2Segment", image=image, prompt=d.cible_masque, sam2_model="sam2.1_hiera_large",
                dino_model="GroundingDINO_SwinT_OGC (694MB)", device="Auto", threshold=0.35, mask_blur=0,
                mask_offset=4, invert_output=False, background="Alpha", background_color="#222222",
            )
            masque = _sortie(segment, 1)
        masque = _sortie(g.ajouter("GrowMask", mask=masque, expand=8, tapered_corners=True))
        latent = _sortie(g.ajouter("SetLatentNoiseMask", samples=latent, mask=masque))

    echantillon = g.ajouter(
        "KSampler", model=modele, seed=d.seed, steps=r["steps"], cfg=r["cfg"],
        sampler_name=r["sampler_name"], scheduler=r["scheduler"], positive=positif, negative=negatif,
        latent_image=latent, denoise=d.denoise if d.atelier == "inpaint_qwen" else 1.0,
    )
    resultat = _sortie(g.ajouter("VAEDecode", samples=_sortie(echantillon), vae=vae))
    if masque is not None:
        # Hors masque, l'image d'entrée est gardée telle quelle.
        resultat = _sortie(g.ajouter(
            "ImageCompositeMasked", destination=image, source=resultat, x=0, y=0, resize_source=False, mask=masque,
        ))
        # Visualisation du masque : zone en rouge semi-transparent sur l'image d'entrée.
        taille = g.ajouter("GetImageSize", image=image)
        rouge = g.ajouter("EmptyImage", width=_sortie(taille, 0), height=_sortie(taille, 1), batch_size=1, color=0xE0301E)
        colore = g.ajouter("ImageCompositeMasked", destination=image, source=_sortie(rouge), x=0, y=0, resize_source=False, mask=masque)
        apercu = g.ajouter("ImageBlend", image1=image, image2=_sortie(colore), blend_factor=0.55, blend_mode="normal")
        g.ajouter("SaveImage", NOEUD_MASQUE, images=_sortie(apercu), filename_prefix=f"{d.nom}_masque")
    _legende_et_sauvegarde(g, resultat, d, style)
    return g.noeuds


def _edition_klein(d: Demande, style: dict) -> dict:
    g = Graphe()
    r = {**ATELIERS[d.atelier].reglages, **{k: v for k, v in d.reglages.items() if k in ("steps", "cfg")}}
    modele = _sortie(g.ajouter("UNETLoader", unet_name=KLEIN["unet"], weight_dtype="default"))
    clip = _sortie(g.ajouter("CLIPLoader", clip_name=KLEIN["clip"], type=KLEIN["clip_type"], device="default"))
    vae = _sortie(g.ajouter("VAELoader", vae_name=KLEIN["vae"]))
    image = _image_entree(g, d.image)
    taille = g.ajouter("GetImageSize", image=image)
    positif = g.ajouter("CLIPTextEncode", text=d.prompt, clip=clip)
    negatif = g.ajouter("ConditioningZeroOut", conditioning=_sortie(positif))
    reference = _sortie(g.ajouter("VAEEncode", pixels=image, vae=vae))
    guide = g.ajouter(
        "CFGGuider", model=modele, cfg=r["cfg"],
        positive=_sortie(g.ajouter("ReferenceLatent", conditioning=_sortie(positif), latent=reference)),
        negative=_sortie(g.ajouter("ReferenceLatent", conditioning=_sortie(negatif), latent=reference)),
    )
    vide = g.ajouter("EmptyFlux2LatentImage", width=_sortie(taille, 0), height=_sortie(taille, 1), batch_size=1)
    sigmas = g.ajouter("Flux2Scheduler", steps=r["steps"], width=_sortie(taille, 0), height=_sortie(taille, 1))
    echantillon = g.ajouter(
        "SamplerCustomAdvanced",
        noise=_sortie(g.ajouter("RandomNoise", noise_seed=d.seed)),
        guider=_sortie(guide),
        sampler=_sortie(g.ajouter("KSamplerSelect", sampler_name=r["sampler_name"])),
        sigmas=_sortie(sigmas),
        latent_image=_sortie(vide),
    )
    resultat = _sortie(g.ajouter("VAEDecode", samples=_sortie(echantillon), vae=vae))
    _legende_et_sauvegarde(g, resultat, d, style)
    return g.noeuds


def inserer_lora(wf: dict, lora: str, poids: float, id_: str = "lora_style") -> dict:
    """Insère un LoraLoaderModelOnly juste après le chargeur de modèle (UNETLoader) du WF."""
    unet = next((i for i, n in wf.items() if n.get("class_type") == "UNETLoader"), None)
    if unet is None:
        raise wfm.ErreurWorkflow("pas de UNETLoader dans le workflow : impossible d'ajouter un LoRA")
    for noeud in wf.values():
        for cle, valeur in noeud.get("inputs", {}).items():
            if valeur == [unet, 0]:
                noeud["inputs"][cle] = [id_, 0]
    wf[id_] = {
        "class_type": "LoraLoaderModelOnly",
        "inputs": {"model": [unet, 0], "lora_name": lora, "strength_model": poids},
        "_meta": {"title": "LoRA de style"},
    }
    return wf


def construire(d: Demande, wf_base: dict, noeuds_base) -> tuple[dict, dict[str, str]]:
    """Renvoie (workflow API, {id du nœud SaveImage: suffixe du fichier})."""
    if d.atelier not in ATELIERS:
        raise wfm.ErreurWorkflow(f"atelier inconnu : {d.atelier}")
    style = _style_legende(wf_base)
    if d.atelier == "texte_image":
        wf = wfm.preparer(wf_base, noeuds_base, d.prompt, d.largeur, d.hauteur, d.seed, d.nom, d.reglages)
        if d.lora and d.lora_poids:
            wf = inserer_lora(wf, d.lora, d.lora_poids)
        return wf, {noeuds_base.sortie: ""}
    if d.atelier == "edition_klein":
        return _edition_klein(d, style), {NOEUD_SORTIE: ""}
    if d.atelier == "edition_qwen":
        return _edition_qwen(d, style, QWEN_2511, [(QWEN_2511_LIGHTNING, 1.0)]), {NOEUD_SORTIE: ""}
    if d.atelier == "angles_qwen":
        return _edition_qwen(d, style, QWEN_2511, [(QWEN_2511_LIGHTNING, 1.0), LORA_ANGLES]), {NOEUD_SORTIE: ""}
    if d.atelier == "relight_qwen":
        wf = _edition_qwen(d, style, QWEN_2509, [LORA_RELIGHT, (QWEN_2509_LIGHTNING, 1.0)], prefixe_prompt=DECLENCHEUR_RELIGHT)
        return wf, {NOEUD_SORTIE: ""}
    wf = _edition_qwen(d, style, QWEN_2511, [(QWEN_2511_LIGHTNING, 1.0)])
    return wf, {NOEUD_SORTIE: "", NOEUD_MASQUE: "masque"}


def legende(modele_texte: str, moteur: str, wf_base: dict | None) -> str:
    """Légende IA de l'atelier : celle du WF du projet, avec le nom du moteur remplacé."""
    for noeud in (wf_base or {}).values():
        if noeud.get("class_type") == "TextOverlay":
            texte = str(noeud["inputs"].get("text", ""))
            if modele_texte and modele_texte in texte:
                return texte.replace(modele_texte, moteur)
            return texte
    return ""


def copie(wf: dict) -> dict:
    return copy.deepcopy(wf)
