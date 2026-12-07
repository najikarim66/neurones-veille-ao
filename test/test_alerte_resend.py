"""Gate : second canal d'alerte Resend (DG 07/12/2026) — envoi injecte, aucun reseau.
Couvre : cle absente, charge utile, erreur HTTP, corps et sujet de l'alerte « mail non envoye »
(nouveautes listees, motif, lien), repli Graph -> Resend, alerte d'echec avec repli, essai en ligne de commande,
et le branchement reel dans le pipeline (phase 4) et le workflow.
Lancer : python -m unittest test.test_alerte_resend"""
import io
import unittest
import urllib.error
from pathlib import Path

from src import alerte_resend as AR
from src import alerte_echec

RACINE = Path(__file__).resolve().parent.parent


def poster_ok(journal):
    def poster(api_key, payload):
        journal.append({"api_key": api_key, "payload": payload})
        return {"id": "re_essai_123"}
    return poster


def poster_http(code, corps):
    def poster(api_key, payload):
        raise urllib.error.HTTPError("https://api.resend.com/emails", code, "err", {}, io.BytesIO(corps.encode("utf-8")))
    return poster


class TestEnvoyerResend(unittest.TestCase):
    def test_sans_cle_nomme_le_manque(self):
        r = AR.envoyer_resend(["dg@exemple.ma"], "s", "<p>x</p>", api_key="", poster=poster_ok([]))
        self.assertFalse(r["sent"]); self.assertIn("RESEND_API_KEY", r["reason"])

    def test_sans_destinataire(self):
        r = AR.envoyer_resend([], "s", "<p>x</p>", api_key="re_x", poster=poster_ok([]))
        self.assertFalse(r["sent"]); self.assertIn("destinataire", r["reason"])

    def test_charge_utile_complete(self):
        j = []
        r = AR.envoyer_resend(["dg@exemple.ma", " "], "Sujet", "<p>corps</p>", api_key="re_x", expediteur="Veille <a@b.c>", poster=poster_ok(j))
        self.assertTrue(r["sent"]); self.assertEqual(r["id"], "re_essai_123")
        self.assertEqual(j[0]["api_key"], "re_x")
        self.assertEqual(j[0]["payload"], {"from": "Veille <a@b.c>", "to": ["dg@exemple.ma"], "subject": "Sujet", "html": "<p>corps</p>"})

    def test_expediteur_par_defaut_resend_dev(self):
        j = []
        AR.envoyer_resend(["dg@exemple.ma"], "s", "h", api_key="re_x", poster=poster_ok(j))
        self.assertIn("onboarding@resend.dev", j[0]["payload"]["from"])

    def test_erreur_http_nommee_sans_exception(self):
        r = AR.envoyer_resend(["dg@exemple.ma"], "s", "h", api_key="re_x", poster=poster_http(422, '{"message":"domain not verified"}'))
        self.assertFalse(r["sent"]); self.assertIn("HTTP 422", r["reason"]); self.assertIn("domain not verified", r["reason"])

    def test_exception_reseau_nommee(self):
        def poster(a, p): raise OSError("reseau coupe")
        r = AR.envoyer_resend(["dg@exemple.ma"], "s", "h", api_key="re_x", poster=poster)
        self.assertFalse(r["sent"]); self.assertIn("OSError", r["reason"]); self.assertIn("reseau coupe", r["reason"])


class TestAlerteMailNonEnvoye(unittest.TestCase):
    NOUV = [{"reference_ao": "12/2026", "acheteur": "ONEE", "objet": "Cablage <VDI>", "date_limite": "20/12/2026", "heure_limite": "10:00", "score": 72},
            {"ref_consultation": "9000", "objet": "Sans ref"}]

    def test_corps_liste_les_nouveautes_et_le_motif(self):
        h = AR.corps_mail_non_envoye("HTTP 401: AADSTS7000215 Invalid client secret", self.NOUV, "https://run/1")
        self.assertIn("mail de synthese Microsoft 365 n'est pas parti", h)
        self.assertIn("AADSTS7000215", h); self.assertIn("GRAPH_CLIENT_SECRET", h)
        self.assertIn("<b>2 nouvel(s) AO</b>", h)
        self.assertIn("12/2026", h); self.assertIn("ONEE", h); self.assertIn("Cablage &lt;VDI&gt;", h); self.assertIn("20/12/2026 10:00", h); self.assertIn("score 72", h)
        self.assertIn("9000", h); self.assertIn("acheteur non lu", h); self.assertIn("limite non lue", h); self.assertIn("score non calcule", h)
        self.assertIn("https://run/1", h)

    def test_corps_sans_nouveaute(self):
        h = AR.corps_mail_non_envoye("x", [], "")
        self.assertIn("Aucun nouvel AO a ce passage", h); self.assertNotIn("Journal", h)

    def test_sujet_compte_et_motif_court(self):
        j = []
        def envoyer(to, sujet, html): j.append((to, sujet, html)); return {"sent": True, "reason": "OK", "id": "re_1"}
        r = AR.alerte_mail_non_envoye(["dg@exemple.ma"], "HTTP 401: Invalid client secret\nligne 2", self.NOUV, "", envoyer=envoyer)
        self.assertTrue(r["sent"])
        self.assertEqual(j[0][0], ["dg@exemple.ma"])
        self.assertTrue(j[0][1].startswith("[Veille AO] Mail de synthese NON envoye (2 nouveaute(s)) — HTTP 401: Invalid client secret"))
        self.assertNotIn("ligne 2", j[0][1])


