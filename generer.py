"""Génère dans Comfy Cloud les images d'une liste de production.

Utilisation :
    generer.bat <liste.docx | tableau.txt> <dossier de sortie> [options]

Options :
    --simulation    affiche ce qui serait généré, sans rien envoyer à Comfy Cloud
    --oui           ne demande pas de confirmation avant de lancer
    --slides 4,9    ne génère que ces slides
    --tout          génère aussi les lignes ignorées (captures sans prompt…)
    --entrees DOSS  dossier où chercher les images d'entrée (en plus du dossier du document)
    --sans-claude   .docx : ignore la colonne « Réglages », une image par ligne
    --reinterpreter .docx : redemande l'interprétation à Claude au lieu du cache
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from visuels import ateliers as atl
from visuels import tableau as tb
from visuels import workflow as wfm
from visuels.comfy_cloud import ComfyCloud, ErreurComfy, URL_PAR_DEFAUT, progression
from visuels.entrees import Bibliotheque, preparer_masque, type_mime
from visuels.image_sortie import enregistrer_image

ICI = Path(__file__).resolve().parent
CACHE_INTERPRETATIONS = Path(os.environ.get("VISUELS_CACHE") or ICI / ".cache") / "interpretations"

CONFIG_PAR_DEFAUT = {
    "workflow": "WFs/IMAGES_Illustations_Support_Cours.json",
    "cote_finale_px": 2080,
    "megapixels_max_generation": 2.1,
    "ratio_par_defaut": "1:1",
    "style_debut": "",
    "style_fin": "",
    "ignorer_si_source_contient": [],
    "prefixe_fichier": "slide_",
    "format_sortie": "png",
    "qualite_jpg": 95,
    "delai_max_minutes_par_image": 15,
    "dossiers_entrees": [],
    "loras_style": [],
    "noeuds": {"prompt": "", "latent": "", "sampler": "", "sortie": ""},
}


@dataclass
class Travail:
    """Une image à produire (une variante d'une ligne)."""

    ligne: tb.Ligne
    base: str  # nom de la ligne : slide_04, slide_01_2…
    nom: str  # nom du fichier sans extension : slide_04_graine-3
    etiquette: str
    reglages: dict  # seed (+ steps, cfg, sampler_name, scheduler, end_at_step pour texte → image)
    generation: tuple[int, int] | None  # taille de génération (texte → image) ; None : taille de l'entrée
    finale: tuple[int, int] | None  # None : image gardée à sa taille de génération
    prompt: str = ""  # prompt envoyé (style commun compris)
    atelier: str = "texte_image"
    image: Path | None = None  # image d'entrée
    masque: Path | None = None  # masque fourni
    cible: str = ""  # objet à masquer automatiquement (SAM2)
    denoise: float = 1.0
    lora: str = ""
    lora_poids: float = 0.0
    chemin: Path | None = None

    def identite(self) -> str:
        """Deux travaux de même identité donnent la même image."""
        return json.dumps(
            [self.atelier, self.prompt, self.reglages, self.generation, str(self.image or ""), str(self.masque or ""),
             self.cible, self.denoise, self.lora, self.lora_poids],
            sort_keys=True,
        )


def lire_config(chemin: Path) -> dict:
    config = json.loads(json.dumps(CONFIG_PAR_DEFAUT))
    if chemin.exists():
        try:
            config.update(json.loads(chemin.read_text(encoding="utf-8-sig")))
        except json.JSONDecodeError as e:
            sortir(f"config.json illisible : {e}")
    return config


def charger_env() -> None:
    """Copie les clés non vides du fichier .env dans l'environnement (sans écraser l'existant)."""
    fichier = ICI / ".env"
    if not fichier.exists():
        return
    for ligne in fichier.read_text(encoding="utf-8-sig").splitlines():
        if ligne.strip().startswith("#") or "=" not in ligne:
            continue
        nom, _, valeur = ligne.partition("=")
        nom, valeur = nom.strip(), valeur.strip().strip('"').strip("'")
        if nom and valeur and not os.environ.get(nom):
            os.environ[nom] = valeur


def sortir(message: str, code: int = 2) -> None:
    print(f"\nErreur : {message}", file=sys.stderr)
    sys.exit(code)


def composer_prompt(config: dict, texte: str) -> str:
    """Style commun + prompt (celui de la variante, de la ligne, ou à défaut la description)."""
    morceaux = [config.get("style_debut", ""), texte, config.get("style_fin", "")]
    return ", ".join(m.strip().strip(",") for m in morceaux if m and m.strip())


def court(texte: str, n: int = 70) -> str:
    return texte if len(texte) <= n else texte[: n - 1] + "…"


def decrire(reglages: dict, generation: tuple[int, int], reference: dict | None) -> str:
    """Réglages d'une variante texte → image ; avec `reference`, seulement ce qui en diffère."""
    morceaux = []
    noms = {"seed": "graine", "steps": "pas", "cfg": "CFG", "sampler_name": "sampler", "scheduler": "scheduler"}
    for cle, nom in noms.items():
        if cle in reglages and (reference is None or reglages[cle] != reference.get(cle)):
            morceaux.append(f"{nom} {reglages[cle]}")
    if reference is None or generation != (reference.get("width"), reference.get("height")):
        morceaux.append(f"{generation[0]}×{generation[1]}")
    if reglages.get("end_at_step"):
        morceaux.append(f"arrêt au pas {reglages['end_at_step']}/{reglages.get('steps', '?')}")
    return ", ".join(morceaux) or "réglages par défaut"


def variante_simple(reglages: dict) -> SimpleNamespace:
    """Variante unique, texte → image, quand Claude n'est pas utilisé."""
    return SimpleNamespace(
        etiquette="", reglages=reglages, prompt="", realisable=True, raison="", atelier="texte_image",
        image_entree="", cible_masque="", denoise=1.0, lora="", lora_poids=0.0,
    )


def main() -> int:
    for flux in (sys.stdout, sys.stderr):
        try:
            flux.reconfigure(errors="replace")
        except AttributeError:
            pass

    parseur = argparse.ArgumentParser(
        prog="generer", description="Génère dans Comfy Cloud les images d'une liste de production."
    )
    parseur.add_argument("liste", type=Path, help="liste d'images : .docx (tableau Word) ou .txt")
    parseur.add_argument("sortie", type=Path, help="dossier où enregistrer les images")
    parseur.add_argument("--simulation", action="store_true", help="n'envoie rien à Comfy Cloud")
    parseur.add_argument("--oui", action="store_true", help="lance sans demander confirmation")
    parseur.add_argument("--slides", default="", help="ne génère que ces slides, ex. 4,9,11")
    parseur.add_argument("--tout", action="store_true", help="génère aussi les lignes ignorées")
    parseur.add_argument("--entrees", type=Path, action="append", default=[], help="dossier des images d'entrée")
    parseur.add_argument("--sans-claude", action="store_true", help=".docx : une image par ligne, sans lire les réglages")
    parseur.add_argument("--reinterpreter", action="store_true", help=".docx : ignore le cache de l'interprétation")
    parseur.add_argument("--config", type=Path, default=ICI / "config.json", help=argparse.SUPPRESS)
    args = parseur.parse_args()

    charger_env()
    config = lire_config(args.config)

    # --- liste d'images ----------------------------------------------------------
    if not args.liste.exists():
        sortir(f"liste introuvable : {args.liste}")
    est_docx = args.liste.suffix.lower() == ".docx"
    intro = ""
    try:
        if est_docx:
            from visuels.document_docx import lire_docx

            intro, lignes = lire_docx(
                args.liste,
                ratio_par_defaut=config["ratio_par_defaut"],
                sources_a_ignorer=config.get("ignorer_si_source_contient", []),
            )
        else:
            lignes = tb.analyser_tableau(
                tb.lire_fichier(args.liste),
                ratio_par_defaut=config["ratio_par_defaut"],
                sources_a_ignorer=config.get("ignorer_si_source_contient", []),
            )
    except (ValueError, OSError) as e:
        sortir(str(e))
    except Exception as e:  # fichier Word corrompu ou protégé
        sortir(f"impossible de lire {args.liste.name} : {e}")
    if not lignes:
        sortir("aucune ligne trouvée dans la liste.")

    slides_voulues: set[int] = set()
    if args.slides:
        try:
            slides_voulues = {int(s) for s in args.slides.replace(" ", "").split(",") if s}
        except ValueError:
            sortir("--slides attend des numéros séparés par des virgules, ex. --slides 4,9")

    # --- workflow ----------------------------------------------------------------
    chemin_wf = Path(config["workflow"])
    if not chemin_wf.is_absolute():
        chemin_wf = ICI / chemin_wf
    try:
        wf = wfm.charger(chemin_wf)
        noeuds = wfm.trouver_noeuds(wf, config.get("noeuds"))
    except wfm.ErreurWorkflow as e:
        sortir(str(e))
    modele = wfm.nom_modele(wf)
    loras = [str(n) for n in config.get("loras_style") or []]

    # --- réglages de chaque ligne (Claude pour un .docx) -------------------------
    interpretation = None
    a_interpreter = [l for l in lignes if not l.ignoree]
    if est_docx and not args.sans_claude and a_interpreter:
        from visuels import interpretation as itp

        base = itp.reglages_du_workflow(wf, noeuds)
        print("Lecture des réglages par Claude…", end="", flush=True)
        try:
            interpretation = itp.interpreter(
                intro, a_interpreter, base, CACHE_INTERPRETATIONS, forcer=args.reinterpreter, modele=modele, loras=loras
            )
        except itp.ErreurInterpretation as e:
            print()
            sortir(f"{e}\nPour générer une image par ligne sans lire les réglages : ajoute --sans-claude.")
        print(" (déjà faite, reprise du cache)" if interpretation.depuis_cache else " OK")

    # --- plan --------------------------------------------------------------------
    format_sortie = str(config.get("format_sortie", "png")).lower().replace("jpeg", "jpg")
    if format_sortie not in ("png", "jpg"):
        sortir(f"format_sortie inconnu dans config.json : {format_sortie!r} (png ou jpg)")
    extension = f".{format_sortie}"
    dossier = args.sortie.expanduser().resolve()
    racines = [args.liste.resolve().parent, *(Path(p) for p in config.get("dossiers_entrees") or []), *args.entrees]
    bibliotheque = Bibliotheque(racines, exclure=[dossier])
    chiffres = max(2, len(str(max(l.slide for l in lignes))))
    cote = int(config["cote_finale_px"])
    travaux: list[Travail] = []
    non_realisables = 0
    print(f"\nListe : {args.liste.name} — {len(lignes)} lignes")
    print(f"Workflow texte → image : {chemin_wf.name} ({modele or 'modèle ?'})")
    if interpretation:
        print(f"Réglages par défaut : {decrire(interpretation.defauts, (interpretation.defauts['width'], interpretation.defauts['height']), None)}")
    print(f"Sortie : {dossier}\n")

    for ligne in lignes:
        base = tb.nom_de_base(ligne, config["prefixe_fichier"], chiffres)
        hors_selection = bool(slides_voulues) and ligne.slide not in slides_voulues
        if hors_selection or (ligne.ignoree and not args.tout):
            raison = "hors sélection" if hors_selection else f"ignorée — {court(ligne.raison_ignoree, 50)}"
            print(f"  -  {base:<16} {ligne.ratio_texte:>5}  {raison}")
            continue

        finale_slide, generation_ratio = tb.tailles(ligne.ratio, cote, float(config["megapixels_max_generation"]))
        if interpretation and ligne.numero_ligne in interpretation.variantes:
            variantes = interpretation.variantes[ligne.numero_ligne]
            reference = interpretation.defauts
        elif interpretation:  # ligne ignorée forcée par --tout : réglages par défaut du document
            variantes = [variante_simple(dict(interpretation.defauts))]
            reference = interpretation.defauts
        else:
            variantes = [variante_simple({"seed": random.randint(1, 2**48)})]
            reference = None

        # Ce que chaque variante demande, et ce qui manque (image d'entrée, zone…).
        etats = []
        for variante in variantes:
            atelier = atl.ATELIERS.get(variante.atelier, atl.ATELIERS["texte_image"])
            refus, image, masque = "" if variante.realisable else variante.raison, None, None
            if not refus and atelier.entree:
                image = bibliotheque.trouver(variante.image_entree) if variante.image_entree else None
                if image is None:
                    refus = f"image d'entrée introuvable : {variante.image_entree or 'non précisée'}"
            if not refus and atelier.masque:
                masque = bibliotheque.masque(base)
                if masque is None and not variante.cible_masque:
                    refus = f"zone à modifier non précisée (ou fournis {base}_masque.png)"
            etats.append((variante, atelier, refus, image, masque))

        plusieurs = len(variantes) > 1
        faisables = [e for e in etats if not e[2]]
        entete = f"{ligne.nature} — " if ligne.nature else ""
        if not faisables:
            raisons = "; ".join(dict.fromkeys(e[2] for e in etats))
            print(f"  x  {base:<16} {ligne.ratio_texte:>5}  non réalisable — {court(raisons, 100)}")
            non_realisables += len(etats)
        elif plusieurs:
            compte = f"{len(faisables)} variante(s) à générer"
            if len(faisables) < len(etats):
                compte += f", {len(etats) - len(faisables)} non réalisable(s)"
            print(f"  +  {base:<16} {ligne.ratio_texte:>5}  {entete}{compte}, gardées à leur taille de génération")

        travaux_ligne: list[Travail] = []
        for variante, atelier, refus, image, masque in etats if faisables else []:
            nom = f"{base}_{variante.etiquette}" if plusieurs and variante.etiquette else base
            if refus:
                print(f"       x {nom + extension:<30} non réalisable — {court(refus, 80)}")
                non_realisables += 1
                continue
            texte_image = atelier.id == "texte_image"
            reglages = variante.reglages if texte_image else {"seed": int(variante.reglages["seed"])}
            if texte_image:
                generation = (reglages["width"], reglages["height"]) if interpretation else generation_ratio
            else:
                generation = None
            travail = Travail(
                ligne, base, nom, variante.etiquette, reglages, generation,
                None if plusieurs else finale_slide,
                prompt=composer_prompt(config, variante.prompt or ligne.prompt or ligne.description),
                atelier=atelier.id, image=image, masque=masque,
                cible=variante.cible_masque if atelier.masque and masque is None else "",
                denoise=variante.denoise if atelier.masque else 1.0,
                lora=variante.lora if texte_image and variante.lora_poids else "",
                lora_poids=variante.lora_poids if texte_image and variante.lora else 0.0,
            )
            travail.chemin = tb.chemin_libre(dossier, nom, extension)
            travaux_ligne.append(travail)

            if texte_image:
                details = decrire(reglages, generation, reference) if reference else ""
                if travail.lora:
                    details += f", LoRA {Path(travail.lora).stem} × {travail.lora_poids:g}"
            else:
                details = f"{atelier.moteur} ← {image.parent.name}/{image.name}"
                if atelier.masque:
                    details += f", masque {masque.name}" if masque else f", zone « {travail.cible} »"
                    details += f", denoise {travail.denoise:g}"
            if variante.prompt:
                details = f"{details} — « {court(variante.prompt, 45)} »"
            if plusieurs:
                print(f"       {travail.chemin.name:<30} {details}")
            else:
                if generation:
                    taille = f"{generation[0]}×{generation[1]} → {finale_slide[0]}×{finale_slide[1]}"
                else:
                    taille = f"→ {finale_slide[0]}×{finale_slide[1]}"
                print(f"  +  {travail.chemin.name:<16} {ligne.ratio_texte:>5}  {entete}{taille}  {details}".rstrip())
            if atelier.masque:
                print(f"       + {travail.nom}_masque{extension} (aperçu du masque)")
        identites = [t.identite() for t in travaux_ligne]
        if len(set(identites)) < len(identites):
            print("       ! variantes identiques (même prompt, mêmes réglages) : elles donneront la même image")
        travaux.extend(travaux_ligne)
        if interpretation and interpretation.a_faire.get(ligne.numero_ligne):
            print(f"       à la main : {court(interpretation.a_faire[ligne.numero_ligne], 110)}")
        for avertissement in ligne.avertissements:
            print(f"       ! {avertissement}")

    if non_realisables:
        print(
            f"\n{non_realisables} image(s) non réalisable(s) par les ateliers de l'app : "
            "à produire à la main, voir les lignes marquées x."
        )
    if not travaux:
        print("\nRien à générer.")
        return 0

    cles = [t.identite() for t in travaux]
    uniques = len(set(cles))
    print(f"\n{len(travaux)} image(s) à produire, {uniques} génération(s) sur Comfy Cloud, une à la fois.")
    if uniques < len(travaux):
        print("Les variantes identiques (même prompt, mêmes réglages) ne sont générées qu'une fois.")
    sans_prompt = len({t.base for t in travaux if not t.ligne.prompt})
    if sans_prompt:
        print(f"{sans_prompt} ligne(s) sans prompt : leur description sera envoyée telle quelle.")

    if args.simulation:
        print("\nMode simulation : rien n'a été envoyé à Comfy Cloud.")
        return 0

    cle = os.environ.get("COMFY_CLOUD_API_KEY", "").strip()
    if not cle:
        sortir(
            "clé Comfy Cloud manquante. Ouvre le fichier .env du projet et colle ta clé après "
            "COMFY_CLOUD_API_KEY= (clé créée sur https://platform.comfy.org/profile/api-keys)."
        )
    if not args.oui:
        try:
            reponse = input("Lancer la génération ? (o/N) ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            reponse = ""
        if reponse not in ("o", "oui", "y", "yes"):
            print("Annulé.")
            return 0

    # --- génération --------------------------------------------------------------
    client = ComfyCloud(cle, os.environ.get("COMFY_CLOUD_URL", URL_PAR_DEFAUT))
    delai_max = float(config["delai_max_minutes_par_image"]) * 60
    envoyees: dict[tuple[Path, bool], dict] = {}
    deja_generees: dict[str, tuple[list[tuple[str, bytes]], str]] = {}
    reussies, echecs, faites = [], [], set()
    debut_total = time.monotonic()

    def reference_image(chemin: Path, est_masque: bool = False) -> dict:
        """Envoie une image d'entrée (ou un masque) une seule fois par lancement."""
        cle_envoi = (chemin, est_masque)
        if cle_envoi not in envoyees:
            if est_masque:
                contenu, nom, mime = preparer_masque(chemin), f"{chemin.stem}.png", "image/png"
            else:
                contenu, nom, mime = chemin.read_bytes(), chemin.name, type_mime(chemin)
            envoyees[cle_envoi] = client.envoyer_image(contenu, nom, mime)
        return envoyees[cle_envoi]

    for numero, (travail, cle_identite) in enumerate(zip(travaux, cles), start=1):
        ligne = travail.ligne
        atelier = atl.ATELIERS[travail.atelier]
        seed = int(travail.reglages["seed"])
        entete = f"[{numero}/{len(travaux)}] {travail.nom}"
        job_id = None
        debut = time.monotonic()
        try:
            if cle_identite in deja_generees:
                contenus, job_id = deja_generees[cle_identite]
                origine = "identique à une image déjà générée"
            else:
                print(f"{entete} envoi…", end="", flush=True)
                demande = atl.Demande(
                    atelier=travail.atelier, prompt=travail.prompt, seed=seed, nom=travail.nom,
                    reglages=travail.reglages,
                    largeur=travail.generation[0] if travail.generation else 1024,
                    hauteur=travail.generation[1] if travail.generation else 1024,
                    image=reference_image(travail.image) if travail.image else None,
                    masque=reference_image(travail.masque, est_masque=True) if travail.masque else None,
                    cible_masque=travail.cible, denoise=travail.denoise,
                    lora=travail.lora, lora_poids=travail.lora_poids,
                    legende="" if atelier.id == "texte_image" else atl.legende(atl.ATELIERS["texte_image"].moteur, atelier.moteur, wf),
                )
                wf_image, sorties = atl.construire(demande, wf, noeuds)
                job_id = client.soumettre(wf_image)

                def suivi(job: dict) -> None:
                    ecoule = int(time.monotonic() - debut)
                    print(f"\r{entete} {progression(job):<30} {ecoule:>4} s", end="", flush=True)

                job = client.attendre(job_id, delai_max, suivi=suivi)
                contenus = []
                for noeud, suffixe in sorties.items():
                    images = client.images_du_job(job, noeud) if suffixe == "" else [
                        s for s in client.images_du_job(job) if str(s.get("node_id")) == noeud
                    ]
                    if images:
                        contenus.append((suffixe, client.telecharger(images[0])))
                    elif suffixe == "":
                        raise ErreurComfy("le job est terminé mais ne contient aucune image")
                deja_generees[cle_identite] = (contenus, job_id)
                origine = f"{int(time.monotonic() - debut)} s"

            noms_enregistres = []
            for suffixe, contenu in contenus:
                nom = f"{travail.nom}_{suffixe}" if suffixe else travail.nom
                chemin = travail.chemin if not suffixe else tb.chemin_libre(dossier, nom, extension)
                if chemin.exists():
                    chemin = tb.chemin_libre(dossier, nom, extension)
                largeur, hauteur = travail.finale or travail.generation or (0, 0)
                enregistrer_image(
                    contenu,
                    chemin,
                    largeur,
                    hauteur,
                    {
                        "slide": ligne.slide,
                        "image": f"{ligne.rang_dans_slide}/{ligne.images_dans_slide}",
                        "variante": travail.etiquette + (f" ({suffixe})" if suffixe else ""),
                        "type": ligne.type,
                        "nature": ligne.nature,
                        "description": ligne.description,
                        "source": ligne.source,
                        "atelier": atelier.id,
                        "moteur": atelier.moteur,
                        "prompt": travail.prompt,
                        "reglages": travail.reglages,
                        "image_entree": travail.image.name if travail.image else "",
                        "masque": travail.masque.name if travail.masque else travail.cible,
                        "denoise": travail.denoise,
                        "lora": travail.lora,
                        "lora_poids": travail.lora_poids,
                        "ratio": ligne.ratio_texte,
                        "taille_finale": f"{largeur}x{hauteur}" if travail.finale else "taille de génération",
                        "taille_generation": f"{travail.generation[0]}x{travail.generation[1]}" if travail.generation else "taille de l'entrée",
                        "seed": seed,
                        "modele": modele if atelier.id == "texte_image" else atelier.moteur,
                        "workflow": chemin_wf.name if atelier.id == "texte_image" else f"atelier {atelier.id}",
                        "liste": args.liste.name,
                        "job_id": job_id,
                        "date": datetime.now().isoformat(timespec="seconds"),
                    },
                    format_sortie=format_sortie,
                    qualite=int(config["qualite_jpg"]),
                    recadrer_image=travail.finale is not None,
                )
                noms_enregistres.append(chemin.name)
                reussies.append(chemin)
            print(f"\r{entete} OK → {', '.join(noms_enregistres)} ({origine}){' ' * 20}")
            faites.add(travail.nom)
        except KeyboardInterrupt:
            print(f"\r{entete} interrompu{' ' * 30}")
            if job_id and cle_identite not in deja_generees:
                print("Annulation du job en cours sur Comfy Cloud…")
                client.annuler(job_id)
            echecs.append((travail.nom, "interrompu"))
            break
        except (ErreurComfy, OSError, ValueError, wfm.ErreurWorkflow) as e:
            print(f"\r{entete} ÉCHEC : {e}{' ' * 10}")
            echecs.append((travail.nom, str(e)))
            if isinstance(e, ErreurComfy) and e.definitive:
                print("Arrêt : cette erreur empêchera aussi les images suivantes.")
                break

    # --- bilan -------------------------------------------------------------------
    minutes, secondes = divmod(int(time.monotonic() - debut_total), 60)
    print(f"\nTerminé en {minutes} min {secondes:02d} s : {len(reussies)} image(s) enregistrée(s) dans {dossier}")
    if echecs:
        print(f"{len(echecs)} échec(s) :")
        for nom, raison in echecs:
            print(f"  - {nom} : {raison}")
    restantes = sorted({t.ligne.slide for t in travaux if t.nom not in faites})
    if restantes:
        print(f"Pour relancer les slides incomplètes : ajoute --slides {','.join(map(str, restantes))}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
