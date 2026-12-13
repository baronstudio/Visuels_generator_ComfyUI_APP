"""Génère dans Comfy Cloud les images d'une liste de production.

Utilisation :
    generer.bat <liste.docx | tableau.txt> <dossier de sortie> [options]

Options :
    --simulation    affiche ce qui serait généré, sans rien envoyer à Comfy Cloud
    --oui           ne demande pas de confirmation avant de lancer
    --slides 4,9    ne génère que ces slides
    --tout          génère aussi les lignes ignorées (captures sans prompt…)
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

from visuels import tableau as tb
from visuels import workflow as wfm
from visuels.comfy_cloud import ComfyCloud, ErreurComfy, URL_PAR_DEFAUT, progression
from visuels.image_sortie import enregistrer_jpg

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
    "qualite_jpg": 95,
    "delai_max_minutes_par_image": 15,
    "noeuds": {"prompt": "", "latent": "", "sampler": "", "sortie": ""},
}


@dataclass
class Travail:
    """Une image à produire (une variante d'une ligne)."""

    ligne: tb.Ligne
    base: str  # nom de la ligne : slide_04, slide_01_2…
    nom: str  # nom du fichier sans extension : slide_04_graine-3
    etiquette: str
    reglages: dict  # seed, steps, cfg, sampler_name, scheduler, end_at_step (selon le cas)
    generation: tuple[int, int]
    finale: tuple[int, int] | None  # None : image gardée à sa taille de génération
    chemin: Path | None = None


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


def composer_prompt(config: dict, ligne: tb.Ligne) -> str:
    """Style commun + prompt de la ligne (à défaut, sa description)."""
    texte = ligne.prompt or ligne.description
    morceaux = [config.get("style_debut", ""), texte, config.get("style_fin", "")]
    return ", ".join(m.strip().strip(",") for m in morceaux if m and m.strip())


def court(texte: str, n: int = 70) -> str:
    return texte if len(texte) <= n else texte[: n - 1] + "…"


def decrire(reglages: dict, generation: tuple[int, int], reference: dict | None) -> str:
    """Réglages d'une variante ; avec `reference`, seulement ce qui en diffère."""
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

    # --- réglages de chaque ligne (Claude pour un .docx) -------------------------
    interpretation = None
    a_interpreter = [l for l in lignes if not l.ignoree]
    if est_docx and not args.sans_claude and a_interpreter:
        from visuels import interpretation as itp

        base = itp.reglages_du_workflow(wf, noeuds)
        print("Lecture des réglages par Claude…", end="", flush=True)
        try:
            interpretation = itp.interpreter(
                intro, a_interpreter, base, CACHE_INTERPRETATIONS, forcer=args.reinterpreter
            )
        except itp.ErreurInterpretation as e:
            print()
            sortir(f"{e}\nPour générer une image par ligne sans lire les réglages : ajoute --sans-claude.")
        print(" (déjà faite, reprise du cache)" if interpretation.depuis_cache else " OK")

    # --- plan --------------------------------------------------------------------
    dossier = args.sortie.expanduser().resolve()
    chiffres = max(2, len(str(max(l.slide for l in lignes))))
    cote = int(config["cote_finale_px"])
    travaux: list[Travail] = []
    print(f"\nListe : {args.liste.name} — {len(lignes)} lignes")
    print(f"Workflow : {chemin_wf.name} ({modele or 'modèle ?'})")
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
            variantes = [(v.etiquette, v.reglages) for v in interpretation.variantes[ligne.numero_ligne]]
            reference = interpretation.defauts
        elif interpretation:  # ligne ignorée forcée par --tout : réglages par défaut du document
            variantes = [("", dict(interpretation.defauts))]
            reference = interpretation.defauts
        else:
            variantes = [("", {"seed": random.randint(1, 2**48)})]
            reference = None

        plusieurs = len(variantes) > 1
        entete = f"{ligne.nature} — " if ligne.nature else ""
        if plusieurs:
            print(f"  +  {base:<16} {ligne.ratio_texte:>5}  {entete}{len(variantes)} variantes, gardées à leur taille de génération")
        for etiquette, reglages in variantes:
            if interpretation:
                generation = (reglages["width"], reglages["height"])
            else:
                generation = generation_ratio
            finale = None if plusieurs else finale_slide
            nom = f"{base}_{etiquette}" if plusieurs and etiquette else base
            travail = Travail(ligne, base, nom, etiquette, reglages, generation, finale)
            travail.chemin = tb.chemin_libre(dossier, nom)
            travaux.append(travail)
            details = decrire(reglages, generation, reference) if reference else ""
            if plusieurs:
                print(f"       {travail.chemin.name:<30} {details}")
            else:
                taille = f"{generation[0]}×{generation[1]} → {finale[0]}×{finale[1]}"
                print(f"  +  {travail.chemin.name:<16} {ligne.ratio_texte:>5}  {entete}{taille}  {details}".rstrip())
        if interpretation and interpretation.a_faire.get(ligne.numero_ligne):
            print(f"       à la main : {court(interpretation.a_faire[ligne.numero_ligne], 110)}")
        for avertissement in ligne.avertissements:
            print(f"       ! {avertissement}")

    if not travaux:
        print("\nRien à générer.")
        return 0

    cles = [
        json.dumps([composer_prompt(config, t.ligne), t.reglages, t.generation], sort_keys=True) for t in travaux
    ]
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
    deja_generees: dict[str, tuple[bytes, str]] = {}
    reussies, echecs, faites = [], [], set()
    debut_total = time.monotonic()

    for numero, (travail, cle_identite) in enumerate(zip(travaux, cles), start=1):
        ligne = travail.ligne
        prompt = composer_prompt(config, ligne)
        seed = int(travail.reglages["seed"])
        entete = f"[{numero}/{len(travaux)}] {travail.nom}"
        job_id = None
        debut = time.monotonic()
        try:
            if cle_identite in deja_generees:
                contenu, job_id = deja_generees[cle_identite]
                origine = "identique à une image déjà générée"
            else:
                wf_image = wfm.preparer(
                    wf, noeuds, prompt, travail.generation[0], travail.generation[1], seed, travail.nom, travail.reglages
                )
                print(f"{entete} envoi…", end="", flush=True)
                job_id = client.soumettre(wf_image)

                def suivi(job: dict) -> None:
                    ecoule = int(time.monotonic() - debut)
                    print(f"\r{entete} {progression(job):<30} {ecoule:>4} s", end="", flush=True)

                job = client.attendre(job_id, delai_max, suivi=suivi)
                images = client.images_du_job(job, noeuds.sortie)
                if not images:
                    raise ErreurComfy("le job est terminé mais ne contient aucune image")
                contenu = client.telecharger(images[0])
                deja_generees[cle_identite] = (contenu, job_id)
                origine = f"{int(time.monotonic() - debut)} s"

            chemin = travail.chemin
            if chemin.exists():
                chemin = tb.chemin_libre(dossier, travail.nom)
            largeur, hauteur = travail.finale or travail.generation
            enregistrer_jpg(
                contenu,
                chemin,
                largeur,
                hauteur,
                {
                    "slide": ligne.slide,
                    "image": f"{ligne.rang_dans_slide}/{ligne.images_dans_slide}",
                    "variante": travail.etiquette,
                    "type": ligne.type,
                    "nature": ligne.nature,
                    "description": ligne.description,
                    "source": ligne.source,
                    "prompt": prompt,
                    "reglages": travail.reglages,
                    "ratio": ligne.ratio_texte,
                    "taille_finale": f"{largeur}x{hauteur}",
                    "taille_generation": f"{travail.generation[0]}x{travail.generation[1]}",
                    "seed": seed,
                    "modele": modele,
                    "workflow": chemin_wf.name,
                    "liste": args.liste.name,
                    "job_id": job_id,
                    "date": datetime.now().isoformat(timespec="seconds"),
                },
                qualite=int(config["qualite_jpg"]),
                recadrer_image=travail.finale is not None,
            )
            print(f"\r{entete} OK → {chemin.name} ({origine}){' ' * 20}")
            reussies.append(chemin)
            faites.add(travail.nom)
        except KeyboardInterrupt:
            print(f"\r{entete} interrompu{' ' * 30}")
            if job_id and cle_identite not in deja_generees:
                print("Annulation du job en cours sur Comfy Cloud…")
                client.annuler(job_id)
            echecs.append((travail.nom, "interrompu"))
            break
        except (ErreurComfy, OSError, ValueError) as e:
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
