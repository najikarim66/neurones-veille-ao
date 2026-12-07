"""
Second canal d'alerte : Resend (decision DG 07/12/2026).

Constat : du 01/12 08:00 au 07/12 12:10 UTC, neuf passages VERTS n'ont envoye aucun mail (secret client
Graph perime, HTTP 401) et personne n'a ete prevenu : les trois alertes (echec, silence, garde) passaient
par le MEME canal Microsoft 365. Ce module envoie, par Resend (cle RESEND_API_KEY, expediteur RESEND_FROM
ou onboarding@resend.dev tant que le domaine n'est pas verifie chez Resend), une alerte au DG quand :
  - le mail de synthese n'est pas parti (pipeline, phase 4) — avec la liste des nouveautes du passage,
    pour que l'information arrive quand meme ;
  - une alerte Graph (echec de passage, silence) n'est pas partie — repli.
Ne leve jamais : une alerte qui plante ne doit pas masquer le defaut d'origine.

Essai reel (cle depuis les secrets GitHub, workflow « Essai alerte Resend ») :
    python -m src.alerte_resend --essai [--config config.json]
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from html import escape
from pathlib import Path

API_RESEND = "https://api.resend.com/emails"
FROM_DEFAUT = "Veille AO Neurones <onboarding@resend.dev>"
UA_NAVIGATEUR = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36"


def _poster(api_key: str, payload: dict) -> dict:
    req = urllib.request.Request(
        url=API_RESEND, data=json.dumps(payload).encode("utf-8"), method="POST",
        # User-Agent de navigateur : Cloudflare (devant api.resend.com) refuse la signature urllib (erreur 1010, essai du 07/12/2026).
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json", "Accept": "application/json",
                 "User-Agent": UA_NAVIGATEUR},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8") or "{}")


def envoyer_resend(to_addresses, sujet: str, html: str, api_key=None, expediteur=None, poster=_poster) -> dict:
    """Envoi par Resend. Retourne {'sent': bool, 'reason': str, 'id': str|None}. N'emet jamais d'exception."""
    api_key = api_key or os.environ.get("RESEND_API_KEY")
    if not api_key:
        return {"sent": False, "reason": "RESEND_API_KEY absent", "id": None}
    to = [str(a) for a in (to_addresses or []) if str(a).strip()]
    if not to:
        return {"sent": False, "reason": "aucun destinataire", "id": None}
    payload = {"from": expediteur or os.environ.get("RESEND_FROM") or FROM_DEFAUT, "to": to, "subject": sujet, "html": html}
    try:
        r = poster(api_key, payload)
        return {"sent": True, "reason": "OK", "id": (r or {}).get("id")}
    except urllib.error.HTTPError as e:
        corps = e.read().decode("utf-8", errors="replace") if hasattr(e, "read") else ""
        return {"sent": False, "reason": f"HTTP {e.code}: {corps[:300]}", "id": None}
    except Exception as e:  # reseau, JSON, ...
        return {"sent": False, "reason": f"{type(e).__name__}: {e}", "id": None}


def _ligne_ao(ao: dict) -> str:
    ref = ao.get("reference_ao") or ao.get("ref_consultation") or "ref. non lue"
    return ("<li><b>" + escape(str(ref)) + "</b> — " + escape(str(ao.get("acheteur") or "acheteur non lu")) + " — "
            + escape(str(ao.get("objet") or "objet non lu")) + " — limite " + escape(str(ao.get("date_limite") or "non lue"))
            + (" " + escape(str(ao.get("heure_limite"))) if ao.get("heure_limite") else "")
            + " — score " + escape(str(ao.get("score") if ao.get("score") is not None else "non calcule")) + "</li>")


def corps_mail_non_envoye(motif: str, nouveautes: list, run_url: str = "") -> str:
    n = len(nouveautes or [])
    return (
        "<p>La veille AO a tourne et la base est a jour, mais le <b>mail de synthese Microsoft 365 n'est pas parti</b>.</p>"
        f"<pre style=\"white-space:pre-wrap\">{escape(motif or 'motif non nomme')}</pre>"
        + (f"<p><b>{n} nouvel(s) AO</b> de ce passage, pour ne rien rater :</p><ul>" + "".join(_ligne_ao(a) for a in nouveautes) + "</ul>"
           if n else "<p>Aucun nouvel AO a ce passage.</p>")
        + "<p>Tous les AO sont dans l'ecran Veille AO de MP. Si le motif est « Invalid client secret » (AADSTS7000215), "
          "le secret client de l'application Entra d'envoi est perime : en creer un nouveau et le poser dans le secret "
          "GitHub GRAPH_CLIENT_SECRET du depot neurones-veille-ao.</p>"
        + (f"<p>Journal : <a href=\"{escape(run_url)}\">{escape(run_url)}</a></p>" if run_url else "")
        + "<p style=\"color:#666\">Envoye par le second canal (Resend), independant de Microsoft 365.</p>"
    )


def alerte_mail_non_envoye(to_addresses, motif: str, nouveautes: list, run_url: str = "", envoyer=envoyer_resend) -> dict:
    court = (motif or "motif non nomme").splitlines()[0][:80]
    sujet = f"[Veille AO] Mail de synthese NON envoye ({len(nouveautes or [])} nouveaute(s)) — {court}"
    return envoyer(to_addresses, sujet, corps_mail_non_envoye(motif, nouveautes, run_url))


def repli(resultat_graph: dict, to_addresses, sujet: str, html: str, envoyer=envoyer_resend) -> dict:
    """Si l'envoi Graph a echoue, renvoie la meme alerte par Resend (sujet prefixe) ; sinon rend le resultat tel quel."""
    if resultat_graph.get("sent"):
        return resultat_graph
    r = envoyer(to_addresses, "[second canal] " + sujet,
                html + f"<p style=\"color:#666\">Microsoft 365 n'a pas repondu ({escape(str(resultat_graph.get('reason')))}) : "
                       "alerte envoyee par Resend.</p>")
    r["graph_reason"] = resultat_graph.get("reason")
    return r


def destinataires(config_path: str = "config.json") -> list:
    try:
        cfg = json.loads(Path(config_path).read_text(encoding="utf-8"))
        return [str(a) for a in cfg.get("email", {}).get("to_addresses") or [] if str(a).strip()]
    except (OSError, ValueError):
        return []


def main(argv=None, envoyer=envoyer_resend) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--essai", action="store_true", help="envoie une alerte d'essai au DG (cle RESEND_API_KEY requise)")
    p.add_argument("--config", default="config.json")
    a = p.parse_args(argv)
    if not a.essai:
        p.print_help()
        return 0
    to = destinataires(a.config)
    if not to:
        print("[RESEND] aucun destinataire (config.json > email.to_addresses) : rien envoye")
        return 1
    r = alerte_mail_non_envoye(to, "ESSAI du second canal (aucune panne) — demande du DG du 07/12/2026",
                               [{"reference_ao": "ESSAI/2026", "acheteur": "Essai", "objet": "Verification du second canal d'alerte",
                                 "date_limite": "31/12/2026", "heure_limite": "10:00", "score": 100}],
                               os.environ.get("VEILLE_RUN_URL", ""), envoyer=envoyer)
    print(f"[RESEND] essai -> {', '.join(to)} : {'envoye, id=' + str(r.get('id')) if r.get('sent') else 'NON envoye (' + str(r.get('reason')) + ')'}")
    return 0 if r.get("sent") else 1


if __name__ == "__main__":
    sys.exit(main())
