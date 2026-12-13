"""Tests hors ligne : tableau, nommage, workflow, sortie JPG, et un faux Comfy Cloud local.

Lancer :  .venv\\Scripts\\python.exe -m unittest discover -s tests -v
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image

RACINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RACINE))

from visuels import tableau as tb  # noqa: E402
from visuels import workflow as wfm  # noqa: E402
from visuels.image_sortie import enregistrer_jpg, lire_metadonnees  # noqa: E402

WF = RACINE / "WFs" / "IMAGES_Illustations_Support_Cours.json"

LIGNES = [
    ("1", "Logo Tech4Art — « A » à facettes (logo-full), petit format"),
    ("1", "Héros · 4:5 · capture d'un workflow ComfyUI · source : capture JB"),
    ("4", "Bandeau · 16:4 · grille de 9 images générées · source : génération JB (modèle Apache 2.0)"),
    ("6", "Ouverture de chapitre · 1:1 · une même image à 5 étapes · source : aperçu KSampler capturé par JB"),
    ("11", "Illustration · 16:9 · deux images identiques côte à côte, légende « seed 42 » · prompt : two identical portraits side by side · caption seed 42 · source : génération JB"),
]


def tableau_colle() -> str:
    """Mise en forme du copier-coller reçu : une cellule par ligne, tabulation entre colonnes."""
    morceaux = ["Slide", "\t", "Image attendue"]
    for slide, texte in LIGNES:
        morceaux += [slide, "\t", texte]
    return "\n".join(morceaux) + "\n"


class TestTableau(unittest.TestCase):
    def verifier(self, lignes):
        self.assertEqual([l.slide for l in lignes], [1, 1, 4, 6, 11])
        logo, heros, bandeau, chapitre, illu = lignes
        self.assertEqual(logo.ratio_texte, "1:1")
        self.assertTrue(logo.avertissements)
        self.assertEqual(logo.description, LIGNES[0][1])
        self.assertEqual((heros.type, heros.ratio_texte), ("Héros", "4:5"))
        self.assertTrue(heros.ignoree)
        self.assertEqual(bandeau.ratio, (16.0, 4.0))
        self.assertEqual(bandeau.description, "grille de 9 images générées")
        self.assertFalse(bandeau.ignoree)
        self.assertTrue(chapitre.ignoree, "« capturé » doit être reconnu comme une capture")
        self.assertEqual(illu.description, "deux images identiques côte à côte, légende « seed 42 »")
        self.assertEqual(illu.prompt, "two identical portraits side by side · caption seed 42")
        self.assertEqual(illu.source, "génération JB")
        self.assertEqual(bandeau.prompt, "")
        self.assertEqual((logo.rang_dans_slide, heros.rang_dans_slide), (1, 2))
        self.assertEqual(logo.images_dans_slide, 2)

    def test_copier_coller(self):
        self.verifier(tb.analyser_tableau(tableau_colle(), sources_a_ignorer=["captur"]))

    def test_une_ligne_par_image(self):
        texte = "Slide\tImage attendue\n" + "\n".join(f"{s}\t{t}" for s, t in LIGNES)
        self.verifier(tb.analyser_tableau(texte, sources_a_ignorer=["captur"]))

    def test_markdown(self):
        texte = "| Slide | Image attendue |\n|---|---|\n" + "\n".join(f"| {s} | {t} |" for s, t in LIGNES)
        self.verifier(tb.analyser_tableau(texte, sources_a_ignorer=["captur"]))

    def test_prompt_avant_le_ratio(self):
        (ligne,) = tb.analyser_tableau("7\tBandeau · prompt : a wide banner · 16:4")
        self.assertEqual((ligne.ratio_texte, ligne.prompt, ligne.type), ("16:4", "a wide banner", "Bandeau"))
        self.assertFalse(ligne.avertissements)

    def test_noms(self):
        lignes = tb.analyser_tableau(tableau_colle())
        noms = [tb.nom_de_base(l, "slide_", 2) for l in lignes]
        self.assertEqual(noms, ["slide_01_1", "slide_01_2", "slide_04", "slide_06", "slide_11"])
        with tempfile.TemporaryDirectory() as d:
            dossier = Path(d)
            self.assertEqual(tb.chemin_libre(dossier, "slide_04").name, "slide_04.jpg")
            (dossier / "slide_04.jpg").write_bytes(b"x")
            self.assertEqual(tb.chemin_libre(dossier, "slide_04").name, "slide_04_v2.jpg")
            (dossier / "slide_04_v2.jpg").write_bytes(b"x")
            self.assertEqual(tb.chemin_libre(dossier, "slide_04").name, "slide_04_v3.jpg")

    def test_tailles(self):
        attendus = {"16:9": (2080, 1170), "4:5": (1664, 2080), "16:4": (2080, 520), "1:1": (2080, 2080), "4:3": (2080, 1560)}
        for ratio, finale in attendus.items():
            obtenue, generation = tb.tailles(tb.lire_ratio(ratio), 2080, 2.1)
            self.assertEqual(obtenue, finale, ratio)
            self.assertEqual(generation[0] % 16 + generation[1] % 16, 0, ratio)
            self.assertLessEqual(generation[0] * generation[1], 2.2e6, ratio)
            ecart = (generation[0] / generation[1]) / (finale[0] / finale[1]) - 1
            self.assertLess(abs(ecart), 0.02, f"{ratio} : recadrage final trop important")


class TestWorkflow(unittest.TestCase):
    def test_detection_et_injection(self):
        wf = wfm.charger(WF)
        noeuds = wfm.trouver_noeuds(wf)
        self.assertEqual((noeuds.prompt, noeuds.latent, noeuds.sampler, noeuds.sortie), ("62:27", "62:34", "62:3", "63"))
        copie = wfm.preparer(wf, noeuds, "un chat", 1936, 1088, 42, "slide_11")
        self.assertEqual(copie["62:27"]["inputs"]["text"], "un chat")
        self.assertEqual((copie["62:34"]["inputs"]["width"], copie["62:34"]["inputs"]["height"]), (1936, 1088))
        self.assertEqual(copie["62:3"]["inputs"]["seed"], 42)
        self.assertEqual(copie["63"]["inputs"]["filename_prefix"], "slide_11")
        self.assertNotEqual(wf["62:27"]["inputs"]["text"], "un chat", "l'original ne doit pas changer")

    def test_format_interface_refuse(self):
        with tempfile.TemporaryDirectory() as d:
            chemin = Path(d) / "ui.json"
            chemin.write_text(json.dumps({"nodes": [], "links": []}), encoding="utf-8")
            with self.assertRaises(wfm.ErreurWorkflow) as ctx:
                wfm.charger(chemin)
            self.assertIn("Export (API)", str(ctx.exception))


def png(largeur: int, hauteur: int) -> bytes:
    tampon = io.BytesIO()
    Image.new("RGB", (largeur, hauteur), (40, 90, 160)).save(tampon, "PNG")
    return tampon.getvalue()


class TestSortie(unittest.TestCase):
    def test_jpg_et_metadonnees(self):
        with tempfile.TemporaryDirectory() as d:
            chemin = Path(d) / "slide_09.jpg"
            meta = {"slide": 9, "prompt": "même graine, rendus à 1, 2, 4 et 8 pas", "seed": 123}
            enregistrer_jpg(png(1296, 1616), chemin, 1664, 2080, meta)
            with Image.open(chemin) as image:
                self.assertEqual((image.format, image.size), ("JPEG", (1664, 2080)))
                exif = image.getexif()
                self.assertIn(0x9C9F, exif)
            self.assertEqual(lire_metadonnees(chemin), meta)
            self.assertFalse(list(Path(d).glob("*.tmp")))


class FauxComfy(BaseHTTPRequestHandler):
    """Imite /api/v2/jobs, /api/v2/assets/{id}/content (302) et une URL signée."""

    etat: dict = {}

    def log_message(self, *args):
        pass

    def _json(self, code, corps):
        donnees = json.dumps(corps).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(donnees)))
        self.end_headers()
        self.wfile.write(donnees)

    def _authentifie(self):
        ok = self.headers.get("Authorization") == "Bearer cle-de-test"
        if not ok:
            self._json(401, {"error": {"code": "unauthorized", "message": "bad key"}})
        return ok

    def do_POST(self):
        if not self._authentifie():
            return
        corps = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        e = FauxComfy.etat
        e["n"] = e.get("n", 0) + 1
        job = f"job-{e['n']}"
        latent = corps["workflow"]["62:34"]["inputs"]
        texte = corps["workflow"]["62:27"]["inputs"]["text"]
        e.setdefault("jobs", {})[job] = {
            "taille": (latent["width"], latent["height"]),
            "lectures": 0,
            "echec": "ECHEC" in texte,
        }
        e.setdefault("prompts", []).append(texte)
        self._json(201, {"id": job, "status": "queued"})

    def do_GET(self):
        e = FauxComfy.etat
        base = f"http://127.0.0.1:{self.server.server_port}"
        if self.path.startswith("/signed/"):
            e.setdefault("auth_sur_url_signee", []).append(self.headers.get("Authorization"))
            job = self.path.split("/")[2].split("?")[0]
            donnees = png(*e["jobs"][job]["taille"])
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(donnees)))
            self.end_headers()
            self.wfile.write(donnees)
            return
        if not self._authentifie():
            return
        if self.path.startswith("/api/v2/jobs/"):
            job = self.path.rsplit("/", 1)[1]
            info = e["jobs"][job]
            info["lectures"] += 1
            if info["lectures"] == 1:
                return self._json(200, {"id": job, "status": "running", "progress": {"value": 4, "max": 8}})
            if info["echec"]:
                return self._json(200, {"id": job, "status": "failed", "error": {"code": "invalid_workflow", "message": "boom"}})
            return self._json(200, {
                "id": job,
                "status": "succeeded",
                "outputs": [{"id": job, "node_id": "63", "type": "image", "name": "z.png",
                             "url": f"{base}/api/v2/assets/{job}/content"}],
            })
        if self.path.startswith("/api/v2/assets/"):
            job = self.path.split("/")[4]
            self.send_response(302)
            self.send_header("Location", f"{base}/signed/{job}?sig=abc")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._json(404, {"error": {"code": "not_found", "message": self.path}})


class TestBoutEnBout(unittest.TestCase):
    def setUp(self):
        FauxComfy.etat = {}
        self.serveur = ThreadingHTTPServer(("127.0.0.1", 0), FauxComfy)
        threading.Thread(target=self.serveur.serve_forever, daemon=True).start()
        self.dossier = tempfile.TemporaryDirectory()
        self.tableau = Path(self.dossier.name) / "tableau.txt"
        self.tableau.write_text(tableau_colle(), encoding="utf-8")

    def tearDown(self):
        self.serveur.shutdown()
        self.serveur.server_close()
        self.dossier.cleanup()

    def lancer(self, *options, cle="cle-de-test"):
        env = dict(os.environ, COMFY_CLOUD_URL=f"http://127.0.0.1:{self.serveur.server_port}",
                   COMFY_CLOUD_API_KEY=cle, PYTHONIOENCODING="utf-8")
        sortie = Path(self.dossier.name) / "images"
        return subprocess.run(
            [sys.executable, str(RACINE / "generer.py"), str(self.tableau), str(sortie), "--oui", *options],
            capture_output=True, text=True, encoding="utf-8", env=env, timeout=120,
        ), sortie

    def test_generation(self):
        resultat, sortie = self.lancer("--slides", "4,11")
        self.assertEqual(resultat.returncode, 0, resultat.stdout + resultat.stderr)
        fichiers = sorted(p.name for p in sortie.glob("*.jpg"))
        self.assertEqual(fichiers, ["slide_04.jpg", "slide_11.jpg"])
        with Image.open(sortie / "slide_04.jpg") as image:
            self.assertEqual(image.size, (2080, 520))
        with Image.open(sortie / "slide_11.jpg") as image:
            self.assertEqual(image.size, (2080, 1170))
        meta = lire_metadonnees(sortie / "slide_11.jpg")
        self.assertEqual(meta["slide"], 11)
        self.assertEqual(meta["prompt"], "two identical portraits side by side · caption seed 42")
        self.assertEqual(meta["description"], "deux images identiques côte à côte, légende « seed 42 »")
        self.assertEqual(FauxComfy.etat["prompts"], ["grille de 9 images générées", "two identical portraits side by side · caption seed 42"])
        self.assertEqual(FauxComfy.etat["auth_sur_url_signee"], [None, None], "la clé ne doit pas partir vers l'URL signée")

        # Deuxième passage : nouvelles versions, rien d'écrasé.
        resultat, _ = self.lancer("--slides", "4")
        self.assertEqual(resultat.returncode, 0, resultat.stdout + resultat.stderr)
        self.assertTrue((sortie / "slide_04_v2.jpg").exists())

    def test_captures_generees_par_defaut(self):
        resultat, sortie = self.lancer()
        self.assertEqual(resultat.returncode, 0, resultat.stdout + resultat.stderr)
        self.assertEqual(
            sorted(p.name for p in sortie.glob("*.jpg")),
            ["slide_01_1.jpg", "slide_01_2.jpg", "slide_04.jpg", "slide_06.jpg", "slide_11.jpg"],
        )

    def test_echec_puis_suite(self):
        texte = tableau_colle().replace("grille de 9 images générées", "ECHEC")
        self.tableau.write_text(texte, encoding="utf-8")
        resultat, sortie = self.lancer("--slides", "4,11")
        self.assertEqual(resultat.returncode, 1)
        self.assertIn("ÉCHEC", resultat.stdout)
        self.assertIn("--slides 4", resultat.stdout)
        self.assertTrue((sortie / "slide_11.jpg").exists(), "une erreur ne doit pas bloquer les lignes suivantes")

    def test_mauvaise_cle(self):
        resultat, _ = self.lancer("--slides", "4,11", cle="fausse")
        self.assertEqual(resultat.returncode, 1)
        self.assertIn("clé API refusée", resultat.stdout)
        self.assertIn("Arrêt", resultat.stdout)
        self.assertEqual(FauxComfy.etat.get("n", 0), 0)


if __name__ == "__main__":
    unittest.main()
