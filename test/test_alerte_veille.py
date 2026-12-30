"""Gate : alertes de la veille (DG 10/11/2026) — heures ouvrees, verdict « aucun nouvel AO depuis
24 h ouvrees », cause nommee d'un echec et mail d'echec (envoi injecte, aucun reseau).
Lancer : python -m unittest test.test_alerte_veille  (venv veille)"""
import unittest
from datetime import datetime, timezone
from pathlib import Path
import tempfile

from src.alerte_veille import heures_ouvrees, verdict_silence, lire_iso, ecrire_cause, lire_cause, corps_echec, corps_silence, cause_mail_non_envoye
from pathlib import Path as _P
from src import alerte_echec

UTC = timezone.utc


class _FauxConteneur:
    def __init__(self):
        self.docs = []

    def upsert_item(self, d):
        self.docs = [x for x in self.docs if x["id"] != d["id"]] + [d]

    def query_items(self, _q, parameters=None, enable_cross_partition_query=None):
        return [x for x in self.docs if x["id"] == parameters[0]["value"]]


def _mp_en_panne(_config):
    raise RuntimeError("base injoignable")


class TestMailNonEnvoye(unittest.TestCase):
    """DG 07/12/2026 : un mail de synthese qui ne part pas rend le passage ROUGE, avec une cause nommee."""
    def test_cause_nommee_avec_les_nouveautes(self):
        c = cause_mail_non_envoye("HTTP 502: passerelle", 3)
        self.assertTrue(c.startswith("Mail de synthese NON envoye : HTTP 502: passerelle"))
        self.assertIn("3 nouveau(x) AO", c); self.assertIn("ecran Veille AO", c); self.assertNotIn("GRAPH_CLIENT_SECRET", c)

    def test_secret_perime_donne_la_marche_a_suivre(self):
        c = cause_mail_non_envoye('HTTP 401: {"error":"invalid_client","error_description":"AADSTS7000215: Invalid client secret provided."}', 0)
        self.assertIn("secret client", c); self.assertIn("GRAPH_CLIENT_SECRET", c); self.assertIn("DG seul", c)

    def test_motif_vide_nomme(self):
        self.assertIn("motif non nomme", cause_mail_non_envoye("", 1))

    def test_pipeline_sort_rouge_quand_le_mail_ne_part_pas(self):
        s = (_P(__file__).resolve().parent.parent / "src" / "pipeline.py").read_text(encoding="utf-8")
        i = s.index("Email NON envoye"); self.assertIn("mail_non_envoye = result[\"reason\"]", s[i:i + 300])
        j = s.index("if mail_non_envoye:"); bloc = s[j:j + 600]
        self.assertIn("cause_mail_non_envoye(", bloc); self.assertIn("ecrire_cause(cause)", bloc); self.assertIn("sys.exit(2)", bloc)


class TestHeuresOuvrees(unittest.TestCase):
    def test_un_jour_ouvre_complet(self):
        # mardi 03/11/2026 10:00 -> mercredi 04/11 10:00 (Maroc = UTC+1 en novembre) : 24 h
        self.assertAlmostEqual(heures_ouvrees(datetime(2026, 11, 3, 9, tzinfo=UTC), datetime(2026, 11, 4, 9, tzinfo=UTC)), 24.0, places=3)

    def test_le_week_end_ne_compte_pas(self):
        # vendredi 06/11 16:00 Maroc -> lundi 09/11 10:00 Maroc : 8 h (vendredi) + 10 h (lundi) = 18 h
        self.assertAlmostEqual(heures_ouvrees(datetime(2026, 11, 6, 15, tzinfo=UTC), datetime(2026, 11, 9, 9, tzinfo=UTC)), 18.0, places=3)

    def test_fin_avant_debut(self):
        self.assertEqual(heures_ouvrees(datetime(2026, 11, 9, 9, tzinfo=UTC), datetime(2026, 11, 8, 9, tzinfo=UTC)), 0.0)

    def test_panne_du_02_au_10_11(self):
        # dernier AO decouvert lundi 02/11 16:41 UTC ; passage mardi 10/11 06:00 UTC : 5 jours ouvres + ...
        h = heures_ouvrees(lire_iso("2026-11-02T16:41:57Z"), datetime(2026, 11, 10, 6, tzinfo=UTC))
        self.assertGreater(h, 24 * 5)
        self.assertLess(h, 24 * 6)


class TestVerdictSilence(unittest.TestCase):
    def test_silence_de_8_jours_alerte(self):
        v = verdict_silence(lire_iso("2026-11-02T16:41:57Z"), datetime(2026, 11, 10, 6, tzinfo=UTC))
        self.assertTrue(v["alerter"])
        self.assertIn("02/11/2026", v["motif"])

    def test_decouverte_du_matin_meme_n_alerte_pas(self):
        v = verdict_silence(datetime(2026, 11, 10, 6, tzinfo=UTC), datetime(2026, 11, 10, 14, tzinfo=UTC))
        self.assertFalse(v["alerter"])

    def test_vendredi_soir_a_lundi_matin_n_alerte_pas(self):
        v = verdict_silence(datetime(2026, 11, 6, 13, tzinfo=UTC), datetime(2026, 11, 9, 6, tzinfo=UTC))
        self.assertFalse(v["alerter"])

    def test_base_vide_alerte(self):
        self.assertTrue(verdict_silence(None, datetime(2026, 11, 10, 6, tzinfo=UTC))["alerter"])

    def test_date_illisible_ne_conclut_pas(self):
        self.assertIsNone(lire_iso("hier"))
        self.assertIsNone(lire_iso(""))

    def test_corps_silence_porte_le_motif(self):
        v = verdict_silence(lire_iso("2026-11-02T16:41:57Z"), datetime(2026, 11, 10, 6, tzinfo=UTC))
        self.assertIn(v["motif"], corps_silence(v, "https://x/run/1"))


