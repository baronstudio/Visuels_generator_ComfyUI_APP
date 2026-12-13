"""Interprétation de la liste d'images par Claude (API Anthropic).

Claude lit l'introduction du document (réglages par défaut) et chaque ligne à générer, et
renvoie la liste des variantes à produire : pour chacune, l'atelier à utiliser (texte → image,
édition, angles, relight, inpainting), l'image d'entrée, la zone à masquer, le LoRA, et tous
les réglages explicites. Ce qu'aucun atelier ne sait faire est marqué non réalisable.
Le résultat est mis en cache : relancer le même document ne rappelle pas Claude.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import anthropic

from .ateliers import ATELIERS
from .tableau import Ligne

MODELE = "claude-opus-5-5"
VERSION_CONSIGNES = "5"

SAMPLERS = [
    "euler", "euler_ancestral", "heun", "heunpp2", "dpm_2", "dpm_2_ancestral", "lms", "dpm_fast",
    "dpm_adaptive", "dpmpp_2s_ancestral", "dpmpp_sde", "dpmpp_2m", "dpmpp_2m_sde", "dpmpp_3m_sde",
    "ddpm", "lcm", "ipndm", "deis", "ddim", "uni_pc", "uni_pc_bh2", "res_multistep",
    "res_multistep_ancestral", "er_sde", "seeds_2", "seeds_3", "sa_solver", "gradient_estimation",
]
SCHEDULERS = ["simple", "normal", "karras", "exponential", "sgm_uniform", "beta", "ddim_uniform", "linear_quadratic", "kl_optimal"]

_REGLAGES = {
    "seed": {"type": "integer", "description": "graine (0 ou plus)"},
    "steps": {"type": "integer", "description": "nombre de pas total"},
    "cfg": {"type": "number"},
    "sampler_name": {"type": "string", "enum": SAMPLERS},
    "scheduler": {"type": "string", "enum": SCHEDULERS},
    "width": {"type": "integer", "description": "largeur de génération en pixels (texte → image)"},
    "height": {"type": "integer", "description": "hauteur de génération en pixels (texte → image)"},
    "end_at_step": {
        "type": "integer",
        "description": "arrêt du débruitage à ce pas (KSampler Advanced, bruit restant conservé) ; 0 = image complète",
    },
}


def schema(loras: list[str]) -> dict:
    variante = {
        "type": "object",
        "properties": {
            "etiquette": {
                "type": "string",
                "description": "suffixe court du nom de fichier, ex. graine-1, poids-0.5, nuit, profil ; vide s'il n'y a qu'une variante",
            },
            "atelier": {"type": "string", "enum": list(ATELIERS)},
            "prompt": {
                "type": "string",
                "description": "prompt exact de cette variante quand la cellule Prompt en contient plusieurs ; vide = le prompt de la ligne",
            },
            "image_entree": {
                "type": "string",
                "description": "nom du fichier de l'image d'entrée tel qu'écrit dans le document (ex. slide_01.jpg) ; vide pour texte → image",
            },
            "cible_masque": {
                "type": "string",
                "description": "inpainting : nom anglais simple de l'objet entier à masquer (ex. rock, lantern, sky) ; sinon vide",
            },
            "denoise": {"type": "number", "description": "inpainting : force de modification (0 à 1) ; 1 sinon"},
            "lora": {"type": "string", "enum": ["", *loras], "description": "LoRA de style (texte → image seulement) ; vide = aucun"},
            "lora_poids": {"type": "number", "description": "poids du LoRA ; 0 = sans effet"},
            "realisable": {"type": "boolean", "description": "true seulement si un atelier peut produire cette image tel que demandé"},
            "raison": {"type": "string", "description": "si realisable = false : pourquoi, court, en français ; sinon vide"},
            **_REGLAGES,
        },
        "required": [
            "etiquette", "atelier", "prompt", "image_entree", "cible_masque", "denoise", "lora", "lora_poids",
            "realisable", "raison", *_REGLAGES,
        ],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {
            "defauts": {
                "type": "object",
                "properties": {k: v for k, v in _REGLAGES.items() if k != "end_at_step"},
                "required": [k for k in _REGLAGES if k != "end_at_step"],
                "additionalProperties": False,
            },
            "lignes": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "numero": {"type": "integer", "description": "numéro de ligne fourni"},
                        "variantes": {"type": "array", "items": variante},
                        "a_faire_a_la_main": {
                            "type": "string",
                            "description": "ce que l'app ne fait pas : assemblage, légendes, annotations, capture… (court, en français)",
                        },
                    },
                    "required": ["numero", "variantes", "a_faire_a_la_main"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["defauts", "lignes"],
        "additionalProperties": False,
    }


def consignes(loras: list[str]) -> str:
    ateliers = "\n".join(f"- {a.id} : {a.description}" for a in ATELIERS.values())
    liste_loras = "\n".join(f"- {nom}" for nom in loras) or "(aucun)"
    return f"""Tu prépares des générations d'images ComfyUI pour un support de cours. On te donne l'introduction d'un
