"""Tests hors ligne du parcours .docx : lecture Word, interprétation par Claude (faux serveur), variantes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from docx import Document
from PIL import Image

RACINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RACINE))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_app import FauxComfy  # noqa: E402
from visuels import interpretation as itp  # noqa: E402
from visuels import workflow as wfm  # noqa: E402
from visuels.document_docx import lire_docx  # noqa: E402
from visuels.image_sortie import graphe_comfyui, lire_metadonnees  # noqa: E402

PROMPT = "Stylized game asset concept art of an old brass explorer's lantern"
LIGNES_DOC = [
    ("1", "Slide 1 · Héros · 4:5", "Capture + génération", "Capture de la toile", PROMPT, "Générer l'image puis capturer la toile. Recadrer en 4:5."),
    ("2", "Slide 4 · Bandeau · 16:4", "Génération IA", "Grille de 3 images", PROMPT, "Graines 1 à 3, assembler en ligne."),
    ("3", "Slide 12 · Ouverture de chapitre · 1:1", "Capture", "Gros plan sur 3 nœuds", "— (capture d'écran, pas de prompt)", "Zoom 150 %"),
    ("4", "Slide 11 · Illustration · 16:9", "Génération IA", "Deux images identiques", PROMPT, "Graine 42 fixed, lancer deux fois."),
    ("5", "Slide 6 · Ouverture de chapitre · 1:1", "Génération IA", "Débruitage", PROMPT, "KSampler Advanced, 8 pas, arrêt aux pas 2 et 8."),
]

DEFAUTS = {"seed": 42, "steps": 8, "cfg": 1, "sampler_name": "res_multistep", "scheduler": "simple", "width": 1024, "height": 1024}


def variante(etiquette: str, **modifs) -> dict:
    return {"etiquette": etiquette, **DEFAUTS, "end_at_step": 0, **modifs}


REPONSE_CLAUDE = {
    "defauts": DEFAUTS,
    "lignes": [
        {"numero": 1, "variantes": [variante("")], "a_faire_a_la_main": "Capturer la toile, recadrer en 4:5."},
        {"numero": 2, "variantes": [variante(f"graine-{i}", seed=i) for i in (1, 2, 3)], "a_faire_a_la_main": "Assembler en ligne."},
        {"numero": 4, "variantes": [variante("lancement-1"), variante("lancement-2")], "a_faire_a_la_main": "Légender « seed 42 »."},
        {"numero": 5, "variantes": [variante("etape-2", end_at_step=2), variante("etape-8", end_at_step=8)], "a_faire_a_la_main": "Mosaïque."},
    ],
}


def creer_docx(chemin: Path) -> None:
    doc = Document()
    doc.add_heading("Liste des images à produire — Séance test", 0)
    doc.add_paragraph("Réglages par défaut : CFG 1, graine 42 sauf mention contraire, 1024 × 1024.")
    tableau = doc.add_table(rows=1, cols=6)
    for cellule, titre in zip(tableau.rows[0].cells, ["N°", "Slide · format", "Type", "Image attendue", "Prompt (EN)", "Réglages et assemblage"]):
        cellule.text = titre
    for valeurs in LIGNES_DOC:
        for cellule, valeur in zip(tableau.add_row().cells, valeurs):
            cellule.text = valeur
    doc.add_paragraph("Vert : image à générer. Gris : capture d'écran.")
    doc.save(str(chemin))


class TestLectureDocx(unittest.TestCase):
    def test_lecture(self):
        with tempfile.TemporaryDirectory() as d:
            chemin = Path(d) / "liste.docx"
            creer_docx(chemin)
            intro, lignes = lire_docx(chemin)
        self.assertIn("graine 42", intro)
        self.assertEqual([l.slide for l in lignes], [1, 4, 12, 11, 6])
        heros, bandeau, capture, _, _ = lignes
        self.assertEqual((heros.type, heros.ratio_texte, heros.nature), ("Héros", "4:5", "Capture + génération"))
        self.assertEqual(heros.prompt, PROMPT)
        self.assertFalse(heros.ignoree, "« Capture + génération » a un prompt : on génère")
        self.assertEqual(bandeau.reglages, "Graines 1 à 3, assembler en ligne.")
        self.assertTrue(capture.ignoree)
        self.assertIn("pas de prompt", capture.raison_ignoree)
        self.assertEqual(capture.ratio_texte, "1:1")


class FauxClient:
    """Imite anthropic.Anthropic().beta.messages.stream(...) et get_final_message()."""

    def __init__(self, reponse: dict, stop_reason: str = "end_turn"):
        self.appels = []
        outer = self

        class Flux:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def get_final_message(self):
                bloc = type("Bloc", (), {"type": "text", "text": json.dumps(reponse)})()
                return type("Message", (), {"stop_reason": stop_reason, "content": [bloc]})()

        class Messages:
            def stream(self, **kwargs):
                outer.appels.append(kwargs)
                return Flux()

        self.beta = type("Beta", (), {"messages": Messages()})()


class TestInterpretation(unittest.TestCase):
    def lignes(self):
        d = tempfile.mkdtemp()
        chemin = Path(d) / "liste.docx"
        creer_docx(chemin)
        intro, lignes = lire_docx(chemin)
        return intro, [l for l in lignes if not l.ignoree]

    def test_variantes_validees_et_cache(self):
        intro, lignes = self.lignes()
        base = {"seed": 123, "steps": 8, "cfg": 1, "sampler_name": "res_multistep", "scheduler": "simple", "width": 720, "height": 1024}
        reponse = json.loads(json.dumps(REPONSE_CLAUDE))
        reponse["lignes"][1]["variantes"][0]["width"] = 5000  # hors bornes : ramené à 2048
        reponse["lignes"][1]["variantes"][1]["sampler_name"] = "inconnu"  # refusé par l'enum : valeur par défaut
        client = FauxClient(reponse)
        with tempfile.TemporaryDirectory() as cache:
            resultat = itp.interpreter(intro, lignes, base, Path(cache), client=client)
            self.assertEqual(len(client.appels), 1)
            appel = client.appels[0]
            self.assertEqual(appel["model"], "claude-opus-5-5")
            self.assertEqual(appel["output_config"]["format"]["type"], "json_schema")
            self.assertEqual(appel["fallbacks"], "default")
            self.assertIn("Graines 1 à 3", appel["messages"][0]["content"])

            self.assertEqual(resultat.defauts["seed"], 42)
            bandeau = resultat.variantes[2]
            self.assertEqual([v.etiquette for v in bandeau], ["graine-1", "graine-2", "graine-3"])
            self.assertEqual([v.reglages["seed"] for v in bandeau], [1, 2, 3])
            self.assertEqual(bandeau[0].reglages["width"], 2048)
            self.assertEqual(bandeau[1].reglages["sampler_name"], "res_multistep")
            etapes = resultat.variantes[5]
            self.assertEqual([v.reglages["end_at_step"] for v in etapes], [2, 0], "arrêt au dernier pas = image complète")
            self.assertEqual(resultat.a_faire[2], "Assembler en ligne.")

            encore = itp.interpreter(intro, lignes, base, Path(cache), client=client)
            self.assertTrue(encore.depuis_cache)
            self.assertEqual(len(client.appels), 1, "le cache évite un second appel")

    def test_refus(self):
        intro, lignes = self.lignes()
        base = {"seed": 1, "steps": 8, "cfg": 1, "sampler_name": "euler", "scheduler": "simple", "width": 1024, "height": 1024}
        with tempfile.TemporaryDirectory() as cache:
            with self.assertRaises(itp.ErreurInterpretation):
                itp.interpreter(intro, lignes, base, Path(cache), client=FauxClient({}, stop_reason="refusal"))


class TestKSamplerAvance(unittest.TestCase):
    def test_conversion(self):
        wf = wfm.charger(RACINE / "WFs" / "IMAGES_Illustations_Support_Cours.json")
        noeuds = wfm.trouver_noeuds(wf)
        copie = wfm.preparer(wf, noeuds, "x", 1024, 1024, 42, "slide_06_etape-2",
                             {"steps": 8, "cfg": 1, "sampler_name": "euler", "scheduler": "simple", "end_at_step": 2})
        noeud = copie["62:3"]
        self.assertEqual(noeud["class_type"], "KSamplerAdvanced")
        entrees = noeud["inputs"]
        self.assertEqual((entrees["noise_seed"], entrees["steps"], entrees["end_at_step"]), (42, 8, 2))
        self.assertEqual(entrees["return_with_leftover_noise"], "enable")
        self.assertEqual(entrees["sampler_name"], "euler")
        self.assertEqual(entrees["model"], ["62:35", 0])
        self.assertNotIn("denoise", entrees)
        self.assertEqual(wf["62:3"]["class_type"], "KSampler", "l'original ne doit pas changer")


class FauxAnthropic(BaseHTTPRequestHandler):
    etat: dict = {}
    reponse: dict = REPONSE_CLAUDE

    def log_message(self, *args):
        pass

    def do_POST(self):
        corps = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FauxAnthropic.etat.setdefault("appels", []).append({"chemin": self.path, "beta": self.headers.get("anthropic-beta"), "corps": corps})
        texte = json.dumps(FauxAnthropic.reponse)
        message = {
            "id": "msg_test", "type": "message", "role": "assistant", "model": corps["model"],
            "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 1},
        }
        evenements = [
            ("message_start", {"type": "message_start", "message": message}),
            ("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}),
            *[("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": texte[i:i + 500]}})
              for i in range(0, len(texte), 500)],
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 10}}),
            ("message_stop", {"type": "message_stop"}),
        ]
        donnees = "".join(f"event: {nom}\ndata: {json.dumps(d)}\n\n" for nom, d in evenements).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(donnees)))
        self.end_headers()
        self.wfile.write(donnees)


class TestBoutEnBoutDocx(unittest.TestCase):
    def setUp(self):
        FauxComfy.etat, FauxAnthropic.etat = {}, {}
        FauxAnthropic.reponse = REPONSE_CLAUDE
        self.serveurs = [ThreadingHTTPServer(("127.0.0.1", 0), FauxComfy), ThreadingHTTPServer(("127.0.0.1", 0), FauxAnthropic)]
        for serveur in self.serveurs:
            threading.Thread(target=serveur.serve_forever, daemon=True).start()
        self.dossier = tempfile.TemporaryDirectory()
        self.liste = Path(self.dossier.name) / "liste.docx"
        creer_docx(self.liste)

    def tearDown(self):
        for serveur in self.serveurs:
            serveur.shutdown()
            serveur.server_close()
        self.dossier.cleanup()

    def lancer(self, *options):
        comfy, claude = (s.server_port for s in self.serveurs)
        env = dict(os.environ, COMFY_CLOUD_URL=f"http://127.0.0.1:{comfy}", COMFY_CLOUD_API_KEY="cle-de-test",
                   ANTHROPIC_BASE_URL=f"http://127.0.0.1:{claude}", ANTHROPIC_API_KEY="cle-anthropic-test",
                   PYTHONIOENCODING="utf-8", VISUELS_CACHE=str(Path(self.dossier.name) / "cache"))
        sortie = Path(self.dossier.name) / "illustrations"
        resultat = subprocess.run(
            [sys.executable, str(RACINE / "generer.py"), str(self.liste), str(sortie), "--oui", *options],
            capture_output=True, text=True, encoding="utf-8", env=env, timeout=180,
        )
        return resultat, sortie

    def test_variantes(self):
        resultat, sortie = self.lancer()
        self.assertEqual(resultat.returncode, 0, resultat.stdout + resultat.stderr)
        fichiers = sorted(p.name for p in sortie.glob("*.png"))
        self.assertEqual(fichiers, [
            "slide_01.png",
            "slide_04_graine-1.png", "slide_04_graine-2.png", "slide_04_graine-3.png",
            "slide_06_etape-2.png", "slide_06_etape-8.png",
            "slide_11_lancement-1.png", "slide_11_lancement-2.png",
        ])
        with Image.open(sortie / "slide_01.png") as image:
            self.assertEqual(image.size, (1664, 2080), "image unique : recadrée au format de la slide")
        with Image.open(sortie / "slide_04_graine-2.png") as image:
            self.assertEqual(image.size, (1024, 1024), "variante : gardée à sa taille de génération")
        meta = lire_metadonnees(sortie / "slide_04_graine-2.png")
        self.assertEqual((meta["seed"], meta["variante"]), (2, "graine-2"))
        # Le PNG garde le graphe ComfyUI de l'image : KSampler (Advanced) arrêté au pas 2.
        sampler = graphe_comfyui(sortie / "slide_06_etape-2.png")["prompt"]["62:3"]
        self.assertEqual((sampler["class_type"], sampler["inputs"]["end_at_step"]), ("KSamplerAdvanced", 2))
        self.assertEqual(graphe_comfyui(sortie / "slide_04_graine-2.png")["prompt"]["62:3"]["inputs"]["seed"], 2)
        self.assertIn("à la main : Assembler en ligne.", resultat.stdout)
        self.assertIn("ignorée", resultat.stdout)

        # 8 images, 5 générations : slide_01, les deux lancements de la slide 11 et l'étape 8
        # de la slide 6 ont le même prompt et les mêmes réglages (graine 42, 8 pas) : une seule image.
        self.assertEqual(FauxComfy.etat["n"], 5)
        self.assertIn("5 génération(s)", resultat.stdout)
        appel = FauxAnthropic.etat["appels"][0]
        self.assertIn("server-side-fallback-2026-07-01", appel["beta"] or "")
        self.assertEqual(appel["corps"]["model"], "claude-opus-5-5")

        # Relance d'une slide : l'interprétation vient du cache, Claude n'est pas rappelé.
        resultat, _ = self.lancer("--slides", "4")
        self.assertEqual(resultat.returncode, 0, resultat.stdout + resultat.stderr)
        self.assertIn("cache", resultat.stdout)
        self.assertEqual(len(FauxAnthropic.etat["appels"]), 1)
        self.assertTrue((sortie / "slide_04_graine-1_v2.png").exists())

    def test_non_realisable_et_prompts_multiples(self):
        """Séance 2 : LoRA (une variante faisable, une non), relight à deux prompts, édition d'image."""
        doc = Document()
        doc.add_paragraph("Sujet commun : la lanterne. Prompts en anglais.")
        tableau = doc.add_table(rows=1, cols=6)
        for cellule, titre in zip(tableau.rows[0].cells, ["N°", "Slide · format", "Type", "Image attendue", "Prompt (EN)", "Réglages et assemblage"]):
            cellule.text = titre
        lignes = [
            ("1", "Slide 5 · Ouverture · 1:1", "Génération IA", "Sans puis avec LoRA", PROMPT, "Graine 42. LoRA de style au poids 1."),
            ("2", "Slide 18 · Ouverture · 1:1", "Génération IA", "Édition par phrase", "Keep the scene. Replace the pedestal with a crate.", "FLUX.2 klein, entrée slide_01.jpg."),
            ("3", "Slide 21 · Illustration · 4:3", "Génération IA", "Deux éclairages", "sunset backlight / night moonlight", "Un prompt par vignette."),
        ]
        for valeurs in lignes:
            for cellule, valeur in zip(tableau.add_row().cells, valeurs):
                cellule.text = valeur
        doc.save(str(self.liste))
        FauxAnthropic.reponse = {
            "defauts": DEFAUTS,
            "lignes": [
                {"numero": 1, "a_faire_a_la_main": "Brancher le LoRA.", "variantes": [
                    variante("sans-lora", prompt="", realisable=True, raison=""),
                    variante("avec-lora", prompt="", realisable=False, raison="demande un LoRA de style"),
                ]},
                {"numero": 2, "a_faire_a_la_main": "Éditer slide_01 dans FLUX.2 klein.", "variantes": [
                    variante("", prompt="", realisable=False, raison="édition d'une image d'entrée (slide_01.jpg)"),
                ]},
                {"numero": 3, "a_faire_a_la_main": "Assembler.", "variantes": [
                    variante("couchant", prompt="sunset backlight", realisable=True, raison=""),
                    variante("nuit", prompt="night moonlight", realisable=True, raison=""),
                ]},
            ],
        }
        resultat, sortie = self.lancer()
        self.assertEqual(resultat.returncode, 0, resultat.stdout + resultat.stderr)
        self.assertEqual(
            sorted(p.name for p in sortie.glob("*.png")),
            ["slide_05_sans-lora.png", "slide_21_couchant.png", "slide_21_nuit.png"],
        )
        self.assertIn("non réalisable — demande un LoRA de style", resultat.stdout)
        self.assertIn("slide_18", resultat.stdout)
        self.assertIn("non réalisable — édition d'une image d'entrée", resultat.stdout)
        self.assertIn("2 image(s) non réalisable(s)", resultat.stdout)
        self.assertEqual(sorted(FauxComfy.etat["prompts"]), sorted([PROMPT, "sunset backlight", "night moonlight"]))
        envoye = FauxAnthropic.etat["appels"][0]["corps"]["messages"][0]["content"]
        self.assertIn("sunset backlight / night moonlight", envoye, "Claude doit voir le prompt de la ligne")

    def test_ateliers_edition(self):
        """Séance 2 : édition klein, LoRA, inpainting à masque automatique, angles, image introuvable."""
        from test_app import png
        from test_ateliers import erreurs_workflow

        racine = Path(self.dossier.name) / "illustrations"
        (racine / "DECK1").mkdir(parents=True)
        (racine / "DECK2").mkdir()
        (racine / "DECK1" / "slide_01.jpg").write_bytes(png(1664, 2080))
        (racine / "DECK1" / "slide_01.png").write_bytes(png(1664, 2080))
        (racine / "DECK2" / "slide_01.png").write_bytes(png(8, 8))  # sortie d'un lancement précédent : à ignorer
        self.liste = racine / "liste.docx"
        doc = Document()
        doc.add_paragraph("Sujet commun : la lanterne de la séance 1 (slide_01.jpg).")
        tableau = doc.add_table(rows=1, cols=6)
        for cellule, titre in zip(tableau.rows[0].cells, ["N°", "Slide · format", "Type", "Image attendue", "Prompt (EN)", "Réglages et assemblage"]):
            cellule.text = titre
        for valeurs in [
            ("1", "Slide 1 · Héros · 4:5", "Génération IA", "Nuit", "Change only the lighting: night.", "Entrée : slide_01.jpg. FLUX.2 [klein] 4B."),
            ("2", "Slide 5 · Ouverture · 1:1", "Génération IA", "Sans / avec LoRA", PROMPT, "LoRA pixel art au poids 1."),
            ("3", "Slide 15 · Illustration · 16:6", "Génération IA", "Denoise", "Replace the pedestal with a crate.", "Masque sur le piédestal, denoise 0,3 / 1,0."),
            ("4", "Slide 22 · Illustration · 4:3", "Génération IA", "Angles", "<sks> right side view / <sks> high-angle", "qwen_modelsheet_rotation."),
            ("5", "Slide 30 · Illustration · 1:1", "Génération IA", "Édition", "Make it red.", "Entrée : introuvable.jpg."),
        ]:
            for cellule, valeur in zip(tableau.add_row().cells, valeurs):
                cellule.text = valeur
        doc.save(str(self.liste))

        def v(etiquette, atelier, **autres):
            base = variante(etiquette, prompt="", realisable=True, raison="", atelier=atelier, image_entree="",
                            cible_masque="", denoise=1.0, lora="", lora_poids=0.0)
            base.update(autres)
            return base

        FauxAnthropic.reponse = {"defauts": DEFAUTS, "lignes": [
            {"numero": 1, "a_faire_a_la_main": "Diptyque.", "variantes": [v("", "edition_klein", image_entree="slide_01.jpg")]},
            {"numero": 2, "a_faire_a_la_main": "Mosaïque.", "variantes": [
                v("sans-lora", "texte_image"),
                v("avec-lora", "texte_image", lora="pixel_art_style_z_image_turbo.safetensors", lora_poids=1.0)]},
            {"numero": 3, "a_faire_a_la_main": "Planche.", "variantes": [
                v("denoise-0.3", "inpaint_qwen", image_entree="slide_01.jpg", cible_masque="stone pedestal", denoise=0.3),
                v("denoise-1.0", "inpaint_qwen", image_entree="slide_01.jpg", cible_masque="stone pedestal", denoise=1.0)]},
            {"numero": 4, "a_faire_a_la_main": "Grille.", "variantes": [
                v("profil", "angles_qwen", image_entree="slide_01.jpg", prompt="<sks> right side view"),
                v("plongee", "angles_qwen", image_entree="slide_01.jpg", prompt="<sks> high-angle")]},
            {"numero": 5, "a_faire_a_la_main": "", "variantes": [v("", "edition_qwen", image_entree="introuvable.jpg")]},
        ]}
        sortie = racine / "DECK2"
        resultat = subprocess.run(  # sortie dans DECK2, à côté de DECK1
            [sys.executable, str(RACINE / "generer.py"), str(self.liste), str(sortie), "--oui"],
            capture_output=True, text=True, encoding="utf-8", timeout=180,
            env=dict(os.environ, COMFY_CLOUD_URL=f"http://127.0.0.1:{self.serveurs[0].server_port}", COMFY_CLOUD_API_KEY="cle-de-test",
                     ANTHROPIC_BASE_URL=f"http://127.0.0.1:{self.serveurs[1].server_port}", ANTHROPIC_API_KEY="cle-anthropic-test",
                     PYTHONIOENCODING="utf-8", VISUELS_CACHE=str(Path(self.dossier.name) / "cache2")),
        )
        self.assertEqual(resultat.returncode, 0, resultat.stdout + resultat.stderr)
        self.assertIn("DECK1/slide_01.png", resultat.stdout, "entrée cherchée hors du dossier de sortie, PNG préféré")
        self.assertIn("image d'entrée introuvable : introuvable.jpg", resultat.stdout)
        self.assertEqual(sorted(p.name for p in sortie.glob("*.png")), [
            "slide_01.png", "slide_01_v2.png",
            "slide_05_avec-lora.png", "slide_05_sans-lora.png",
            "slide_15_denoise-0.3.png", "slide_15_denoise-0.3_masque.png",
            "slide_15_denoise-1.0.png", "slide_15_denoise-1.0_masque.png",
            "slide_22_plongee.png", "slide_22_profil.png",
        ])
        with Image.open(sortie / "slide_01_v2.png") as image:
            self.assertEqual(image.size, (1664, 2080), "image unique : recadrée au format 4:5 de la slide")

        etat = FauxComfy.etat
        self.assertEqual(etat["n_assets"], 1, "slide_01 envoyée une seule fois")
        self.assertTrue(all(etat["assets_ordre_ok"]), "champs du formulaire avant le fichier")
        for wf in etat["workflows"]:
            self.assertEqual(erreurs_workflow(wf), [])
        classes = [sorted({n["class_type"] for n in wf.values()}) for wf in etat["workflows"]]
        self.assertIn("ReferenceLatent", classes[0])
        charge = next(n for n in etat["workflows"][0].values() if n["class_type"] == "LoadImage")
        self.assertEqual(charge["inputs"]["image"], {"__type": "core/ASSET", "info": {"id": "asset-1"}})
        lora = [n["inputs"] for wf in etat["workflows"] for n in wf.values() if n["class_type"] == "LoraLoaderModelOnly"
                and n["inputs"]["lora_name"].startswith("pixel_art")]
        self.assertEqual(len(lora), 1)
        denoises = sorted(n["inputs"]["denoise"] for wf in etat["workflows"] for n in wf.values()
                          if n["class_type"] == "KSampler" and any(m["class_type"] == "SAM2Segment" for m in wf.values()))
        self.assertEqual(denoises, [0.3, 1.0])
        meta = lire_metadonnees(sortie / "slide_15_denoise-0.3.png")
        self.assertEqual((meta["atelier"], meta["masque"], meta["image_entree"]), ("inpaint_qwen", "stone pedestal", "slide_01.png"))

    def test_sans_claude(self):
        resultat, sortie = self.lancer("--sans-claude", "--slides", "4")
        self.assertEqual(resultat.returncode, 0, resultat.stdout + resultat.stderr)
        self.assertEqual(sorted(p.name for p in sortie.glob("*.png")), ["slide_04.png"])
        self.assertNotIn("appels", FauxAnthropic.etat)


if __name__ == "__main__":
    unittest.main()
