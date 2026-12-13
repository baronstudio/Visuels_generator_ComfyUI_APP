"""Chaque atelier produit un workflow conforme aux nœuds de Comfy Cloud (tests/noeuds_cloud.json).

noeuds_cloud.json est extrait de GET /api/object_info : nœuds utilisés, entrées requises et
facultatives, valeurs permises (modèles, LoRA, samplers…), bornes numériques.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

RACINE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RACINE))

from visuels import ateliers as atl  # noqa: E402
from visuels import workflow as wfm  # noqa: E402

SPECS = json.loads((Path(__file__).parent / "noeuds_cloud.json").read_text(encoding="utf-8"))
CONFIG = json.loads((RACINE / "config.json").read_text(encoding="utf-8"))
WF = wfm.charger(RACINE / "WFs" / "IMAGES_Illustations_Support_Cours.json")
NOEUDS = wfm.trouver_noeuds(WF)
ASSET = {"__type": "core/ASSET", "info": {"id": "00000000-0000-0000-0000-000000000000"}}


def erreurs_workflow(wf: dict) -> list[str]:
    erreurs = []
    for id_, noeud in wf.items():
        classe = noeud.get("class_type")
        spec = SPECS.get(classe)
        if spec is None:
            erreurs.append(f"{id_} : classe inconnue {classe}")
            continue
        entrees = noeud.get("inputs", {})
        for nom, s in spec["entrees"].items():
            if s["requis"] and nom not in entrees:
                erreurs.append(f"{id_} {classe} : entrée requise manquante « {nom} »")
        for nom, valeur in entrees.items():
            s = spec["entrees"].get(nom)
            if s is None:
                erreurs.append(f"{id_} {classe} : entrée inconnue « {nom} »")
                continue
            if isinstance(valeur, list):  # lien [nœud, sortie]
                source = wf.get(str(valeur[0]))
                if source is None:
                    erreurs.append(f"{id_} {classe}.{nom} : lien vers un nœud absent {valeur[0]}")
                elif valeur[1] >= len(SPECS.get(source["class_type"], {}).get("sorties") or [None]):
                    erreurs.append(f"{id_} {classe}.{nom} : sortie {valeur[1]} inexistante sur {source['class_type']}")
                continue
            if isinstance(valeur, dict):  # référence d'image envoyée (core/ASSET)
                if valeur.get("__type") != "core/ASSET" or nom != "image":
                    erreurs.append(f"{id_} {classe}.{nom} : objet inattendu {valeur}")
                continue
            if "choix" in s and valeur not in s["choix"]:
                erreurs.append(f"{id_} {classe}.{nom} : valeur « {valeur} » absente de Comfy Cloud")
            if isinstance(valeur, (int, float)) and not isinstance(valeur, bool):
                if "min" in s and valeur < s["min"] or "max" in s and valeur > s["max"]:
                    erreurs.append(f"{id_} {classe}.{nom} : {valeur} hors bornes [{s.get('min')}, {s.get('max')}]")
    return erreurs


def demande(atelier: str, **autres) -> atl.Demande:
    valeurs = dict(
        atelier=atelier, prompt="the lantern at night", seed=42, nom="slide_01", image=ASSET,
        legende="IA Generated_FLUX.2 klein 4B_2026_@tech4art Conseil",
    )
    valeurs.update(autres)
    return atl.Demande(**valeurs)


class TestAteliers(unittest.TestCase):
    def verifier(self, d: atl.Demande) -> tuple[dict, dict]:
        wf, sorties = atl.construire(d, WF, NOEUDS)
        self.assertEqual(erreurs_workflow(wf), [], f"atelier {d.atelier}")
        for noeud in sorties:
            self.assertEqual(wf[noeud]["class_type"], "SaveImage")
        return wf, sorties

    def classes(self, wf: dict) -> list[str]:
        return [n["class_type"] for n in wf.values()]

    def test_texte_image_et_lora(self):
        wf, _ = self.verifier(demande("texte_image", image=None, legende="", largeur=1024, hauteur=1024,
                                      reglages={"steps": 8, "cfg": 1.0}))
        self.assertNotIn("LoraLoaderModelOnly", self.classes(wf))
        wf, _ = self.verifier(demande("texte_image", image=None, legende="", lora="pixel_art_style_z_image_turbo.safetensors",
                                      lora_poids=0.5, reglages={"steps": 8}))
        self.assertEqual(wf["62:35"]["inputs"]["model"], ["lora_style", 0], "le LoRA passe entre le modèle et l'échantillonneur")
        self.assertEqual(wf["lora_style"]["inputs"]["strength_model"], 0.5)

    def test_tous_les_loras_de_la_config_existent(self):
        disponibles = set(SPECS["LoraLoaderModelOnly"]["entrees"]["lora_name"]["choix"])
        self.assertEqual([l for l in CONFIG["loras_style"] if l not in disponibles], [])

    def test_edition_klein(self):
        wf, _ = self.verifier(demande("edition_klein"))
        self.assertIn("ReferenceLatent", self.classes(wf))
        self.assertEqual(next(n for n in wf.values() if n["class_type"] == "LoadImage")["inputs"]["image"], ASSET)
        self.assertEqual(next(n for n in wf.values() if n["class_type"] == "RandomNoise")["inputs"]["noise_seed"], 42)
        self.assertEqual(wf[atl.NOEUD_SORTIE]["inputs"]["images"][0], next(i for i, n in wf.items() if n["class_type"] == "TextOverlay"))

    def test_edition_angles_relight(self):
        for atelier, attendu in (("edition_qwen", []), ("angles_qwen", [atl.LORA_ANGLES[0]]), ("relight_qwen", [atl.LORA_RELIGHT[0]])):
            wf, _ = self.verifier(demande(atelier))
            loras = [n["inputs"]["lora_name"] for n in wf.values() if n["class_type"] == "LoraLoaderModelOnly"]
            for nom in attendu:
                self.assertIn(nom, loras, atelier)
        prompts = [n["inputs"]["prompt"] for n in wf.values() if n["class_type"] == "TextEncodeQwenImageEditPlus"]
        self.assertTrue(any(p.startswith(atl.DECLENCHEUR_RELIGHT) for p in prompts), "mot déclencheur du LoRA Relight")

    def test_inpaint_masque_auto_et_fourni(self):
        wf, sorties = self.verifier(demande("inpaint_qwen", cible_masque="rock", denoise=0.6))
        self.assertIn("SAM2Segment", self.classes(wf))
        self.assertEqual(set(sorties.values()), {"", "masque"})
        ksampler = next(n for n in wf.values() if n["class_type"] == "KSampler")
        self.assertEqual(ksampler["inputs"]["denoise"], 0.6)
        wf, _ = self.verifier(demande("inpaint_qwen", masque=ASSET, denoise=1.0))
        self.assertNotIn("SAM2Segment", self.classes(wf))
        self.assertIn("ImageToMask", self.classes(wf))

    def test_le_controle_detecte_les_erreurs(self):
        wf, _ = atl.construire(demande("edition_qwen"), WF, NOEUDS)
        casse = json.loads(json.dumps(wf))
        ks = next(i for i, n in casse.items() if n["class_type"] == "KSampler")
        del casse[ks]["inputs"]["seed"]  # entrée requise manquante
        casse[ks]["inputs"]["sampler_name"] = "inexistant"  # valeur hors liste
        casse[ks]["inputs"]["denoise"] = 3.0  # hors bornes
        unet = next(i for i, n in casse.items() if n["class_type"] == "UNETLoader")
        casse[unet]["inputs"]["unet_name"] = "modele_absent.safetensors"
        casse["x"] = {"class_type": "VAEDecode", "inputs": {"samples": ["absent", 0], "vae": [unet, 5], "bidon": 1}}
        texte = "\n".join(erreurs_workflow(casse))
        for attendu in ("« seed »", "« inexistant »", "hors bornes", "modele_absent", "nœud absent", "sortie 5", "« bidon »"):
            self.assertIn(attendu, texte)

    def test_legende(self):
        self.assertEqual(
            atl.legende("Z-Image Turbo", "FLUX.2 klein 4B", WF), "IA Generated_FLUX.2 klein 4B_2026_@tech4art Conseil"
        )


if __name__ == "__main__":
    unittest.main()