class TestRepli(unittest.TestCase):
    def test_graph_ok_rien_de_plus(self):
        appels = []
        r = AR.repli({"sent": True, "reason": "OK"}, ["dg@exemple.ma"], "S", "<p>h</p>", envoyer=lambda *a: appels.append(a))
        self.assertTrue(r["sent"]); self.assertEqual(appels, [])

    def test_graph_ko_resend_prend_le_relais(self):
        appels = []
        def envoyer(to, sujet, html): appels.append((to, sujet, html)); return {"sent": True, "reason": "OK", "id": "re_2"}
        r = AR.repli({"sent": False, "reason": "HTTP 401: Invalid client secret"}, ["dg@exemple.ma"], "[Veille AO] ECHEC", "<p>h</p>", envoyer=envoyer)
        self.assertTrue(r["sent"]); self.assertEqual(r["graph_reason"], "HTTP 401: Invalid client secret")
        self.assertEqual(appels[0][1], "[second canal] [Veille AO] ECHEC")
        self.assertIn("<p>h</p>", appels[0][2]); self.assertIn("Microsoft 365 n'a pas repondu (HTTP 401: Invalid client secret)", appels[0][2])

    def test_les_deux_canaux_ko_motif_resend_garde(self):
        r = AR.repli({"sent": False, "reason": "graph ko"}, ["dg@exemple.ma"], "S", "h", envoyer=lambda *a: {"sent": False, "reason": "RESEND_API_KEY absent", "id": None})
        self.assertFalse(r["sent"]); self.assertEqual(r["reason"], "RESEND_API_KEY absent"); self.assertEqual(r["graph_reason"], "graph ko")


class TestAlerteEchecAvecRepli(unittest.TestCase):
    def test_echec_graph_puis_resend(self):
        import tempfile, json, os
        with tempfile.TemporaryDirectory() as d:
            cfg = os.path.join(d, "config.json")
            Path(cfg).write_text(json.dumps({"email": {"to_addresses": ["dg@exemple.ma"]}}), encoding="utf-8")
            vus = []
            def envoyer(to, sujet, html): return {"sent": False, "reason": "HTTP 401"}
            def replier(r, to, sujet, html): vus.append((r, to, sujet)); return {"sent": True, "reason": "OK", "graph_reason": r["reason"]}
            code = alerte_echec.main(["--config", cfg, "--run-url", "https://run/9"], envoyer=envoyer, replier=replier)
            self.assertEqual(code, 0); self.assertEqual(len(vus), 1); self.assertEqual(vus[0][1], ["dg@exemple.ma"]); self.assertEqual(vus[0][0]["reason"], "HTTP 401")


class TestEssaiLigneDeCommande(unittest.TestCase):
    def test_essai_envoye(self):
        import tempfile, json, os
        with tempfile.TemporaryDirectory() as d:
            cfg = os.path.join(d, "config.json"); Path(cfg).write_text(json.dumps({"email": {"to_addresses": ["dg@exemple.ma"]}}), encoding="utf-8")
            j = []
            def envoyer(to, sujet, html): j.append(sujet); return {"sent": True, "reason": "OK", "id": "re_3"}
            self.assertEqual(AR.main(["--essai", "--config", cfg], envoyer=envoyer), 0)
            self.assertIn("ESSAI du second canal", j[0]); self.assertIn("(1 nouveaute(s))", j[0])

    def test_essai_non_envoye_code_1(self):
        import tempfile, json, os
        with tempfile.TemporaryDirectory() as d:
            cfg = os.path.join(d, "config.json"); Path(cfg).write_text(json.dumps({"email": {"to_addresses": ["dg@exemple.ma"]}}), encoding="utf-8")
            self.assertEqual(AR.main(["--essai", "--config", cfg], envoyer=lambda *a: {"sent": False, "reason": "HTTP 403", "id": None}), 1)


class TestBranchementReel(unittest.TestCase):
    """Le module existe ; il doit AUSSI etre branche : phase 4 du pipeline, alerte d'echec, et la cle dans le workflow."""
    def test_pipeline_phase_4_appelle_le_second_canal(self):
        s = (RACINE / "src" / "pipeline.py").read_text(encoding="utf-8")
        i = s.index("Email NON envoye"); self.assertIn("alerte_mail_non_envoye(", s[i:i + 900])
        self.assertIn("repli(envoyer_graph_simple(", s)

    def test_poster_porte_un_user_agent_de_navigateur(self):
        # Cloudflare devant api.resend.com renvoie 1010 (signature refusee) a l'agent urllib par defaut (essai reel du 07/12/2026).
        s = (RACINE / "src" / "alerte_resend.py").read_text(encoding="utf-8")
        self.assertIn('"User-Agent": UA_NAVIGATEUR', s); self.assertTrue(AR.UA_NAVIGATEUR.startswith("Mozilla/5.0"))

    def test_workflow_passe_la_cle_aux_deux_etapes(self):
        w = (RACINE / ".github" / "workflows" / "veille-ao.yml").read_text(encoding="utf-8")
        self.assertEqual(w.count("RESEND_API_KEY: ${{ secrets.RESEND_API_KEY }}"), 2)
        e = (RACINE / ".github" / "workflows" / "alerte-essai.yml").read_text(encoding="utf-8")
        self.assertIn("python -m src.alerte_resend --essai", e)


if __name__ == "__main__":
    unittest.main()
