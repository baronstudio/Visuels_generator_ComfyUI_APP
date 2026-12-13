# Visuels generator ComfyUI

Génère dans **Comfy Cloud** les images d'une liste de production (document Word), avec le
workflow `WFs/IMAGES_Illustations_Support_Cours.json`, et les enregistre en JPG dans le
dossier de ton choix. La colonne « Réglages » du document (graines, pas, sampler, arrêt du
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
- **Variantes** : « Graines 1 à 9 » donne 9 images (`slide_04_graine-1.jpg` … `graine-9`),
  « steps 1, 2, 4, 8 » en donne 4, une grille 3 × 3 en donne 9, chacune ne changeant que
  son paramètre. « Arrêt aux pas 1, 2, 4… (end_at_step) » passe le KSampler en
  KSampler (Advanced), bruit restant conservé.
- **Ce que l'app ne fait pas** : assemblage des planches, légendes, annotations, captures
  d'écran. Le plan l'affiche pour chaque ligne (« à la main : … »).
- **Images identiques** : même prompt + mêmes réglages = même image. Elle n'est générée
  qu'une fois et enregistrée sous chaque nom concerné (ex. slide 1, slide 11 et l'étape 8
  de la slide 6, toutes en graine 42 / 8 pas). Moins de crédits consommés.

Le format texte des premières versions (`.txt`, une ligne `Slide · ratio · description ·
prompt : … · source : …`) reste accepté : voir [exemples/tableau_exemple.txt](exemples/tableau_exemple.txt).

## Les fichiers produits

- `slide_09.jpg` : ligne à une seule image ; recadrée au format de la slide et agrandie à
  2080 px de grand côté (4:5 → 1664×2080, 16:9 → 2080×1170).
- `slide_04_graine-3.jpg` : variante ; gardée à sa taille de génération (1024×1024 par
  défaut), puisque c'est une vignette que tu assembles ensuite.
- `slide_01_1.jpg`, `slide_01_2.jpg` : plusieurs lignes pour la même slide.
- Si le fichier existe déjà, une nouvelle version est créée : `slide_04_v2.jpg`, `_v3`…

Chaque JPG contient ses informations : slide, variante, prompt, réglages, graine, modèle,
taille, date, identifiant du job. Pour les lire dans l'Explorateur Windows : clic droit →
Propriétés → Détails (Titre, Objet = prompt, Commentaires = toutes les informations).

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
| `qualite_jpg` | 95 |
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
