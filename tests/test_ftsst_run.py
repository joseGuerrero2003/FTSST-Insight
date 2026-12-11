import os as _os, sys as _sys
SCRIPTS_DIR = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "..", "scripts")
if SCRIPTS_DIR not in _sys.path:
    _sys.path.insert(0, SCRIPTS_DIR)
# -*- coding: utf-8 -*-
"""Pruebas del puente Vimov -> detector FTSST (scripts/ftsst_run.py).
Usan solo capturas SINTETICAS generadas por el helper del detector (sin datos personales)."""
import copy, json, os, subprocess, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, "..", "scripts")
sys.path.insert(0, SCRIPTS)
import ftsst_run  # noqa: E402

from test_ftsst_detector import make_capture, build_profile, five  # noqa: E402

FIVE_TYPE = "Five Times Sit to Stand"


def _write(tmp, name, obj):
    p = os.path.join(tmp, name)
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(obj, fh)
    return p


def _frames(cap):
    return cap["CaptureTest"]["KinectMachineStatus"][0]["SkeletonLocation"]


class FtsstRunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.out = os.path.join(self.tmp, "analisis_ftsst")
        f, total = build_profile(five())
        self.cap = make_capture(f, total + 2.0, noise=0.003, type_test=FIVE_TYPE)
        global DATA
        DATA = _write(self.tmp, "valida.json", self.cap)

    def test_captura_valida_cinco_repeticiones(self):
        out, code = ftsst_run.run(DATA, self.out)
        self.assertEqual(out["status"], "ok", out["message"])
        self.assertEqual(code, 0)
        self.assertIn("5 de 5", out["message"])
        self.assertTrue(os.path.isfile(out["result_path"]))
        self.assertTrue(os.path.isfile(out["report_path"]))
        res = json.load(open(out["result_path"], encoding="utf-8"))
        self.assertEqual(res["repetitions_detected"], 5)

    def test_no_modifica_ni_crea_json_junto_a_la_captura(self):
        before = open(DATA, "rb").read()
        ftsst_run.run(DATA, self.out)
        self.assertEqual(before, open(DATA, "rb").read())
        # los resultados van a una subcarpeta (el script de subida solo mira la carpeta raiz)
        self.assertEqual(sorted(os.listdir(self.tmp)), ["analisis_ftsst", "valida.json"])

    def test_hueco_de_tracking_genera_advertencia(self):
        f, total = build_profile(five())
        cap = make_capture(f, total + 2.0, type_test=FIVE_TYPE,
                           dropouts=[(4.0, 5.0, ("Head", "SpineBase"))])
        p = _write(self.tmp, "hueco.json", cap)
        out, code = ftsst_run.run(p, self.out)
        self.assertEqual((out["status"], code), ("warning", 1))
        self.assertIn("Advertencia", out["message"])

    def test_toma_incompleta_se_marca(self):
        cap = copy.deepcopy(self.cap)
        fr = _frames(cap)
        cap["CaptureTest"]["KinectMachineStatus"][0]["SkeletonLocation"] = fr[: len(fr) // 2]
        p = _write(self.tmp, "mitad.json", cap)
        out, code = ftsst_run.run(p, self.out)
        self.assertIn(out["status"], ("warning", "error"))
        self.assertNotEqual(code, 0)
        self.assertNotIn("5 de 5", out["message"])

    def test_captura_vacia_es_error_controlado(self):
        cap = copy.deepcopy(self.cap)
        cap["CaptureTest"]["KinectMachineStatus"][0]["SkeletonLocation"] = []
        p = _write(self.tmp, "vacia.json", cap)
        out, code = ftsst_run.run(p, self.out)
        self.assertEqual(out["status"], "error")
        self.assertEqual(code, 2)

    def test_json_sin_estructura_es_error_controlado(self):
        p = _write(self.tmp, "raro.json", {"hola": 1})
        out, code = ftsst_run.run(p, self.out)
        self.assertEqual((out["status"], code), ("error", 2))

    def test_archivo_inexistente_es_error_controlado(self):
        out, code = ftsst_run.run(os.path.join(self.tmp, "no_existe.json"), self.out)
        self.assertEqual((out["status"], code), ("error", 2))

    def test_sin_tracking_no_inventa_resultado(self):
        cap = copy.deepcopy(self.cap)
        for fr in _frames(cap):
            for j in fr["JointLocation"]:
                j["JointTrackingState"] = "NotTracked"
        p = _write(self.tmp, "sin_tracking.json", cap)
        out, code = ftsst_run.run(p, self.out)
        self.assertNotEqual(out["status"], "ok")
        self.assertNotIn("5 de 5", out["message"])

    def test_cli_imprime_una_linea_json(self):
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "ftsst_run.py"), DATA, self.out],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(r.stdout.strip().splitlines()), 1)
        self.assertEqual(json.loads(r.stdout)["status"], "ok")

    def test_cli_argumentos_incorrectos(self):
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "ftsst_run.py")],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(json.loads(r.stdout)["status"], "error")


if __name__ == "__main__":
    unittest.main()
