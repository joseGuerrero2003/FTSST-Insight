# -*- coding: utf-8 -*-
"""Recalcula las cifras de la evaluación a partir de docs/resultados_evaluacion.csv.

Uso:  python scripts/resumen_evaluacion.py [ruta_al_csv]
"""
import csv
import os
import statistics as st
import sys


def leer(path):
    with open(path, encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def num(x):
    return float(x) if x not in ("", None) else None


def resumen(nombre, difs):
    m, s = st.mean(difs), st.stdev(difs)
    print(f"{nombre}: n={len(difs)}  media={m:+.2f} s  DE={s:.2f} s  "
          f"límites de acuerdo {m - 1.96 * s:+.2f} a {m + 1.96 * s:+.2f} s")


def main(argv):
    aqui = os.path.dirname(os.path.abspath(__file__))
    path = argv[1] if len(argv) > 1 else os.path.join(aqui, "..", "docs", "resultados_evaluacion.csv")
    filas = leer(path)
    print(f"Tomas: {len(filas)}; con 5 repeticiones: {sum(f['repeticiones_detectadas'] == '5' for f in filas)}")
    dv = [num(f["tiempo_detector_s"]) - num(f["tiempo_video_s"]) for f in filas if f["sesion"] == "2"]
    resumen("Detector - video (sesión 2)", dv)
    print(f"  tomas con |diferencia| < 0,5 s: {sum(abs(d) < 0.5 for d in dv)} de {len(dv)}")
    dc = [num(f["tiempo_detector_s"]) - st.mean([num(f["cronometro_1_s"]), num(f["cronometro_2_s"])])
          for f in filas if f["cronometro_1_s"]]
    resumen("Detector - promedio de cronómetros (sesión 2)", dc)
    cc = [abs(num(f["cronometro_1_s"]) - num(f["cronometro_2_s"])) for f in filas if f["cronometro_1_s"]]
    print(f"Entre los dos cronómetros: media={st.mean(cc):.2f} s, máximo={max(cc):.2f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
