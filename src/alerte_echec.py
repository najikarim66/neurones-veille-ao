"""
Alerte « le passage a echoue » — lancee par l'etape `if: failure()` du workflow Veille AO
(decision DG 10/11/2026 : la panne du portail du 02 au 10/11 a laisse 16 passages rouges sans
qu'un mail ne parte). Lit la cause nommee par le pipeline (veille-echec.txt) et le lien du
passage, puis mail au DG (destinataires de config.json > email.to_addresses) via l'app Graph
deja en place. Ne leve jamais : une alerte qui plante ne doit pas masquer l'echec d'origine.

Depuis le 30/12/2026 (message 037), l'echec est aussi laisse a MP : document « veille_dernier_echec » de
mp_config (instant, cause en une ligne sans adresse, lien du passage), lu par le bandeau de l'ecran Veille AO.
Cette ecriture n'empeche jamais le mail. Un passage qui reussit le dit a son tour (--reussi, `repare_le`) : la
date de mise a jour des AO ne le prouve pas, l'ecran MP la change aussi.
Depuis le message 038, il ecrit aussi sa propre date : document « veille_dernier_passage » ({ le }), la seule que
le cockpit de MP lit comme « dernier passage reussi ».

Usage : python -m src.alerte_echec [--run-url <url>] [--config config.json] [--reussi]
"""
import argparse
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from src.alerte_veille import corps_echec, lire_cause
from src.send_email import envoyer_graph_simple


def destinataires(config_path: str) -> list:
    try:
        cfg = json.loads(Path(config_path).read_text(encoding="utf-8"))
        to = cfg.get("email", {}).get("to_addresses") or []
        return [str(a) for a in to if str(a).strip()]
    except (OSError, ValueError):
        return []


def construire(cause: str, run_url: str) -> tuple:
    sujet = "[Veille AO] ECHEC du passage — " + (cause.splitlines()[0][:90] if cause else "cause non nommee")
    return sujet, corps_echec(cause, run_url)


ID_ECHEC = "veille_dernier_echec"
ID_PASSAGE = "veille_dernier_passage"


def ligne_cause(cause: str) -> str:
    """Premiere ligne de la cause, sans adresse de courriel, bornee a 500 caracteres (MP nettoie encore a la lecture)."""
    ligne = (str(cause or "").strip().splitlines() or [""])[0]
    return re.sub(r"[^\s<>\"'(),;:]+@[^\s<>\"'(),;:]+", "(adresse retiree)", ligne)[:500]


def conteneur_mp(config_path: str):
    from azure.cosmos import CosmosClient
    cfg = json.loads(Path(config_path).read_text(encoding="utf-8"))["cosmos"]
    client = CosmosClient(cfg["endpoint"], credential=os.environ["COSMOS_KEY"])
    return client.get_database_client(cfg["database"]).get_container_client("mp_config")


def tracer(cause: str, run_url: str, config_path: str, ouvrir=conteneur_mp) -> bool:
    """Laisse le dernier echec a MP. Jamais bloquant ; n'imprime que le type de l'erreur."""
    try:
        ouvrir(config_path).upsert_item({"id": ID_ECHEC, "le": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                         "cause": ligne_cause(cause), "passage": str(run_url or "")})
        print("[ALERTE] echec transmis a MP")
        return True
    except Exception as e:
        print(f"[ALERTE] echec NON transmis a MP ({type(e).__name__})")
        return False


def tracer_reussite(config_path: str, ouvrir=conteneur_mp) -> bool:
    """Un passage a reussi : sa date est ecrite, puis le dernier echec non repare porte `repare_le`. Jamais bloquant."""
    maintenant = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        c = ouvrir(config_path)
        c.upsert_item({"id": ID_PASSAGE, "le": maintenant})
        print("[ALERTE] date du passage reussi transmise a MP")
        docs = list(c.query_items("SELECT * FROM c WHERE c.id = @id", parameters=[{"name": "@id", "value": ID_ECHEC}],
                                  enable_cross_partition_query=True))
        if not docs or docs[0].get("repare_le"):
            print("[ALERTE] passage reussi : aucun echec en cours dans MP")
            return True
        c.upsert_item({**docs[0], "repare_le": maintenant})
        print("[ALERTE] passage reussi : echec precedent dit repare a MP")
        return True
    except Exception as e:
        print(f"[ALERTE] reussite NON transmise a MP ({type(e).__name__})")
        return False


def main(argv=None, envoyer=envoyer_graph_simple, ouvrir=conteneur_mp):
    p = argparse.ArgumentParser()
    p.add_argument("--run-url", default="")
    p.add_argument("--config", default="config.json")
    p.add_argument("--reussi", action="store_true")
    a = p.parse_args(argv)
    if a.reussi:
        tracer_reussite(a.config, ouvrir)
        return 0
    tracer(lire_cause(), a.run_url, a.config, ouvrir)
    to = destinataires(a.config)
    if not to:
        print("[ALERTE] aucun destinataire (config.json > email.to_addresses) : mail non envoye")
        return 0
    sujet, html = construire(lire_cause(), a.run_url)
    r = envoyer(to, sujet, html)
    print(f"[ALERTE] mail « {sujet} » -> {', '.join(to)} : {'envoye' if r.get('sent') else 'NON envoye (' + str(r.get('reason')) + ')'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
