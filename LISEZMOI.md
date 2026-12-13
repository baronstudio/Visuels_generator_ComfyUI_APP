# Visuels generator ComfyUI

Génère dans **Comfy Cloud** les images d'une liste de production (document Word), avec le
workflow `WFs/IMAGES_Illustations_Support_Cours.json`, et les enregistre en PNG dans le
dossier de ton choix. Glisser une image dans ComfyUI recharge le workflow avec ses réglages. La colonne « Réglages » du document (graines, pas, sampler, arrêt du
débruitage…) est lue par **Claude** (API Anthropic), qui en tire les variantes à générer.

## Première fois

Ouvre le fichier `.env` du projet et colle tes deux clés après les signes `=` :

```
COMFY_CLOUD_API_KEY=comfyui-xxxxxxxx
ANTHROPIC_API_KEY=sk-ant-xxxxxxxx
```

- Clé Comfy Cloud : https://platform.comfy.org/profile/api-keys (abonnement Comfy Cloud actif requis).
- Clé Anthropic : https://console.anthropic.com → API Keys. Un document coûte quelques
  centimes ; l'interprétation est ensuite gardée en cache (voir plus bas).

Ce fichier reste sur ta machine ; ne le partage pas. L'environnement Python (`.venv`)
s'installe tout seul au premier lancement.

## Lancer une génération

Depuis le dossier du projet, dans PowerShell :

```powershell
.\generer.bat "C:\chemin\Liste_Images_Seance-1.docx" "C:\chemin\illustrations"
```

L'app lit le document, fait interpréter la colonne « Réglages » par Claude, affiche le plan
(chaque fichier, ses réglages, ce qui reste à faire à la main), puis demande confirmation
avant d'envoyer quoi que ce soit à Comfy Cloud. Les images sont générées une par une.

| Option | Effet |
|---|---|
| `--simulation` | affiche le plan sans rien envoyer à Comfy Cloud (Claude est appelé, une fois) |
| `--slides 4,9` | ne génère que les images de ces slides |
| `--tout` | génère aussi les lignes ignorées (captures sans prompt : l'IA imite l'interface d'après la description) |
| `--entrees "C:\…"` | dossier supplémentaire où chercher les images d'entrée et les masques |
| `--sans-claude` | n'appelle pas Claude : une image par ligne, colonne « Réglages » ignorée |
| `--reinterpreter` | redemande l'interprétation à Claude au lieu de reprendre le cache |
| `--oui` | lance sans demander confirmation |

`Ctrl+C` pendant une génération annule le job en cours sur Comfy Cloud et arrête l'app.

## Le document Word

Des paragraphes d'introduction, puis un tableau. L'en-tête doit contenir au moins
**Slide** et **Prompt** ; les colonnes reconnues, dans n'importe quel ordre :

| Colonne | Contenu | Utilisation |
|---|---|---|
| N° | numéro de ligne | affichage |
| Slide · format | `Slide 4 · Bandeau · 16:4` | numéro de slide, type, ratio |
| Type | Génération IA, Capture, Capture + génération… | affichage |
| Image attendue | description pour toi | envoyée à Claude comme contexte |
| Prompt (EN) | prompt envoyé au modèle | `— (capture d'écran, pas de prompt)` ou vide = ligne ignorée |
| Réglages et assemblage | texte libre | lu par Claude |

- **L'introduction compte** : Claude y lit les réglages par défaut (« graine 42 sauf mention
  contraire, 1024 × 1024, CFG 1 »). Ce que le document ne précise pas reprend les réglages
  du workflow (8 pas, res_multistep, simple).
- **Variantes** : « Graines 1 à 9 » donne 9 images (`slide_04_graine-1.png` … `graine-9`),
  « steps 1, 2, 4, 8 » en donne 4, une grille 3 × 3 en donne 9, chacune ne changeant que
  son paramètre. « Arrêt aux pas 1, 2, 4… (end_at_step) » passe le KSampler en
  KSampler (Advanced), bruit restant conservé.
