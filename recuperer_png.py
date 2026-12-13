"""Récupère depuis Comfy Cloud les PNG d'origine (avec leur graphe ComfyUI) d'images déjà produites en JPG.

Utilisation :
    .venv\\Scripts\\python.exe recuperer_png.py <dossier de JPG>

Pour chaque JPG produit par l'app, l'identifiant du job est lu dans le fichier ; le PNG d'origine
est retéléchargé (aucune nouvelle génération, aucun crédit), puis enregistré à côté du JPG, sous
le même nom en .png, avec le même traitement (recadrage des images uniques, taille d'origine
des variantes). Les JPG ne sont pas modifiés. Possible tant que les jobs sont conservés sur
Comfy Cloud (environ 30 jours).
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import generer
from visuels import workflow as wfm
from visuels.comfy_cloud import URL_PAR_DEFAUT, ComfyCloud, ErreurComfy
from visuels.image_sortie import enregistrer_image, lire_metadonnees


def taille(texte: str) -> tuple[int, int] | None:
    try:
        largeur, hauteur = (int(v) for v in str(texte).lower().split("x"))
        return largeur, hauteur
    except ValueError:
        return None


def main() -> int:
    for flux in (sys.stdout, sys.stderr):
        try:
            flux.reconfigure(errors="replace")
        except AttributeError:
            pass
    parseur = argparse.ArgumentParser(prog="recuperer_png", description=__doc__.splitlines()[0])
    parseur.add_argument("dossier", type=Path, help="dossier contenant les JPG produits par l'app")
    args = parseur.parse_args()

    generer.charger_env()
    cle = os.environ.get("COMFY_CLOUD_API_KEY", "").strip()
    if not cle:
        generer.sortir("clé Comfy Cloud manquante dans .env (COMFY_CLOUD_API_KEY=).")
    if not args.dossier.is_dir():
        generer.sortir(f"dossier introuvable : {args.dossier}")

    config = generer.lire_config(generer.ICI / "config.json")
    chemin_wf = Path(config["workflow"])
    if not chemin_wf.is_absolute():
        chemin_wf = generer.ICI / chemin_wf
    try:
        noeud_sortie = wfm.trouver_noeuds(wfm.charger(chemin_wf), config.get("noeuds")).sortie
    except wfm.ErreurWorkflow:
        noeud_sortie = None

    client = ComfyCloud(cle, os.environ.get("COMFY_CLOUD_URL", URL_PAR_DEFAUT))
    telecharges: dict[str, bytes] = {}
    faits = sautes = echecs = 0
    jpgs = sorted(p for p in args.dossier.iterdir() if p.suffix.lower() in (".jpg", ".jpeg"))
    print(f"{len(jpgs)} JPG dans {args.dossier}\n")

    for jpg in jpgs:
        png = jpg.with_suffix(".png")
        try:
            meta = lire_metadonnees(jpg)
        except (OSError, ValueError):
            meta = {}
        job_id = meta.get("job_id")
        if not job_id:
            print(f"  -  {jpg.name:<40} pas produit par l'app (aucun job), ignoré")
            sautes += 1
            continue
        if png.exists():
            print(f"  -  {jpg.name:<40} {png.name} existe déjà, ignoré")
            sautes += 1
            continue
        try:
            if job_id not in telecharges:
                job = client.etat(job_id)
                images = client.images_du_job(job, noeud_sortie)
                if not images:
                    raise ErreurComfy("le job ne contient plus d'image (expiré ?)")
                telecharges[job_id] = client.telecharger(images[0])
                origine = "téléchargé"
            else:
                origine = "même job qu'une image précédente"
            finale = taille(meta.get("taille_finale", ""))
            generation = taille(meta.get("taille_generation", ""))
            recadrer = bool(finale and finale != generation)
            meta = {**meta, "format": "png"}
            enregistrer_image(
                telecharges[job_id],
                png,
                *(finale or (0, 0)),
                meta,
                format_sortie="png",
                recadrer_image=recadrer,
            )
            print(f"  +  {jpg.name:<40} → {png.name} ({origine}{', recadré' if recadrer else ''})")
            faits += 1
        except (ErreurComfy, OSError, ValueError) as e:
            print(f"  !  {jpg.name:<40} ÉCHEC : {e}")
            echecs += 1
            if isinstance(e, ErreurComfy) and e.definitive:
                break

    print(f"\n{faits} PNG enregistré(s), {len(telecharges)} téléchargement(s), {sautes} ignoré(s), {echecs} échec(s).")
    return 1 if echecs else 0


if __name__ == "__main__":
    sys.exit(main())
