"""
Courriers de MP au DG (DG 20/12/2026).

MP DECIDE : sa rubrique « a traiter » (documents de la societe qui expirent ou dont la validite est a
renseigner, pieces expirant avant le depot d'un AO en etude, rappels J-7 / J-3 / J-1, additifs au DCE)
est calculee dans MP (public/etude-calc.js, aTraiter + courrierDG) et chaque courrier est depose dans le
conteneur Cosmos `mp_courriers` avec envoye_le = null. Ce runner n'est que le facteur : il appelle d'abord
le tick de MP (qui construit les courriers), puis envoie par Graph ce qui attend, au DG seul (mp_config
« coffre_alerte », champ destinataires ; sinon Karim), et marque envoye_le. Aucune regle metier ici :
un seul proprietaire (doctrine §11). Un echec d'envoi est ecrit sur le courrier (echecs, dernier_echec)
et retente au passage suivant ; rien n'est efface.

Remplace src/coffre_alerte.py (regle des 15 jours dupliquee cote veille, retiree le 20/12/2026).
Lancer seul : python -m src.courriers_mp --dry-run   (lecture seule : liste ce qui partirait)
"""
import argparse
import html
import json
import os
from datetime import datetime, timezone
from pathlib import Path

CONTENEUR = "mp_courriers"
DESTINATAIRES_DEFAUT = ["naji@neurones.ma"]
MAX_PAR_PASSAGE = 10


def log(step, msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] [{step}] {msg}", flush=True)


def destinataires(cfg):
    """mp_config « coffre_alerte » { destinataires } sinon le DG seul."""
    try:
        d = cfg.read_item(item="coffre_alerte", partition_key="coffre_alerte")
    except Exception:
        d = None
    liste = [str(x).strip() for x in ((d or {}).get("destinataires") or []) if str(x).strip()]
    return liste or list(DESTINATAIRES_DEFAUT)


def en_attente(container):
    q = "SELECT * FROM c WHERE c.type_doc = 'courrier' AND (NOT IS_DEFINED(c.envoye_le) OR IS_NULL(c.envoye_le))"
    docs = list(container.query_items(q, enable_cross_partition_query=True))
    docs.sort(key=lambda d: str(d.get("cree_le") or ""))
    return docs


def corps(doc):
    return doc.get("html") or ("<pre style='font-family:Arial,Helvetica,sans-serif;white-space:pre-wrap'>" + html.escape(doc.get("texte") or "") + "</pre>")


def envoyer_courriers(db, envoyer, appliquer=True, maintenant=None):
    """db = client base Cosmos (get_container_client). envoyer(to, sujet, html) -> {'sent': bool, 'reason'?}."""
    maintenant = maintenant or datetime.now(timezone.utc)
    try:
        c = db.get_container_client(CONTENEUR)
        attente = en_attente(c)
    except Exception as e:
        log("COURRIER", f"  conteneur {CONTENEUR} illisible ({type(e).__name__}) : courriers non envoyes, MP les garde")
        return {"attente": 0, "envoyes": 0, "echecs": 0, "motif": f"{type(e).__name__}"}
    dest = destinataires(db.get_container_client("mp_config"))
    bilan = {"attente": len(attente), "envoyes": 0, "echecs": 0}
    log("COURRIER", f"  {len(attente)} courrier(s) de MP en attente pour le DG ({len(dest)} destinataire(s))")
    if not appliquer:
        for d in attente:
            log("COURRIER", f"  (dry-run) partirait : {d.get('sujet')}")
        return bilan
    for doc in attente[:MAX_PAR_PASSAGE]:
        r = envoyer(dest, doc.get("sujet") or "MP — à traiter", corps(doc)) or {}
        if r.get("sent"):
            doc["envoye_le"] = maintenant.isoformat()
            doc["envoi"] = {"le": doc["envoye_le"], "destinataires": dest, "par": "veille-ao (Graph)"}
            bilan["envoyes"] += 1
            log("COURRIER", f"  envoye : {doc.get('sujet')}")
        else:
            doc["echecs"] = int(doc.get("echecs") or 0) + 1
            doc["dernier_echec"] = {"le": maintenant.isoformat(), "motif": str(r.get("reason") or "motif non rendu")}
            bilan["echecs"] += 1
            log("COURRIER", f"  NON envoye ({doc['echecs']}e echec) : {doc.get('sujet')} — {doc['dernier_echec']['motif']}")
        c.upsert_item(doc)
    if len(attente) > MAX_PAR_PASSAGE:
        log("COURRIER", f"  {len(attente) - MAX_PAR_PASSAGE} courrier(s) reportes au passage suivant")
    return bilan


def main():
    from azure.cosmos import CosmosClient
    from src.send_email import envoyer_graph_simple
    from src.etude_tick import appeler as tick_mp
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    cfg = json.loads((Path(__file__).resolve().parent.parent / "config.json").read_text(encoding="utf-8"))
    try:
        tick_mp()
    except Exception as e:
        log("COURRIER", f"  tick MP injoignable ({type(e).__name__}) : les courriers deja deposes partent quand meme")
    db = CosmosClient(cfg["cosmos"]["endpoint"], credential=os.environ["COSMOS_KEY"]).get_database_client(cfg["cosmos"]["database"])
    envoyer_courriers(db, lambda to, s, h: envoyer_graph_simple(to, s, h), appliquer=not a.dry_run)


if __name__ == "__main__":
    main()
