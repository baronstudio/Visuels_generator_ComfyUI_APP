"""Interprétation de la colonne « Réglages et assemblage » par Claude (API Anthropic).

Claude lit l'introduction du document (réglages par défaut) et chaque ligne à générer, et
renvoie la liste des variantes à produire, chacune avec tous ses réglages explicites.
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

from .tableau import Ligne

MODELE = "claude-opus-5-5"
VERSION_CONSIGNES = "1"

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
    "width": {"type": "integer", "description": "largeur de génération en pixels"},
    "height": {"type": "integer", "description": "hauteur de génération en pixels"},
    "end_at_step": {
        "type": "integer",
        "description": "arrêt du débruitage à ce pas (KSampler Advanced, bruit restant conservé) ; 0 = image complète",
    },
}

SCHEMA = {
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
                    "variantes": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "etiquette": {
                                    "type": "string",
                                    "description": "suffixe court du nom de fichier, ex. graine-1, steps-4, etape-2, sampler-euler, 768x768 ; vide s'il n'y a qu'une variante",
                                },
                                **_REGLAGES,
                            },
                            "required": ["etiquette", *_REGLAGES],
                            "additionalProperties": False,
                        },
                    },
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

CONSIGNES = """Tu prépares des générations d'images pour un workflow ComfyUI texte → image (un seul KSampler).
On te donne l'introduction d'un document de production (sujet commun, réglages par défaut), les réglages
du workflow tel qu'il est enregistré, et les lignes à générer, chacune avec sa colonne « Réglages et assemblage »
en texte libre.

Ta tâche : pour chaque ligne, lister les images individuelles à générer (les « variantes »), avec pour chacune
TOUS les réglages explicites. L'app génère chaque variante séparément ; elle ne fait ni assemblage, ni planche,
ni légende, ni annotation, ni capture d'écran : ces étapes vont dans « a_faire_a_la_main ».

Règles :
- « defauts » : réglages par défaut du document (graine, taille, CFG, pas…). Ce que le document ne précise pas
  reprend la valeur du workflow enregistré, sauf la graine : sans mention dans le document, garde celle du workflow.
  « Pas recommandés » ou « réglages du modèle de départ officiel » = les pas, sampler et scheduler du workflow.
- Une variante par image distincte à générer : « graines 1 à 9 » = 9 variantes (seed 1…9) ; « steps 1, 2, 4, 8 »
  = 4 variantes ; une grille 3 × 3 où chaque ligne fait varier un paramètre = 9 variantes, chacune ne changeant
  QUE son paramètre (les autres restent aux valeurs par défaut).
- Arrêt du débruitage à certains pas (end_at_step, « return with leftover noise ») : une variante par pas d'arrêt,
  end_at_step = ce pas, steps = le total indiqué. Partout ailleurs end_at_step = 0.
- Deux lancements identiques demandés (par ex. pour montrer le cache) : deux variantes identiques.
- Une ligne sans variation (une seule image) : une seule variante, étiquette vide.
- Résolution demandée « L × H » : width = L, height = H. Sinon la taille par défaut.
- Étiquettes : courtes, en minuscules, sans espaces ni accents, uniques dans la ligne (graine-1, steps-8,
  sampler-euler, 768x768, etape-4, lancement-2…).
- N'invente pas de variantes que le texte ne demande pas. Garde le numéro de ligne fourni.
"""


class ErreurInterpretation(Exception):
    pass


@dataclass
class Variante:
    etiquette: str
    reglages: dict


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


def _valider(brut: dict, base: dict) -> dict:
    """Bornes raisonnables ; les valeurs aberrantes reprennent la valeur de base."""
    r = {}
    r["seed"] = int(brut.get("seed", base["seed"]))
    if r["seed"] < 0:
        r["seed"] = int(base["seed"])
    r["steps"] = int(brut.get("steps", base["steps"]))
    if not 1 <= r["steps"] <= 150:
        r["steps"] = int(base["steps"])
    r["cfg"] = float(brut.get("cfg", base["cfg"]))
    if not 0 <= r["cfg"] <= 30:
        r["cfg"] = float(base["cfg"])
    r["sampler_name"] = brut.get("sampler_name") if brut.get("sampler_name") in SAMPLERS else base["sampler_name"]
    r["scheduler"] = brut.get("scheduler") if brut.get("scheduler") in SCHEDULERS else base["scheduler"]
    r["width"] = _arrondir(int(brut.get("width", base["width"])))
    r["height"] = _arrondir(int(brut.get("height", base["height"])))
    fin = int(brut.get("end_at_step", 0) or 0)
    r["end_at_step"] = fin if 0 < fin < r["steps"] else 0
    return r


def _contenu(intro: str, base: dict, lignes: list[Ligne]) -> str:
    donnees = [
        {
            "numero": l.numero_ligne,
            "slide": l.slide,
            "format": l.ratio_texte,
            "type": l.nature or l.type,
            "image_attendue": l.description,
            "reglages_et_assemblage": l.reglages,
        }
        for l in lignes
    ]
    return (
        "## Introduction du document\n" + (intro.strip() or "(aucune)") + "\n\n"
        "## Réglages du workflow enregistré\n" + json.dumps(base, ensure_ascii=False) + "\n\n"
        "## Lignes à générer\n" + json.dumps(donnees, ensure_ascii=False, indent=1)
    )


def cle_cache(intro: str, base: dict, lignes: list[Ligne]) -> str:
    empreinte = json.dumps([MODELE, VERSION_CONSIGNES, CONSIGNES, _contenu(intro, base, lignes)], ensure_ascii=False)
    return hashlib.sha256(empreinte.encode("utf-8")).hexdigest()[:24]


def _appeler_claude(contenu: str, client: anthropic.Anthropic | None = None) -> dict:
    client = client or anthropic.Anthropic()
    try:
        reponse = client.beta.messages.create(
            model=MODELE,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
            system=CONSIGNES,
            messages=[{"role": "user", "content": contenu}],
        )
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
) -> Interpretation:
    contenu = _contenu(intro, base, lignes)
    fichier = dossier_cache / f"{cle_cache(intro, base, lignes)}.json"
    depuis_cache = False
    if fichier.exists() and not forcer:
        donnees = json.loads(fichier.read_text(encoding="utf-8"))
        depuis_cache = True
    else:
        donnees = _appeler_claude(contenu, client)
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
            variantes.append(Variante(etiquette=etiquette, reglages=_valider(brute, defauts)))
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
