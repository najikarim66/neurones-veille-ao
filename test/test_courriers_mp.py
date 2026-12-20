"""Gate : courriers de MP au DG (DG 20/12/2026). Le runner est le facteur : il envoie ce que MP a depose dans
mp_courriers (envoye_le null), dans l'ordre de creation, marque envoye_le, ecrit l'echec sur le courrier sans
l'effacer, n'envoie rien en dry-run, lit les destinataires dans mp_config (sinon le DG seul), et ne porte
AUCUNE regle metier (aucun calcul de date ici).
Lancer : python -m unittest test.test_courriers_mp  (venv veille)"""
import unittest
from datetime import datetime, timezone

from src.courriers_mp import envoyer_courriers, en_attente, DESTINATAIRES_DEFAUT, MAX_PAR_PASSAGE

MAINTENANT = datetime(2026, 12, 20, 14, 0, tzinfo=timezone.utc)


def courrier(i, cree, envoye=None, **kw):
    d = {"id": i, "type_doc": "courrier", "destinataire": "dg", "sujet": f"MP — {i}", "texte": f"texte {i}", "html": f"<p>{i}</p>", "cree_le": cree}
    if envoye is not None:
        d["envoye_le"] = envoye
    d.update(kw)
    return d


class FakeContainer:
    def __init__(self, docs=None, items=None, casse=False):
        self.docs, self.items, self.upserts, self.casse = list(docs or []), dict(items or {}), [], casse

    def query_items(self, q, enable_cross_partition_query=True):
        if self.casse:
            raise RuntimeError("conteneur absent")
        # Le filtre SQL (envoye_le non defini ou null) est rejoue ici.
        return [d for d in self.docs if d.get("type_doc") == "courrier" and d.get("envoye_le") is None]

    def read_item(self, item, partition_key):
        if item not in self.items:
            raise KeyError(item)
        return self.items[item]

    def upsert_item(self, body):
        self.upserts.append(body)
        self.items[body["id"]] = body


class FakeDb:
    def __init__(self, courriers, cfg=None, casse=False):
        self.c = {"mp_courriers": FakeContainer(courriers, casse=casse), "mp_config": FakeContainer(items=cfg)}

    def get_container_client(self, nom):
        return self.c[nom]


class TestEnAttente(unittest.TestCase):
    def test_ordre_et_filtre(self):
        c = FakeContainer([courrier("b", "2026-12-20T10:00:00Z"), courrier("a", "2026-12-19T10:00:00Z"), courrier("z", "2026-12-18T10:00:00Z", envoye="2026-12-18T11:00:00Z")])
        self.assertEqual([d["id"] for d in en_attente(c)], ["a", "b"])


class TestEnvoyer(unittest.TestCase):
    def test_envoi_marque_envoye_le_au_dg(self):
        envois = []
        db = FakeDb([courrier("a", "2026-12-20T10:00:00Z")])
        b = envoyer_courriers(db, lambda to, s, h: envois.append((to, s, h)) or {"sent": True}, maintenant=MAINTENANT)
        self.assertEqual((b["attente"], b["envoyes"], b["echecs"]), (1, 1, 0))
        self.assertEqual(envois[0][0], DESTINATAIRES_DEFAUT)
        self.assertEqual(envois[0][1], "MP — a")
        self.assertEqual(envois[0][2], "<p>a</p>")
        doc = db.c["mp_courriers"].items["a"]
        self.assertEqual(doc["envoye_le"], MAINTENANT.isoformat())
        self.assertEqual(doc["envoi"]["destinataires"], DESTINATAIRES_DEFAUT)
        # Deja envoye : plus rien ne part.
        db.c["mp_courriers"].docs = [doc]
        b2 = envoyer_courriers(db, lambda *a: envois.append(a) or {"sent": True}, maintenant=MAINTENANT)
        self.assertEqual((b2["attente"], b2["envoyes"]), (0, 0))
        self.assertEqual(len(envois), 1)

    def test_echec_ecrit_sur_le_courrier_sans_effacer(self):
        db = FakeDb([courrier("a", "2026-12-20T10:00:00Z", echecs=1)])
        b = envoyer_courriers(db, lambda *a: {"sent": False, "reason": "AADSTS7000215"}, maintenant=MAINTENANT)
        self.assertEqual((b["envoyes"], b["echecs"]), (0, 1))
        doc = db.c["mp_courriers"].items["a"]
        self.assertIsNone(doc.get("envoye_le"))
        self.assertEqual(doc["echecs"], 2)
        self.assertEqual(doc["dernier_echec"]["motif"], "AADSTS7000215")
        self.assertEqual(doc["texte"], "texte a")

    def test_dry_run_et_destinataires_configures(self):
        envois = []
        db = FakeDb([courrier("a", "2026-12-20T10:00:00Z")], cfg={"coffre_alerte": {"id": "coffre_alerte", "destinataires": ["x@neurones.ma", " "]}})
        envoyer_courriers(db, lambda to, s, h: envois.append(to) or {"sent": True}, appliquer=False, maintenant=MAINTENANT)
        self.assertEqual(envois, [])
        self.assertEqual(db.c["mp_courriers"].upserts, [])
        envoyer_courriers(db, lambda to, s, h: envois.append(to) or {"sent": True}, maintenant=MAINTENANT)
        self.assertEqual(envois, [["x@neurones.ma"]])

    def test_sans_html_le_texte_part_echappe(self):
        envois = []
        db = FakeDb([courrier("a", "2026-12-20T10:00:00Z", html=None, texte="A <b> & B")])
        envoyer_courriers(db, lambda to, s, h: envois.append(h) or {"sent": True}, maintenant=MAINTENANT)
        self.assertIn("A &lt;b&gt; &amp; B", envois[0])

    def test_conteneur_illisible_nomme_sans_exception(self):
        b = envoyer_courriers(FakeDb([], casse=True), lambda *a: {"sent": True}, maintenant=MAINTENANT)
        self.assertEqual(b["envoyes"], 0)
        self.assertEqual(b["motif"], "RuntimeError")

    def test_plafond_par_passage(self):
        docs = [courrier(f"c{i:02d}", f"2026-12-20T10:{i:02d}:00Z") for i in range(MAX_PAR_PASSAGE + 3)]
        db = FakeDb(docs)
        b = envoyer_courriers(db, lambda *a: {"sent": True}, maintenant=MAINTENANT)
        self.assertEqual((b["attente"], b["envoyes"]), (MAX_PAR_PASSAGE + 3, MAX_PAR_PASSAGE))


if __name__ == "__main__":
    unittest.main()
