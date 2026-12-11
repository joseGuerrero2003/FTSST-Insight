import os as _os, sys as _sys
SCRIPTS_DIR = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "..", "scripts")
if SCRIPTS_DIR not in _sys.path:
    _sys.path.insert(0, SCRIPTS_DIR)
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Pruebas del detector FTSST con capturas SINTETICAS.

Que demuestran estas pruebas y que NO:
  * SI: que el codigo hace lo que se diseno (cuenta bien, maneja ruido, huecos,
    velocidades distintas, entradas raras) sobre senales cuya verdad conozco.
  * NO: que el diseno (umbrales 15%/85%, senal Head+SpineBase) coincida con el
    movimiento real de pacientes. Eso solo lo dice una grabacion real
    comparada contra video/cronometro (OE5).

Ejecutar:  python -m unittest test_ftsst_detector -v
"""
import json
import os
import random
import tempfile
import unittest

import ftsst_detector as fd


# ---------------------------------------------------------------------------
# Generador de senal ideal (minimum-jerk) con verdad conocida
# ---------------------------------------------------------------------------
def _minjerk(u: float) -> float:
    u = max(0.0, min(1.0, u))
    return 10 * u ** 3 - 15 * u ** 4 + 6 * u ** 5


def build_profile(reps, lead=1.5, tail=1.5, start_standing=False):
    """reps: lista de dicts {rise, top, descend, sit} en segundos.
    Devuelve f(t) -> nivel 0..1 y la duracion total."""
    segs = []  # (t_ini, t_fin, tipo)
    t = 0.0
    if start_standing:
        segs.append((t, t + 1.0, "top"))
        t += 1.0
        segs.append((t, t + 0.9, "descend"))
        t += 0.9
    segs.append((t, t + lead, "sit"))
    t += lead
    for r in reps:
        segs.append((t, t + r["rise"], "rise"));    t += r["rise"]
        segs.append((t, t + r["top"], "top"));      t += r["top"]
        segs.append((t, t + r["descend"], "descend")); t += r["descend"]
        segs.append((t, t + r["sit"], "sit"));      t += r["sit"]
    segs.append((t, t + tail, "sit"))
    total = t + tail

    def f(tt):
        for a, b, kind in segs:
            if a <= tt < b:
                u = (tt - a) / (b - a)
                if kind == "rise":
                    return _minjerk(u)
                if kind == "descend":
                    return 1.0 - _minjerk(u)
                return 1.0 if kind == "top" else 0.0
        return 0.0
    return f, total


def truth_events(f, total, seat_off=0.15, stand=0.85, dt=0.001):
    """Cruces de umbral de la senal limpia: la 'verdad' contra la que compara el detector."""
    out, state, cur = [], "S", None
    t = 0.0
    prev = f(0.0)
    while t < total:
        t += dt
        x = f(t)
        if state == "S" and prev <= seat_off < x:
            cur = {"t_start": t}; state = "R"
        elif state == "R" and prev < stand <= x:
            cur["t_stand"] = t; state = "T"
        elif state == "T" and prev >= stand > x:
            cur["t_descent"] = t; state = "D"
        elif state == "D" and prev > seat_off >= x:
            cur["t_end"] = t; out.append(cur); state = "S"
        prev = x
    return out


def make_capture(f, total, *, noise=0.0, seed=1, fps=30.0, dropouts=(), type_test="Timed up and Go",
                 head_always_lost=False, z_of_t=None):
    """JSON con el formato exacto de mhealth-emotion-intel. Altura h = base + amp*nivel; y_json = -h."""
    rng = random.Random(seed)
    frames = []
    n = int(total * fps)
    for i in range(n):
        t = i / fps + rng.uniform(-0.004, 0.004) * (i > 0)   # jitter del reloj de software
        t = max(0.0, t)
        lvl = f(t)

        def tracked(name):
            if name == "Head" and head_always_lost:
                return False
            return not any(a <= t <= b and name in names for a, b, names in dropouts)

        head_h = 0.10 + 0.35 * lvl + rng.gauss(0, noise)
        spine_h = -0.35 + 0.22 * lvl + rng.gauss(0, noise)
        # Perspectiva: la altura aparente en imagen escala como 1/Z (modelo pinhole).
        z = 2.5 if z_of_t is None else z_of_t(t)
        k = 2.5 / z
        joints = []
        for name, h in (("Head", head_h), ("SpineBase", spine_h)):
            ok = tracked(name)
            joints.append({
                "Id": "x", "SkeletonLocationId": "x", "JointType": name,
                "JointTrackingState": "Tracked" if ok else "NotTracked",
                "JointPointX": 0.05 if ok else 0.0,
                "JointPointY": -h * k if ok else 0.0,
                "JointPointZ": z if ok else 0.0,
            })
        frames.append({"Timestamp": int(round(t * 1000)), "TrackingState": "Tracked", "JointLocation": joints})

    return {"Id": "t", "TypeTest": type_test, "Camera": "Intel RealSense D455",
            "CaptureTest": {"Protocol": "p", "KinectMachineStatus": [{"SkeletonLocation": frames}]}}


def five(speed=1.0):
    return [{"rise": 0.8 * speed, "top": 0.2 * speed, "descend": 0.8 * speed, "sit": 0.2 * speed}] * 5


# ---------------------------------------------------------------------------
class TestDetector(unittest.TestCase):

    # Prueba 1 del documento: una repeticion -> count = 1
    def test_01_one_rep(self):
        f, total = build_profile(five()[:1])
        res = fd.analyze(make_capture(f, total)).result
        self.assertEqual(res["repetitions_detected"], 1)
        self.assertEqual(res["status"], "warning")
        self.assertTrue(any("esperaban 5" in w for w in res["warnings"]))
        self.assertIsNone(res["total_time_to_stand_s"])

    # Prueba 2: cinco repeticiones, sin duplicados ni perdidas, tiempos fieles a la verdad
    def test_02_five_reps_and_times(self):
        f, total = build_profile(five())
        res = fd.analyze(make_capture(f, total)).result
        self.assertEqual(res["repetitions_detected"], 5)
        self.assertEqual(res["status"], "ok", res["warnings"])
        truth = truth_events(f, total)
        self.assertEqual(len(truth), 5)
        for rp, tr in zip(res["repetition_data"], truth):
            self.assertAlmostEqual(rp["start_time"], tr["t_start"], delta=0.10)
            self.assertAlmostEqual(rp["end_time"], tr["t_end"], delta=0.10)
            self.assertAlmostEqual(rp["duration"], tr["t_end"] - tr["t_start"], delta=0.12)
        self.assertAlmostEqual(res["total_time_to_stand_s"], truth[4]["t_stand"] - truth[0]["t_start"], delta=0.12)
        self.assertAlmostEqual(res["total_time_to_sit_s"], truth[4]["t_end"] - truth[0]["t_start"], delta=0.12)

    # Prueba 3: distintas velocidades de ejecucion (rapido ~1.2 s/rep, lento ~3.5 s/rep)
    def test_03_speeds(self):
        for speed in (0.6, 1.0, 1.75):
            with self.subTest(speed=speed):
                f, total = build_profile(five(speed))
                res = fd.analyze(make_capture(f, total)).result
                self.assertEqual(res["repetitions_detected"], 5)
                self.assertEqual(res["status"], "ok", res["warnings"])

    # Prueba 4: ruido de camara (sigma = ~4% de la excursion de la cabeza)
    def test_04_noise(self):
        f, total = build_profile(five())
        for seed in range(1, 8):
            with self.subTest(seed=seed):
                res = fd.analyze(make_capture(f, total, noise=0.015, seed=seed)).result
                self.assertEqual(res["repetitions_detected"], 5)

    # Prueba 5a: perdida corta de tracking (0.2 s en pleno ascenso) -> se recupera por interpolacion
    def test_05a_short_dropout(self):
        f, total = build_profile(five())
        truth = truth_events(f, total)
        a = truth[2]["t_start"] + 0.2
        cap = make_capture(f, total, dropouts=[(a, a + 0.2, ("Head", "SpineBase"))])
        res = fd.analyze(cap).result
        self.assertEqual(res["repetitions_detected"], 5)
        self.assertFalse(any(rp["low_confidence"] for rp in res["repetition_data"]))

    # Prueba 5b: un hueco LARGO que se traga un movimiento completo: no inventa la repeticion,
    # cuenta 4, y el aviso dice en que segundos esta el hueco.
    def test_05b_long_dropout_swallowing_a_rep(self):
        f, total = build_profile(five())
        truth = truth_events(f, total)
        a = truth[2]["t_start"] + 0.1
        cap = make_capture(f, total, dropouts=[(a, a + 1.0, ("Head", "SpineBase"))])
        res = fd.analyze(cap).result
        self.assertEqual(res["repetitions_detected"], 4)
        self.assertEqual(res["status"], "warning")
        self.assertIsNone(res["total_time_to_stand_s"])
        gap_msgs = [w for w in res["warnings"] if "hueco" in w]
        self.assertTrue(gap_msgs)
        self.assertIn(f"{a:.1f}", " ".join(gap_msgs))        # nombra el segundo del hueco

    # Prueba 5c: hueco largo DURANTE el descenso (ya paso por 'de pie'): la repeticion se detecta
    # pero queda marcada como de baja confianza.
    def test_05c_long_dropout_during_descent_flags_rep(self):
        f, total = build_profile(five())
        truth = truth_events(f, total)
        a = truth[2]["t_descent"] - 0.05
        cap = make_capture(f, total, dropouts=[(a, a + 0.9, ("Head", "SpineBase"))])
        res = fd.analyze(cap).result
        self.assertEqual(res["repetitions_detected"], 5)
        self.assertEqual(res["status"], "warning")
        flagged = [rp["repetition"] for rp in res["repetition_data"] if rp["low_confidence"]]
        self.assertIn(3, flagged)
        self.assertNotIn(1, flagged)

    # Prueba 5d: hueco largo mientras esta SENTADO entre repeticiones: no afecta ninguna
    # repeticion (no se marca ninguna), pero igual se avisa.
    def test_05d_long_dropout_while_seated(self):
        f, total = build_profile(five(), lead=3.0)
        cap = make_capture(f, total, dropouts=[(0.2, 1.4, ("Head", "SpineBase"))])
        res = fd.analyze(cap).result
        self.assertEqual(res["repetitions_detected"], 5)
        self.assertFalse(any(rp["low_confidence"] for rp in res["repetition_data"]))
        self.assertTrue(any("hueco" in w for w in res["warnings"]))

    # Si una articulacion se pierde por completo, usa la otra y lo dice
    def test_06_one_signal_lost(self):
        f, total = build_profile(five())
        res = fd.analyze(make_capture(f, total, head_always_lost=True)).result
        self.assertEqual(res["signals_used"], ["SpineBase"])
        self.assertEqual(res["repetitions_detected"], 5)
        self.assertTrue(any("Head" in w for w in res["warnings"]))

    # Mas repeticiones de las esperadas: cuenta todas, avisa, y el total usa las primeras 5
    def test_07_six_reps(self):
        f, total = build_profile(five() + five()[:1])
        res = fd.analyze(make_capture(f, total)).result
        self.assertEqual(res["repetitions_detected"], 6)
        self.assertEqual(res["status"], "warning")
        self.assertIsNotNone(res["total_time_to_stand_s"])

    # Grabacion que empieza con el paciente de pie: ese 'de pie' inicial NO cuenta como repeticion
    def test_08_starts_standing(self):
        f, total = build_profile(five(), start_standing=True)
        res = fd.analyze(make_capture(f, total)).result
        self.assertEqual(res["repetitions_detected"], 5)
        self.assertTrue(any("empieza" in w for w in res["warnings"]))

    # Registro que termina estando de pie (protocolo clasico): rep 5 sin contacto con la silla
    def test_09_ends_standing(self):
        reps = five()
        f, total = build_profile(reps[:4] + [{"rise": 0.8, "top": 5.0, "descend": 0.0001, "sit": 0.0}], tail=0.0)
        res = fd.analyze(make_capture(f, total - 4.0)).result   # se corta cuando sigue de pie
        self.assertEqual(res["repetitions_detected"], 5)
        self.assertIsNotNone(res["total_time_to_stand_s"])
        self.assertIsNone(res["total_time_to_sit_s"])

    # Sin movimiento -> error claro, no un resultado inventado
    def test_10_no_movement(self):
        f, total = build_profile([])
        with self.assertRaises(fd.NoUsableSignalError):
            fd.analyze(make_capture(f, total + 5, noise=0.002))

    # JSON ajeno -> error de formato claro
    def test_11_bad_format(self):
        with self.assertRaises(fd.CaptureFormatError):
            fd.analyze({"algo": "otro formato"})
        with self.assertRaises(fd.CaptureFormatError):
            fd.analyze({"CaptureTest": {"KinectMachineStatus": [{"SkeletonLocation": []}]}})

    # La etiqueta TypeTest de la app NO afecta la deteccion
    def test_12_type_test_label_is_irrelevant(self):
        f, total = build_profile(five())
        for label in ("Timed up and Go", "Gait Analysis", "Five Times Sit to Stand"):
            res = fd.analyze(make_capture(f, total, type_test=label)).result
            self.assertEqual(res["repetitions_detected"], 5)

    # El resultado no debe filtrar datos personales del paciente
    def test_13_no_patient_data_in_result(self):
        f, total = build_profile(five())
        cap = make_capture(f, total)
        cap["Patient"] = {"Name": "ANA", "Lastname": "PEREZ", "NumberId": "123456789"}
        cap["Name"] = "MEDIDOR"
        blob = json.dumps(fd.analyze(cap).result, ensure_ascii=False)
        for secret in ("ANA", "PEREZ", "123456789", "MEDIDOR"):
            self.assertNotIn(secret, blob)

    # Linea de comandos de punta a punta: archivo -> resultado .json + reporte .html
    def test_14_cli_roundtrip(self):
        f, total = build_profile(five())
        with tempfile.TemporaryDirectory() as d:
            src, out, rep = (os.path.join(d, n) for n in ("c.json", "r.json", "r.html"))
            with open(src, "w", encoding="utf-8") as fh:
                json.dump(make_capture(f, total, noise=0.01), fh)
            code = fd.main([src, "--out", out, "--html", rep])
            self.assertEqual(code, 0)
            with open(out, encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)["repetitions_detected"], 5)
            with open(rep, encoding="utf-8") as fh:
                html_text = fh.read()
            self.assertIn("<svg", html_text)
            self.assertIn("Rep 5", html_text)
            self.assertEqual(fd.main([os.path.join(d, "no_existe.json")]), 2)



class TestProtocoloYPerspectiva(unittest.TestCase):
    """Casos reales observados el 2026-10-08: 5 repeticiones y luego caminar hacia la camara."""

    @staticmethod
    def _walk_case(top_final=9.0):
        reps = five()
        reps[-1] = dict(reps[-1], top=top_final)
        f, total = build_profile(reps)
        truth = truth_events(f, total)
        t_walk0 = truth[4]["t_stand"] + 1.5          # empieza a caminar 1.5 s despues de pararse
        t_walk1 = truth[4]["t_stand"] + top_final - 1.5

        def z(t):  # 3.5 m -> 1.2 m -> 3.5 m (hacia la camara y de vuelta)
            if t < t_walk0 or t > t_walk1:
                return 3.5
            u = (t - t_walk0) / (t_walk1 - t_walk0)
            return 3.5 - 2.3 * (1 - abs(2 * u - 1))
        return f, total, truth, z

    def test_20_terminal_rep_stays_standing(self):
        f, total, truth, _ = self._walk_case()
        res = fd.analyze(make_capture(f, total)).result
        self.assertEqual(res["repetitions_detected"], 5)
        last = res["repetition_data"][4]
        self.assertTrue(last["terminal"])
        self.assertIsNone(last["descent_time"])
        self.assertIsNone(res["total_time_to_sit_s"])
        expected = truth[4]["t_stand"] - truth[0]["t_start"]
        self.assertAlmostEqual(res["total_time_to_stand_s"], expected, delta=0.05)
        self.assertEqual(res["status"], "ok")
        self.assertTrue(res["notes"])

    def test_21_walk_toward_camera_needs_perspective_fix(self):
        f, total, truth, z = self._walk_case()
        cap = make_capture(f, total, z_of_t=z)
        good = fd.analyze(cap).result
        self.assertEqual(good["repetitions_detected"], 5)
        expected = truth[4]["t_stand"] - truth[0]["t_start"]
        self.assertAlmostEqual(good["total_time_to_stand_s"], expected, delta=0.06)
        # Sin la correccion la senal queda dominada por el recorrido: el resultado ya no es fiable.
        bad = fd.analyze(cap, fd.DetectorConfig(perspective_correction=False)).result
        ok_bad = (bad["repetitions_detected"] == 5 and bad["total_time_to_stand_s"] is not None
                  and abs(bad["total_time_to_stand_s"] - expected) < 0.06)
        self.assertFalse(ok_bad, "se esperaba que SIN correccion el caso con recorrido fallara")

    def test_22_gap_after_test_is_note_not_warning(self):
        f, total, truth, z = self._walk_case()
        a = truth[4]["t_stand"] + 2.5
        cap = make_capture(f, total, z_of_t=z, dropouts=[(a, a + 2.0, ("Head",))])
        res = fd.analyze(cap).result
        self.assertEqual(res["status"], "ok")
        self.assertFalse(any("hueco" in w for w in res["warnings"]))
        self.assertTrue(any("hueco" in n for n in res["notes"]))

    def test_23_gap_inside_test_still_warns(self):
        f, total, truth, z = self._walk_case()
        a = truth[1]["t_start"] + 0.1
        cap = make_capture(f, total, z_of_t=z, dropouts=[(a, a + 0.8, ("Head",))])
        res = fd.analyze(cap).result
        self.assertTrue(any("hueco" in w for w in res["warnings"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)