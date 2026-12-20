"""
Orchestrator principal de la veille AO.

Workflow :
  1. Charge config.json
  2. Scrape marchespublics.gov.ma avec la chaine de mots-cles
  3. Calcule scores
  4. Filtre par seuil
  5. Push Cosmos DB avec dedup intelligente (cf. cosmos_client)
  6. Envoie email Resend (nouveautes + rappels VERTS actifs)

Usage :
  python -m src.pipeline                  (mode normal, lit config.json a la racine)
  python -m src.pipeline --no-cosmos      (skip Cosmos, utile en dev local)
  python -m src.pipeline --no-email       (skip email, utile en dev local)
  python -m src.pipeline --dry-run        (skip Cosmos ET email, juste log)
"""
import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

# Imports relatifs au package src/
from src.alerte_veille import ecrire_cause, verdict_silence, corps_silence, lire_iso, cause_mail_non_envoye
from src.search import scraper_aos, log, PortailIndisponible
from src.score import calculer_score, filtrer_par_seuil
from src.purge import purger, separer_echus
from src.cosmos_client import CosmosVeilleClient
from src.send_email import envoyer_email, envoyer_graph_simple
from src.courriers_mp import envoyer_courriers
from src.etude_tick import appeler as tick_mp


def charger_config(path: str = "config.json") -> dict:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"config.json introuvable a {p.resolve()}")
    with p.open(encoding="utf-8") as f:
        return json.load(f)