document de production (sujet commun, réglages par défaut), le workflow texte → image du projet et ses réglages,
et les lignes à générer, chacune avec son prompt et sa colonne « Réglages et assemblage » en texte libre.

Ateliers disponibles (un par variante) :
{ateliers}

LoRA de style utilisables avec texte_image (aucun autre) :
{liste_loras}

Ta tâche : pour chaque ligne, lister les images individuelles à générer (les « variantes »), avec pour chacune
l'atelier et TOUS les réglages explicites. L'app génère chaque variante séparément ; elle ne fait ni assemblage,
ni planche, ni légende, ni annotation, ni capture d'écran : ces étapes vont dans « a_faire_a_la_main ».

Règles :
- « defauts » : réglages par défaut du document pour texte → image (graine, taille, CFG, pas…). Ce que le
  document ne précise pas reprend la valeur du workflow enregistré, sauf la graine : sans mention dans le document,
  garde celle du workflow. « Pas recommandés » ou « réglages du modèle de départ officiel » = ceux du workflow.
- Choix de l'atelier : texte_image pour une image créée à partir du seul prompt ; un atelier d'édition dès que la
  ligne part d'une image existante (« Entrée : slide_01.jpg », « la même image », « sa version éditée »…).
  Respecte le modèle ou le workflow nommé dans la ligne : FLUX.2 [klein] → edition_klein ; Qwen_relight ou un
  rééclairage → relight_qwen ; qwen_modelsheet_rotation ou des angles de caméra → angles_qwen ; un masque, une zone
  masquée ou un denoise sur une image → inpaint_qwen ; Qwen-Image-Edit sans précision → edition_qwen. Quand la
  ligne laisse le choix (« A ou B »), prends le premier.
- image_entree : le nom de fichier écrit dans la ligne ou dans l'introduction (ex. slide_01.jpg). Si la ligne parle
  de l'image d'origine sans la nommer, reprends celle que l'introduction désigne comme sujet commun.
- Avant / après : quand la ligne dit que l'image d'origine d'un diptyque existe déjà (ex. « jour = slide_01 »),
  ne la génère pas (mentionne-la dans « a_faire_a_la_main »). En revanche, chaque prompt écrit dans la cellule
  Prompt donne une variante, y compris une vue de face d'une série d'angles.
- Inpainting : cible_masque = UN nom anglais simple et concret de l'objet visible à masquer (ex. « rock » pour un
  piédestal de pierre, « lantern », « sky ») : le détecteur trouve des objets entiers, pas des parties (une flamme
  dans une lanterne, une poignée…). denoise = la valeur demandée (1 par défaut) ; une variante par valeur.
- LoRA : choisis dans la liste celui qui correspond le mieux au style demandé ; « sans LoRA » ou poids 0 →
  lora vide et lora_poids 0. Une grille de poids = une variante par poids, même LoRA.