- **Ce que l'app ne fait pas** : assemblage des planches, légendes, annotations, captures
  d'écran. Le plan l'affiche pour chaque ligne (« à la main : … »).
- **Images identiques** : même prompt + mêmes réglages = même image. Elle n'est générée
  qu'une fois et enregistrée sous chaque nom concerné (ex. slide 1, slide 11 et l'étape 8
  de la slide 6, toutes en graine 42 / 8 pas). Moins de crédits consommés.

## Les ateliers : texte → image et édition d'images

Pour chaque image, Claude choisit l'atelier d'après la ligne (modèle ou workflow nommé,
image d'entrée, masque, LoRA…). L'app construit elle-même le workflow de l'atelier, avec
les modèles et réglages de tes workflows (`ComfyUI_WF`) :

| Atelier | Pour | Modèles (Comfy Cloud) |
|---|---|---|
| `texte_image` | image créée à partir du prompt, LoRA de style en option (poids réglable) | le WF du projet (Z-Image Turbo) + un LoRA de `loras_style` |
| `edition_klein` | éditer une image d'entrée par une phrase (« FLUX.2 [klein] 4B ») | flux-2-klein-4b-fp8, 4 pas |
| `edition_qwen` | idem avec Qwen-Image-Edit | qwen_image_edit_2511 + Lightning 4 pas |
| `angles_qwen` | même sujet sous un autre angle (`<sks> front-right quarter view…`) | Qwen-Image-Edit-2511 + LoRA multiple-angles (0,9) |
| `relight_qwen` | nouvel éclairage décrit par un prompt (comme ton `Qwen_relight`) | Qwen-Image-Edit-2509 + LoRA Relight + Lightning |
| `inpaint_qwen` | modifier une seule zone, denoise réglable | Qwen-Image-Edit-2511 + masque |

- **Image d'entrée** : le nom écrit dans le document (« Entrée : slide_01.jpg ») est cherché
  dans le dossier du document et ses sous-dossiers (`DECK1`…), jamais dans le dossier de
  sortie. Le PNG du même nom est préféré au JPG. Autres dossiers : `--entrees "C:\…"` ou
  `dossiers_entrees` dans `config.json`. Le plan affiche le fichier retenu.
- **Masque (inpainting)** : sans masque fourni, l'app détecte la zone d'après le nom anglais
  d'un objet (GroundingDINO + SAM 2.1 sur Comfy Cloud) : « rock » isole bien le piédestal. Le
  détecteur trouve des objets entiers, pas des parties : « flame » masque toute la lanterne.
  Pour une zone précise, dépose un masque peint à côté du document, nommé d'après la slide :
  `slide_13_masque.png`. Blanc sur noir (blanc = zone à modifier), ou une image dont la zone
  est transparente (comme le MaskEditor de ComfyUI). Il est redimensionné à l'image d'entrée
  et prend le pas sur la détection automatique.
  À chaque inpainting, l'app enregistre aussi `…_masque.png` : la zone en rouge sur l'image.
- **Légende IA** : celle de ton WF (« IA Generated_Z-Image Turbo_2026_@tech4art Conseil »),
  avec le nom du moteur de l'atelier (« … FLUX.2 klein 4B … »).
- **Avant / après** : l'image d'origine d'un diptyque n'est pas régénérée ; seule l'image
  nouvelle l'est. Le plan rappelle l'assemblage à faire à la main.
- Ce qu'aucun atelier ne sait faire (upscale, reprise des images d'une autre slide…) est
  marqué `x` dans le plan, avec la raison.

Le format texte des premières versions (`.txt`, une ligne `Slide · ratio · description ·
prompt : … · source : …`) reste accepté : voir [exemples/tableau_exemple.txt](exemples/tableau_exemple.txt).

## Les fichiers produits

- `slide_09.png` : ligne à une seule image ; recadrée au format de la slide et agrandie à
  2080 px de grand côté (4:5 → 1664×2080, 16:9 → 2080×1170).