class TestAlerteEchec(unittest.TestCase):
    def test_cause_ecrite_puis_lue(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "veille-echec.txt"
            ecrire_cause("portail marchespublics.gov.ma indisponible (HTTP 503) : suspension", f)
            self.assertEqual(lire_cause(f), "portail marchespublics.gov.ma indisponible (HTTP 503) : suspension")
            self.assertEqual(lire_cause(Path(d) / "absent.txt"), "")

    def test_mail_d_echec_part_aux_destinataires_de_la_config_avec_la_cause(self):
        envois = []
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "config.json"
            cfg.write_text('{"email": {"to_addresses": ["dg@exemple.ma"]}}', encoding="utf-8")
            cause = Path(d) / "veille-echec.txt"
            cause.write_text("TimeoutError: Page.select_option: Timeout 30000ms exceeded.\n", encoding="utf-8")
            import src.alerte_veille as av
            ancien = av.FICHIER_CAUSE
            av.FICHIER_CAUSE = cause
            try:
                alerte_echec.lire_cause.__defaults__ = (cause,)
                alerte_echec.main(["--run-url", "https://x/run/2", "--config", str(cfg)], envoyer=lambda to, s, h: envois.append((to, s, h)) or {"sent": True}, ouvrir=_mp_en_panne)
            finally:
                av.FICHIER_CAUSE = ancien
                alerte_echec.lire_cause.__defaults__ = (ancien,)
        self.assertEqual(len(envois), 1)
        to, sujet, html = envois[0]
        self.assertEqual(to, ["dg@exemple.ma"])
        self.assertTrue(sujet.startswith("[Veille AO] ECHEC du passage"))
        self.assertIn("Page.select_option", html)
        self.assertIn("https://x/run/2", html)

    def test_sans_destinataire_rien_ne_part_mais_mp_est_prevenu(self):
        envois = []
        mp = _FauxConteneur()
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "config.json"
            cfg.write_text('{"email": {}}', encoding="utf-8")
            alerte_echec.main(["--config", str(cfg)], envoyer=lambda *a: envois.append(a) or {"sent": True}, ouvrir=lambda c: mp)
        self.assertEqual(envois, [])
        self.assertEqual([d["id"] for d in mp.docs], ["veille_dernier_echec"])

    def test_echec_laisse_a_mp_instant_cause_nettoyee_et_passage(self):
        mp = _FauxConteneur()
        ok = alerte_echec.tracer("Mail NON envoye a jean.test@exemple.ma : HTTP 502\ndetail interne", "https://x/run/3", "config.json", ouvrir=lambda c: mp)
        self.assertTrue(ok)
        d = mp.docs[0]
        self.assertEqual(sorted(d), ["cause", "id", "le", "passage"])
        self.assertRegex(d["le"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual(d["cause"], "Mail NON envoye a (adresse retiree) : HTTP 502")
        self.assertEqual(d["passage"], "https://x/run/3")

    def test_reussite_repare_l_echec_puis_un_nouvel_echec_le_rouvre(self):
        mp = _FauxConteneur()
        envois = []
        alerte_echec.main(["--reussi"], envoyer=lambda *a: envois.append(a), ouvrir=lambda c: mp)
        self.assertEqual([d["id"] for d in mp.docs], ["veille_dernier_passage"])
        self.assertRegex(mp.docs[0]["le"], r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}Z$")
        echec = lambda: next(d for d in mp.docs if d["id"] == "veille_dernier_echec")
        alerte_echec.tracer("x", "", "config.json", ouvrir=lambda c: mp)
        self.assertNotIn("repare_le", echec())
        alerte_echec.main(["--reussi"], envoyer=lambda *a: envois.append(a), ouvrir=lambda c: mp)
        self.assertIn("repare_le", echec()); self.assertEqual(echec()["cause"], "x")
        passage = next(d["le"] for d in mp.docs if d["id"] == "veille_dernier_passage")
        alerte_echec.tracer("y", "", "config.json", ouvrir=lambda c: mp)
        self.assertNotIn("repare_le", echec())
        self.assertEqual(next(d["le"] for d in mp.docs if d["id"] == "veille_dernier_passage"), passage)  # un echec ne la touche pas
        self.assertEqual(envois, [])
        self.assertEqual(alerte_echec.main(["--reussi"], ouvrir=_mp_en_panne), 0)

    def test_cause_vide_ou_tres_longue(self):
        self.assertEqual(alerte_echec.ligne_cause(""), "")
        self.assertEqual(len(alerte_echec.ligne_cause("x" * 900)), 500)

    def test_corps_echec_sans_cause_le_dit(self):
        self.assertIn("cause non nommee", corps_echec("", ""))


if __name__ == "__main__":
    unittest.main()