- Relight : écris dans « prompt » la seule description de la lumière (l'app ajoute le mot déclencheur du LoRA).
- Une variante par image distincte à générer : « graines 1 à 9 » = 9 variantes (seed 1…9) ; « steps 1, 2, 4, 8 »
  = 4 variantes ; une grille 3 × 3 où chaque ligne fait varier un paramètre = 9 variantes, chacune ne changeant
  QUE son paramètre (les autres restent aux valeurs par défaut).
- Arrêt du débruitage à certains pas (end_at_step) : une variante par pas d'arrêt (texte_image). Ailleurs 0.
- Deux lancements identiques demandés (par ex. pour montrer le cache) : deux variantes identiques.
- Une ligne sans variation (une seule image) : une seule variante, étiquette vide.
- Résolution « L × H » demandée : width = L, height = H. Sinon la taille par défaut.
- Plusieurs prompts dans la cellule (séparés par « / », une liste…) : une variante par prompt, avec ce prompt
  exact dans « prompt ». Sinon « prompt » reste vide.
- Étiquettes : courtes, en minuscules, sans espaces ni accents, uniques dans la ligne.
- realisable = false, avec la raison, quand aucun atelier ne peut produire l'image (upscale, vidéo, image d'entrée
  qui n'existe pas encore, reprise pure d'images d'une autre ligne…). Liste quand même ces variantes.
- Ne fabrique jamais de variantes qui ne différeraient que par leur étiquette.
- N'invente pas de variantes que le texte ne demande pas. Garde le numéro de ligne fourni.
"""


class ErreurInterpretation(Exception):
    pass


@dataclass
class Variante:
    etiquette: str
    reglages: dict
    prompt: str = ""  # vide : le prompt de la ligne
    realisable: bool = True
    raison: str = ""
    atelier: str = "texte_image"
    image_entree: str = ""
    cible_masque: str = ""
    denoise: float = 1.0
    lora: str = ""
    lora_poids: float = 0.0


@dataclass
class Interpretation:
    defauts: dict
    variantes: dict[int, list[Variante]] = field(default_factory=dict)
    a_faire: dict[int, str] = field(default_factory=dict)
    depuis_cache: bool = False


def reglages_du_workflow(wf: dict, noeuds) -> dict:
    sampler = wf[noeuds.sampler]["inputs"]
    latent = wf[noeuds.latent]["inputs"]
    return {
        "seed": sampler.get(noeuds.champ_seed),
        "steps": sampler.get("steps"),
        "cfg": sampler.get("cfg"),
        "sampler_name": sampler.get("sampler_name"),
        "scheduler": sampler.get("scheduler"),
        "width": latent.get("width"),
        "height": latent.get("height"),
    }


def _slug(texte: str) -> str:
    texte = unicodedata.normalize("NFKD", texte)
    texte = "".join(c for c in texte if not unicodedata.combining(c)).lower()
    texte = re.sub(r"[×*]", "x", texte)
    texte = re.sub(r"[^a-z0-9.x-]+", "-", texte).strip("-.")
    return texte[:40]


def _arrondir(valeur: int, minimum: int = 256, maximum: int = 2048) -> int:
    return max(minimum, min(maximum, int(round(valeur / 16)) * 16))


def _nombre(valeur, defaut: float, minimum: float, maximum: float) -> float:
    try:
        valeur = float(valeur)
    except (TypeError, ValueError):
        return defaut
    return valeur if minimum <= valeur <= maximum else defaut


def _valider(brut: dict, base: dict) -> dict:
    """Bornes raisonnables ; les valeurs aberrantes reprennent la valeur de base."""
    r = {}
    r["seed"] = int(brut.get("seed", base["seed"]))
    if r["seed"] < 0:
        r["seed"] = int(base["seed"])
    r["steps"] = int(brut.get("steps", base["steps"]))
    if not 1 <= r["steps"] <= 150:
        r["steps"] = int(base["steps"])
    r["cfg"] = _nombre(brut.get("cfg", base["cfg"]), float(base["cfg"]), 0, 30)
    r["sampler_name"] = brut.get("sampler_name") if brut.get("sampler_name") in SAMPLERS else base["sampler_name"]
    r["scheduler"] = brut.get("scheduler") if brut.get("scheduler") in SCHEDULERS else base["scheduler"]
    r["width"] = _arrondir(int(brut.get("width", base["width"])))
    r["height"] = _arrondir(int(brut.get("height", base["height"])))
    fin = int(brut.get("end_at_step", 0) or 0)
    r["end_at_step"] = fin if 0 < fin < r["steps"] else 0
    return r


def _contenu(intro: str, base: dict, lignes: list[Ligne], modele: str = "") -> str:
    donnees = [
        {
            "numero": l.numero_ligne,
            "slide": l.slide,
            "format": l.ratio_texte,
            "type": l.nature or l.type,
            "image_attendue": l.description,
            "prompt": l.prompt,
            "reglages_et_assemblage": l.reglages,
        }
        for l in lignes
    ]
    return (
        "## Introduction du document\n" + (intro.strip() or "(aucune)") + "\n\n"
        "## Workflow texte → image du projet\n"
        + f"Modèle {modele or 'inconnu'}. Réglages : "
        + json.dumps(base, ensure_ascii=False) + "\n\n"
        "## Lignes à générer\n" + json.dumps(donnees, ensure_ascii=False, indent=1)
    )


def cle_cache(intro: str, base: dict, lignes: list[Ligne], modele: str = "", loras: list[str] | None = None) -> str:
    empreinte = json.dumps(
        [MODELE, VERSION_CONSIGNES, consignes(loras or []), _contenu(intro, base, lignes, modele)], ensure_ascii=False
    )
    return hashlib.sha256(empreinte.encode("utf-8")).hexdigest()[:24]


def _appeler_claude(contenu: str, loras: list[str], client: anthropic.Anthropic | None = None) -> dict:
    client = client or anthropic.Anthropic()
    try:
        # En flux : la réponse peut être longue (beaucoup de variantes).
        with client.beta.messages.stream(
            model=MODELE,
            max_tokens=32000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": schema(loras)}},
            system=consignes(loras),
            messages=[{"role": "user", "content": contenu}],
        ) as flux:
            reponse = flux.get_final_message()
    except anthropic.AuthenticationError:
        raise ErreurInterpretation(
            "clé Anthropic refusée : vérifie ANTHROPIC_API_KEY dans le fichier .env"
        ) from None
    except anthropic.PermissionDeniedError as e:
        raise ErreurInterpretation(f"accès refusé par l'API Anthropic : {e.message}") from None
    except anthropic.RateLimitError:
        raise ErreurInterpretation("API Anthropic saturée (limite de débit), réessaie dans un moment") from None
    except anthropic.APIStatusError as e:
        raise ErreurInterpretation(f"API Anthropic, erreur {e.status_code} : {e.message}") from None
    except anthropic.APIConnectionError:
        raise ErreurInterpretation("API Anthropic injoignable (connexion réseau)") from None
    except anthropic.AnthropicError as e:
        raise ErreurInterpretation(
            f"API Anthropic indisponible : {e}. Ajoute ta clé dans .env (ANTHROPIC_API_KEY=) "
            "ou lance avec --sans-claude."
        ) from None

    if reponse.stop_reason == "refusal":
        raise ErreurInterpretation("Claude a refusé d'interpréter le document")
    if reponse.stop_reason == "max_tokens":
        raise ErreurInterpretation("réponse de Claude tronquée (document trop long)")
    texte = next((b.text for b in reponse.content if b.type == "text"), "")
    try:
        return json.loads(texte)
    except json.JSONDecodeError:
        raise ErreurInterpretation("réponse de Claude illisible") from None


def interpreter(
    intro: str,
    lignes: list[Ligne],
    base: dict,
    dossier_cache: Path,
    forcer: bool = False,
    client: anthropic.Anthropic | None = None,
    modele: str = "",
    loras: list[str] | None = None,
) -> Interpretation:
    loras = list(loras or [])
    contenu = _contenu(intro, base, lignes, modele)
    fichier = dossier_cache / f"{cle_cache(intro, base, lignes, modele, loras)}.json"
    depuis_cache = False
    if fichier.exists() and not forcer:
        donnees = json.loads(fichier.read_text(encoding="utf-8"))
        depuis_cache = True
    else:
        donnees = _appeler_claude(contenu, loras, client)
        dossier_cache.mkdir(parents=True, exist_ok=True)
        fichier.write_text(json.dumps(donnees, ensure_ascii=False, indent=1), encoding="utf-8")

    base_complete = {**base, "end_at_step": 0}
    defauts = _valider(donnees.get("defauts") or {}, base_complete)
    resultat = Interpretation(defauts=defauts, depuis_cache=depuis_cache)
    par_numero = {l.get("numero"): l for l in donnees.get("lignes", []) if isinstance(l, dict)}
    for ligne in lignes:
        trouvee = par_numero.get(ligne.numero_ligne) or {}
        variantes: list[Variante] = []
        vues: dict[str, int] = {}
        for brute in trouvee.get("variantes") or []:
            etiquette = _slug(str(brute.get("etiquette", "")))
            if etiquette in vues:  # étiquettes uniques dans la ligne
                vues[etiquette] += 1
                etiquette = f"{etiquette}-{vues[etiquette]}".strip("-")
            vues.setdefault(etiquette, 1)
            realisable = brute.get("realisable", True) is not False
            raison = "" if realisable else (str(brute.get("raison", "")).strip() or "non réalisable")
            atelier = str(brute.get("atelier") or "texte_image")
            if atelier not in ATELIERS:
                realisable, raison = False, f"atelier inconnu : {atelier}"
            lora = str(brute.get("lora") or "")
            if lora and lora not in loras:
                lora = ""
            variantes.append(
                Variante(
                    etiquette=etiquette,
                    reglages=_valider(brute, defauts),
                    prompt=" ".join(str(brute.get("prompt", "")).split()),
                    realisable=realisable,
                    raison=raison,
                    atelier=atelier,
                    image_entree=str(brute.get("image_entree") or "").strip(),
                    cible_masque=" ".join(str(brute.get("cible_masque") or "").split()),
                    denoise=_nombre(brute.get("denoise", 1.0), 1.0, 0.01, 1.0),
                    lora=lora,
                    lora_poids=_nombre(brute.get("lora_poids", 0.0), 0.0, -2.0, 3.0) if lora else 0.0,
                )
            )
        if not variantes:
            variantes = [Variante(etiquette="", reglages=dict(defauts))]
            ligne.avertissements.append("Claude n'a rien renvoyé pour cette ligne : réglages par défaut")
        if len(variantes) > 1:
            for i, v in enumerate(variantes, start=1):
                if not v.etiquette:
                    v.etiquette = f"v{i}"
        resultat.variantes[ligne.numero_ligne] = variantes
        resultat.a_faire[ligne.numero_ligne] = str(trouvee.get("a_faire_a_la_main", "")).strip()
    return resultat
