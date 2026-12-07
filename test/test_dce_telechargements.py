"""Gate : copie du zip du DCE dans le dossier Telechargements du DG (decision DG 07/12/2026) — disque temporaire, aucun reseau.
Nom stable DCE_<ref>_<org>.zip, ecrasement de la copie precedente, dossier cree, echec nomme sans exception, et le branchement
reel dans dce_to_blob (etape 1b, avant l'envoi Azure qui reste) + la cle de config lue par le workflow.
Lancer : python -m unittest test.test_dce_telechargements"""
import json
import tempfile
import unittest
from pathlib import Path

from src.dce_to_blob import copier_vers_telechargements

RACINE = Path(__file__).resolve().parent.parent


class TestCopie(unittest.TestCase):
    def test_copie_nom_stable_et_dossier_cree(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "DCE_1067033.zip"; src.write_bytes(b"PK\x03\x04zip")
            dest_dir = Path(d) / "Telechargements" / "sous"
            r = copier_vers_telechargements(src, dest_dir, "1067033", "sk")
            self.assertTrue(r["ok"], r)
            self.assertEqual(Path(r["chemin"]).name, "DCE_1067033_sk.zip")
            self.assertEqual(Path(r["chemin"]).read_bytes(), b"PK\x03\x04zip")

    def test_caracteres_interdits_remplaces_et_ecrasement(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "a.zip"; src.write_bytes(b"v1")
            r1 = copier_vers_telechargements(src, d, "40/2026/CZ", "cz:1")
            self.assertEqual(Path(r1["chemin"]).name, "DCE_40-2026-CZ_cz-1.zip")
            src.write_bytes(b"v2")
            r2 = copier_vers_telechargements(src, d, "40/2026/CZ", "cz:1")
            self.assertEqual(r1["chemin"], r2["chemin"]); self.assertEqual(Path(r2["chemin"]).read_bytes(), b"v2")

    def test_echec_nomme_sans_exception(self):
        with tempfile.TemporaryDirectory() as d:
            r = copier_vers_telechargements(Path(d) / "absent.zip", d, "x", "y")
            self.assertFalse(r["ok"]); self.assertIn("FileNotFoundError", r["motif"])


class TestBranchement(unittest.TestCase):
    def test_etape_1b_avant_azure_et_config(self):
        s = (RACINE / "src" / "dce_to_blob.py").read_text(encoding="utf-8")
        i = s.index("copier_vers_telechargements(zip_path"); j = s.index("blob_name, public_url, size = upload_blob_with_sas(")
        self.assertLess(i, j, "la copie locale precede l'envoi Azure, qui reste")
        self.assertIn("racine_telechargements", s); self.assertIn("STEP1b", s)
        cfg = json.loads((RACINE / "config.json").read_text(encoding="utf-8"))
        self.assertTrue(cfg["stockage_local"]["racine_telechargements"].lower().endswith("downloads"))


if __name__ == "__main__":
    unittest.main()
