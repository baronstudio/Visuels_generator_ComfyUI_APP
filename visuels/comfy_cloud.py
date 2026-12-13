"""Client minimal pour l'API Comfy Cloud (v2 : /api/v2/jobs).

Doc : https://docs.comfy.org/api-reference/v2/overview
  - POST /api/v2/jobs            {"workflow": <workflow format API>}  -> Job (id, status…)
  - GET  /api/v2/jobs/{id}       -> Job avec status, progress, outputs
  - GET  /api/v2/assets/{id}/content -> 302 vers une URL signée (à lire SANS la clé)
  - POST /api/v2/jobs/{id}/cancel
"""

from __future__ import annotations

import time
import uuid
from typing import Callable

import requests

URL_PAR_DEFAUT = "https://cloud.comfy.org"

STATUTS_SUCCES = {"succeeded", "success", "completed"}
STATUTS_ECHEC = {"failed", "error", "non_retryable_error", "lost", "expired", "canceled", "cancelled"}

MESSAGES_HTTP = {
    401: "clé API refusée : vérifie COMFY_CLOUD_API_KEY dans le fichier .env",
    402: "crédits insuffisants sur ton compte Comfy Cloud",
    403: "accès refusé par Comfy Cloud",
}


class ErreurComfy(Exception):
    def __init__(self, message: str, definitive: bool = False):
        super().__init__(message)
        self.definitive = definitive  # True : inutile de continuer le tableau (clé, crédits…)


def _message_erreur(reponse: requests.Response) -> str:
    try:
        corps = reponse.json()
    except ValueError:
        return (reponse.text or "").strip()[:300]
    erreur = corps.get("error") if isinstance(corps, dict) else None
    if isinstance(erreur, dict):
        texte = f"{erreur.get('code', '')} : {erreur.get('message', '')}".strip(" :")
        details = erreur.get("details")
        if details:
            texte += f" — {details}"
        return texte[:800]
    if erreur:
        return str(erreur)[:800]
    return str(corps)[:300]