- `slide_04_graine-3.png` : variante ; gardée à sa taille de génération (1024×1024 par
  défaut), puisque c'est une vignette que tu assembles ensuite.
- `slide_01_1.png`, `slide_01_2.png` : plusieurs lignes pour la même slide.
- Si le fichier existe déjà, une nouvelle version est créée : `slide_04_v2.png`, `_v3`…

**Graphe ComfyUI** : chaque PNG garde le workflow exact qui l'a produit (champ `prompt` écrit
par ComfyUI : prompt, graine, pas, sampler, taille, KSampler Advanced…). Glisse le PNG dans
ComfyUI pour le recharger. Comme le workflow est envoyé au format API, ComfyUI recrée les
nœuds et les liens mais les place automatiquement : pas de groupes, ni de disposition d'origine.
Une image recadrée garde le graphe de l'image générée (avant recadrage).

Chaque PNG contient aussi nos informations (champ `visuels` : slide, variante, réglages,
date, identifiant du job). L'Explorateur Windows ne les affiche pas pour un PNG.

**Récupérer les PNG d'images produites en JPG** : tant que les jobs sont conservés sur
Comfy Cloud (environ 30 jours), cette commande retélécharge le PNG d'origine de chaque JPG
du dossier, sans rien régénérer ni consommer de crédit. Les PNG sont enregistrés à côté
des JPG, qui ne sont pas modifiés :

```powershell
.\.venv\Scripts\python.exe recuperer_png.py "C:\chemin\dossier_des_jpg"
```

Pour des fichiers plus légers sans graphe, mets `"format_sortie": "jpg"` dans `config.json` :
les informations sont alors lisibles dans l'Explorateur (clic droit → Propriétés → Détails).

## Cache de l'interprétation

L'interprétation de Claude est gardée dans `.cache/interpretations/`. Relancer le même
document (même pour `--slides 4`) ne rappelle pas Claude. Si tu modifies une ligne du
tableau, seule une nouvelle interprétation est demandée. `--reinterpreter` force un nouvel
appel.

## Réglages : `config.json`

| Clé | Rôle |
|---|---|
| `workflow` | WF au format API (menu Workflow → Export (API) dans ComfyUI) |
| `cote_finale_px` | grand côté des images uniques (2080) |
| `megapixels_max_generation` | taille de génération quand Claude n'est pas utilisé (`.txt`, `--sans-claude`) |
| `style_debut`, `style_fin` | texte ajouté avant / après chaque prompt |
| `ratio_par_defaut` | ratio quand la ligne n'en a pas |
| `ignorer_si_source_contient` | `.txt` : mots de la source qui font ignorer une ligne, ex. `["captur"]` |
| `prefixe_fichier` | `slide_` |
| `format_sortie` | `png` (graphe ComfyUI conservé) ou `jpg` (plus léger, sans graphe) |
| `qualite_jpg` | qualité des JPG (95) |
| `delai_max_minutes_par_image` | au-delà, le job est annulé et l'app passe à la suite |
| `noeuds` | ids des nœuds à piloter ; vides = détection automatique (prompt, taille, seed, Save Image) |

Changer de WF : exporte-le au format API, dépose-le dans `WFs/` et indique son nom dans
`workflow`. Il doit contenir un seul KSampler et un seul Save Image, sinon renseigne `noeuds`.

## Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Les tests tournent hors ligne, contre un faux Comfy Cloud et un faux Claude locaux : ils
ne consomment aucun crédit.

## API utilisées

- Comfy Cloud API v2 (https://docs.comfy.org/api-reference/v2/overview) : `POST /api/v2/jobs`,
  `GET /api/v2/jobs/{id}`, `GET /api/v2/assets/{id}/content` (redirection vers une URL signée,
  téléchargée sans la clé), `POST /api/v2/jobs/{id}/cancel`.
- API Anthropic, modèle `claude-opus-5-5`, sortie JSON structurée (`output_config.format`),
  avec repli automatique côté serveur si le modèle refuse (`fallbacks: "default"`).