def main():
    parser = argparse.ArgumentParser(description="Pipeline veille AO")
    parser.add_argument("--config", default="config.json", help="Chemin vers config.json")
    parser.add_argument("--no-cosmos", action="store_true", help="Ne pas pusher vers Cosmos")
    parser.add_argument("--no-email", action="store_true", help="Ne pas envoyer d'email")
    parser.add_argument("--dry-run", action="store_true", help="Skip Cosmos ET email")
    args = parser.parse_args()

    if args.dry_run:
        args.no_cosmos = True
        args.no_email = True

    log("MAIN", "=== Pipeline veille AO ===")
    log("MAIN", f"Config : {args.config}")
    cfg = charger_config(args.config)

    # Mots-cles : prioritairement depuis Cosmos (doc 'veille_config', editable via
    # la page Veille AO), sinon depuis config.json (liste ou chaine de secours).
    kw_cfg = cfg["search"]["keywords"]
    keywords = " ".join(kw_cfg) if isinstance(kw_cfg, list) else kw_cfg
    kw_source = "config.json"
    if not args.no_cosmos:
        try:
            _kw_client = CosmosVeilleClient(
                endpoint=cfg["cosmos"]["endpoint"],
                database=cfg["cosmos"]["database"],
                container=cfg["cosmos"]["container"],
                source_id=cfg["cosmos"]["source_id"],
            )
            kw_remote = _kw_client.get_keywords()
            if kw_remote:
                keywords = " ".join(kw_remote)
                kw_source = f"Cosmos ({len(kw_remote)} mots-cles)"
        except Exception as e:
            log("MAIN", f"Lecture mots-cles Cosmos echouee, fallback config.json : {e}")
    log("MAIN", f"Mots-cles [{kw_source}] : {keywords}")

    # ========== PHASE 1 : SCRAPE ==========
    log("PHASE", ">>> Phase 1/4 : Scrape")
    try:
        aos = scraper_aos(
            keyword=keywords,
            page_size=cfg["search"]["page_size"],
            playwright_cfg=cfg["playwright"],
        )
    except PortailIndisponible as e:
        # Cause nommee, pas de traceback : le run reste rouge (aucune veille faite). La cause est
        # ecrite pour l'alerte mail du workflow (src/alerte_echec.py, decision DG 10/11).
        log("PORTAIL", str(e))
        log("PORTAIL", "Veille non effectuee ce creneau ; la dedup Cosmos rattrape au prochain run vert.")
        ecrire_cause(str(e))
        sys.exit(2)
    log("PHASE", f"<<< {len(aos)} AO scrapes")

    if not aos:
        log("MAIN", "Aucun AO scrape, arret du pipeline")
        sys.exit(0)

    # ========== PHASE 2 : SCORING ==========
    log("PHASE", ">>> Phase 2/4 : Scoring")
    scoring_cfg = cfg["scoring"]
    for ao in aos:
        ao.update(calculer_score(ao, scoring_cfg))
    aos.sort(key=lambda r: r["score"], reverse=True)

    seuil = scoring_cfg["seuil_inclusion"]
    aos_retenus = filtrer_par_seuil(aos, seuil)
    nb_filtres = len(aos) - len(aos_retenus)
    nb_verts = sum(1 for a in aos_retenus if a["score"] >= 60)
    nb_jaunes = sum(1 for a in aos_retenus if seuil <= a["score"] < 60)
    log("PHASE", f"<<< Retenus : {len(aos_retenus)}/{len(aos)} (filtres : {nb_filtres})")
    log("PHASE", f"    VERT (>=60) : {nb_verts} | JAUNE ({seuil}-59) : {nb_jaunes}")
    # AO DEJA ECHUS (07/12/2026) : le portail liste encore des consultations a heure limite passee ; la purge les
    # supprimait, le passage suivant les recreait et les annoncait comme nouveautes (10 des 11 « nouveautes » du
    # passage de 12:53). Ils ne sont ni crees, ni mis a jour, ni annonces ; leur nombre est au bilan (rien de muet).
    aos_retenus, aos_echus = separer_echus(aos_retenus, datetime.now(timezone.utc))
    if aos_echus:
        log("PHASE", f"    {len(aos_echus)} AO echu(s) ignore(s) : date limite deja passee (ni crees, ni annonces)")

    # ========== PHASE 3 : COSMOS ==========
    nouveautes = []
    if args.no_cosmos:
        log("PHASE", ">>> Phase 3/4 : Cosmos SKIP (no-cosmos)")
        # En mode local sans Cosmos, on considere TOUT comme nouveaute pour test email
        nouveautes = aos_retenus
        rappels = []
    else:
        log("PHASE", ">>> Phase 3/4 : Push Cosmos avec dedup")
        cosmos = CosmosVeilleClient(
            endpoint=cfg["cosmos"]["endpoint"],
            database=cfg["cosmos"]["database"],
            container=cfg["cosmos"]["container"],
            source_id=cfg["cosmos"]["source_id"],
        )
        nb_created = 0
        nb_updated = 0
        for ao in aos_retenus:
            try:
                res = cosmos.upsert_ao(ao)
                if res["action"] == "created":
                    nb_created += 1
                    nouveautes.append(res["doc"])
                else:
                    nb_updated += 1
            except Exception as e:
                log("COSMOS", f"  ERROR upsert ref={ao.get('ref_consultation')}: {e}")
        log("PHASE", f"<<< Cosmos : {nb_created} crees | {nb_updated} mis a jour")

        # AUCUN NOUVEL AO DEPUIS 24 H OUVREES (decision DG 10/11/2026) : mail au DG. Decide sur la
        # base (date de premiere decouverte la plus recente), pas sur ce seul passage ; jamais bloquant.
        if nb_created == 0 and not args.no_email:
            try:
                verdict = verdict_silence(lire_iso(cosmos.derniere_decouverte()), datetime.now(timezone.utc))
                log("SILENCE", verdict["motif"])
                if verdict["alerter"]:
                    r = envoyer_graph_simple(cfg["email"]["to_addresses"], "[Veille AO] Aucun nouvel AO depuis 24 h ouvrees",
                                             corps_silence(verdict, os.environ.get("VEILLE_RUN_URL", "")))
                    log("SILENCE", "alerte DG " + ("envoyee" if r.get("sent") else f"NON envoyee : {r.get('reason')}"))
            except Exception as e:
                log("SILENCE", f"  ERROR alerte silence non decidee : {type(e).__name__}: {e}")

        # AO echus non traites : supprimes, sans archive -- voir src/purge.py
        if cfg.get("purge", {}).get("actif"):
            try:
                purger(cosmos.container, cfg["cosmos"]["source_id"])
            except Exception as e:
                log("PURGE", f"  ERROR purge non faite : {type(e).__name__}: {e}")

        # Courriers de MP au DG (DG 20/12/2026) : MP decide (rubrique « a traiter » : documents de la societe, pieces expirant
        # avant un depot, rappels J-7/3/1, additifs) et depose dans mp_courriers ; ce runner appelle le tick de MP puis envoie.
        # -- voir src/courriers_mp.py. Jamais bloquant pour la veille.
        if not args.no_email:
            try:
                try:
                    tick_mp()
                except Exception as e:
                    log("COURRIER", f"  tick MP injoignable ({type(e).__name__}) : les courriers deja deposes partent quand meme")
                envoyer_courriers(cosmos.db, lambda to, s, h: envoyer_graph_simple(to, s, h))
            except Exception as e:
                log("COURRIER", f"  ERROR courriers MP non envoyes : {type(e).__name__}: {e}")

        # Recuperer les VERTS actifs pour rappel
        rappel_cfg = cfg["email"]["rappel_verts_actifs"]
        if rappel_cfg.get("actif", True):
            rappels_all = cosmos.list_verts_actifs(
                score_min=rappel_cfg["score_min"],
                deadline_jours_max=rappel_cfg["deadline_jours_max"],
            )
            # Exclure ceux qui sont deja dans "nouveautes" (eviter doublon visuel)
            ids_nouveaux = {n["id"] for n in nouveautes}
            rappels = [r for r in rappels_all if r["id"] not in ids_nouveaux]
            log("PHASE", f"    Rappels VERTS actifs (hors nouveautes) : {len(rappels)}")
        else:
            rappels = []

    # ========== PHASE 4 : EMAIL ==========
    mail_non_envoye = None
    if args.no_email:
        log("PHASE", ">>> Phase 4/4 : Email SKIP (no-email)")
    else:
        log("PHASE", ">>> Phase 4/4 : Envoi email Microsoft 365 (Graph)")
        run_id = datetime.now().strftime("%Y%m%d_%H%M")
        result = envoyer_email(
            config_email=cfg["email"],
            nouveautes=nouveautes,
            rappels=rappels,
            run_id=run_id,
        )
        if result["sent"]:
            log("PHASE", f"<<< Email envoye : id={result['message_id']}")
        else:
            log("PHASE", f"<<< Email NON envoye : {result['reason']}")
            mail_non_envoye = result["reason"]

    # ========== BILAN ==========
    print()
    print("=" * 60)
    print("BILAN PIPELINE")
    print("=" * 60)
    print(f"  AO scrapes     : {len(aos)}")
    print(f"  AO retenus     : {len(aos_retenus)}")
    print(f"  VERTS (>=60)   : {nb_verts}")
    print(f"  Nouveautes     : {len(nouveautes)}")
    print(f"  Echus ignores  : {len(aos_echus)}")
    if not args.no_cosmos:
        print(f"  Rappels actifs : {len(rappels)}")
    print("=" * 60)
    if mail_non_envoye:
        # PASSAGE ROUGE (decision DG 07/12/2026) : un mail de synthese qui ne part pas n'est plus muet. La cause est
        # nommee pour l'etape d'alerte, et GitHub notifie le DG de l'echec par son propre courrier (independant de Graph).
        cause = cause_mail_non_envoye(mail_non_envoye, len(nouveautes))
        ecrire_cause(cause)
        log("MAIN", "PASSAGE ROUGE : " + cause.splitlines()[0])
        sys.exit(2)
    sys.exit(0)


def lancer():
    """Point d'entree : toute exception non nommee est ECRITE comme cause (pour l'alerte mail du
    workflow) avant de laisser le run rouge — un plantage ne doit plus rester muet (DG 10/11)."""
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:
        ecrire_cause(f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}")
        raise


if __name__ == "__main__":
    lancer()