class ComfyCloud:
    def __init__(self, cle_api: str, url: str = URL_PAR_DEFAUT, delai_requete: float = 60):
        self.url = url.rstrip("/")
        self.delai_requete = delai_requete
        self.session = requests.Session()
        self._entetes = {"Authorization": f"Bearer {cle_api}"}

    # --- requêtes ---------------------------------------------------------------

    def _requete(self, methode: str, chemin: str, essais: int = 5, **kwargs) -> requests.Response:
        """Requête authentifiée ; patiente et réessaie sur 429 / 503 (Retry-After)."""
        url = chemin if chemin.startswith("http") else f"{self.url}{chemin}"
        entetes = {**self._entetes, **kwargs.pop("headers", {})}
        for essai in range(1, essais + 1):
            try:
                reponse = self.session.request(
                    methode, url, headers=entetes, timeout=self.delai_requete, **kwargs
                )
            except requests.RequestException as e:
                if essai == essais:
                    raise ErreurComfy(f"Comfy Cloud injoignable : {e}") from None
                time.sleep(min(30, 2 * essai))
                continue
            if reponse.status_code in (429, 503) and essai < essais:
                attente = reponse.headers.get("Retry-After", "")
                time.sleep(min(120, int(attente)) if attente.isdigit() else min(60, 5 * essai))
                continue
            return reponse
        raise AssertionError("inaccessible")

    def _verifier(self, reponse: requests.Response, action: str) -> dict:
        if reponse.ok:
            try:
                return reponse.json()
            except ValueError:
                raise ErreurComfy(f"{action} : réponse inattendue de Comfy Cloud") from None
        code = reponse.status_code
        detail = _message_erreur(reponse)
        message = MESSAGES_HTTP.get(code, f"{action} : erreur HTTP {code}")
        if detail and code not in (401,):
            message += f" ({detail})"
        raise ErreurComfy(message, definitive=code in MESSAGES_HTTP)

    # --- jobs -------------------------------------------------------------------

    def soumettre(self, workflow: dict) -> str:
        reponse = self._requete(
            "POST",
            "/api/v2/jobs",
            json={"workflow": workflow},
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        job = self._verifier(reponse, "envoi du workflow")
        job_id = job.get("id") or job.get("prompt_id")
        if not job_id:
            raise ErreurComfy(f"envoi du workflow : pas d'identifiant de job dans la réponse ({job})")
        return str(job_id)

    def etat(self, job_id: str) -> dict:
        return self._verifier(self._requete("GET", f"/api/v2/jobs/{job_id}"), "suivi du job")

    def annuler(self, job_id: str) -> None:
        try:
            self._requete("POST", f"/api/v2/jobs/{job_id}/cancel", essais=2, json={})
        except ErreurComfy:
            pass

    def attendre(
        self,
        job_id: str,
        delai_max: float,
        intervalle: float = 2.0,
        suivi: Callable[[dict], None] | None = None,
    ) -> dict:
        """Interroge le job jusqu'à ce qu'il soit terminé ; renvoie le job réussi."""
        fin = time.monotonic() + delai_max
        while True:
            job = self.etat(job_id)
            statut = str(job.get("status", "")).lower()
            if suivi:
                suivi(job)
            if statut in STATUTS_SUCCES:
                return job
            if statut in STATUTS_ECHEC:
                raise ErreurComfy(f"génération {statut} : {_resume_erreur_job(job)}")
            if time.monotonic() > fin:
                self.annuler(job_id)
                raise ErreurComfy(f"délai dépassé ({int(delai_max // 60)} min) : job annulé")
            time.sleep(intervalle)

    # --- images d'entrée ----------------------------------------------------------

    def envoyer_image(self, contenu: bytes, nom: str, type_mime: str = "image/png") -> dict:
        """Envoie une image (POST /api/v2/assets) et renvoie la référence à placer dans un LoadImage."""
        parties = [  # les métadonnées avant le fichier : Comfy Cloud ignore ce qui suit le fichier
            ("content_type", (None, type_mime)),
            ("file_path", (None, nom)),
            ("file", (nom, contenu, type_mime)),
        ]
        reponse = self._requete(
            "POST", "/api/v2/assets", files=parties, headers={"Idempotency-Key": str(uuid.uuid4())}
        )
        asset = self._verifier(reponse, f"envoi de l'image {nom}")
        if not asset.get("id"):
            raise ErreurComfy(f"envoi de l'image {nom} : pas d'identifiant dans la réponse")
        return {"__type": "core/ASSET", "info": {"id": asset["id"]}}

    # --- sorties ----------------------------------------------------------------

    @staticmethod
    def images_du_job(job: dict, noeud_sortie: str | None = None) -> list[dict]:
        sorties = job.get("outputs") or []
        if isinstance(sorties, dict):  # tolérance : sorties groupées par nœud
            sorties = [dict(s, node_id=n) for n, liste in sorties.items() for s in (liste or [])]
        images = [
            s
            for s in sorties
            if isinstance(s, dict)
            and (s.get("type") == "image" or str(s.get("content_type", "")).startswith("image/"))
        ]
        if noeud_sortie:
            du_noeud = [s for s in images if str(s.get("node_id")) == str(noeud_sortie)]
            if du_noeud:
                return du_noeud
        return images

    def telecharger(self, sortie: dict) -> bytes:
        """Télécharge une sortie. La clé n'est jamais envoyée à l'URL signée de stockage."""
        url = sortie.get("url") or f"{self.url}/api/v2/assets/{sortie['id']}/content"
        if not url.startswith(self.url + "/"):
            url = f"{self.url}/api/v2/assets/{sortie['id']}/content"  # la clé ne part que vers l'API
        reponse = self._requete("GET", url, allow_redirects=False)
        if reponse.is_redirect or reponse.status_code in (301, 302, 303, 307, 308):
            adresse = reponse.headers.get("Location")
            if not adresse:
                raise ErreurComfy("téléchargement : redirection sans adresse")
            try:
                signee = requests.get(adresse, timeout=max(120, self.delai_requete))
            except requests.RequestException as e:
                raise ErreurComfy(f"téléchargement impossible : {e}") from None
            if not signee.ok:
                raise ErreurComfy(f"téléchargement : erreur HTTP {signee.status_code}")
            return signee.content
        if reponse.ok:
            return reponse.content
        self._verifier(reponse, "téléchargement")
        raise AssertionError("inaccessible")


def _resume_erreur_job(job: dict) -> str:
    erreur = job.get("error") or {}
    if not isinstance(erreur, dict):
        return str(erreur)[:500]
    morceaux = [erreur.get("code"), erreur.get("message")]
    if erreur.get("class_type") or erreur.get("node_id"):
        morceaux.append(f"nœud {erreur.get('node_id', '?')} {erreur.get('class_type', '')}".strip())
    if erreur.get("node_errors"):
        morceaux.append(str(erreur["node_errors"])[:400])
    texte = " — ".join(str(m) for m in morceaux if m)
    return texte or "aucun détail fourni"


def progression(job: dict) -> str:
    """Texte court décrivant l'avancement d'un job (format de `progress` toléré)."""
    statut = str(job.get("status", "?"))
    position = job.get("queue_position")
    if statut == "queued" and isinstance(position, int):
        return f"en file d'attente (position {position})"
    avance = job.get("progress")
    if isinstance(avance, dict):
        valeur, maximum = avance.get("value"), avance.get("max")
        if isinstance(valeur, (int, float)) and isinstance(maximum, (int, float)) and maximum:
            return f"{statut} {int(100 * valeur / maximum)} %"
        fraction = avance.get("fraction") or avance.get("percent")
        if isinstance(fraction, (int, float)):
            pourcent = fraction * 100 if fraction <= 1 else fraction
            return f"{statut} {int(pourcent)} %"
    elif isinstance(avance, (int, float)):
        pourcent = avance * 100 if avance <= 1 else avance
        return f"{statut} {int(pourcent)} %"
    return statut
