# -*- coding: utf-8 -*-
"""Puente entre Vimov y el detector FTSST.

Uso (lo lanza CaptureController con el Python empotrado de Vimov):
    python ftsst_run.py <captura.json> <carpeta_de_salida>

Escribe en <carpeta_de_salida>:  <captura>.ftsst.json  y  <captura>.ftsst.html
Imprime UNA linea JSON en stdout:
    {"status": "ok|warning|error", "message": "<texto para el medico>",
     "result_path": "...", "report_path": "..."}
Codigos de salida: 0 = ok, 1 = advertencias, 2 = error (no se pudo analizar).
No modifica la captura original. Detector EXPERIMENTAL, no es un dispositivo medico.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ftsst_detector as fd  # noqa: E402


def _fmt(x):
    return "-" if x is None else f"{x:.2f}".replace(".", ",")


def build_message(res):
    exp = res.get("repetitions_expected", 5)
    det = res.get("repetitions_detected", 0)
    lines = ["Análisis FTSST (experimental)"]
    if det != exp:
        lines.append(f"Estado: INCOMPLETA ({det} de {exp} repeticiones detectadas)")
    elif res.get("status") != "ok":
        lines.append(f"Estado: completa, con advertencias ({det} de {exp} repeticiones)")
    else:
        lines.append(f"Estado: completa ({det} de {exp} repeticiones)")
    lines.append(f"Tiempo total hasta sentarse: {_fmt(res.get('total_time_to_sit_s'))} s")
    reps = res.get("repetition_data") or []
    if reps:
        lines.append("Tiempo por repetición: "
                     + ", ".join(f"{r['repetition']}) {_fmt(r.get('duration'))} s" for r in reps))
    if reps and (reps[-1].get("stand_dwell") or 0) > 2.0:
        lines.append(f"Nota: la repetición {reps[-1]['repetition']} incluye {_fmt(reps[-1]['stand_dwell'])} s de pausa de pie "
                     "antes de sentarse.")
    for w in res.get("warnings") or []:
        lines.append("Advertencia: " + str(w))
    if any(r.get("low_confidence") for r in reps):
        lines.append("Advertencia: alguna repetición tiene baja confianza.")
    return "\n".join(lines)


def run(capture_path, out_dir):
    base = os.path.splitext(os.path.basename(capture_path))[0]
    result_path = os.path.join(out_dir, base + ".ftsst.json")
    report_path = os.path.join(out_dir, base + ".ftsst.html")
    try:
        capture = fd.load_capture(capture_path)
        cfg = fd.DetectorConfig()
        try:
            an = fd.analyze(capture, cfg, source_name=capture_path)
        except fd.NoUsableSignalError:
            raise
        os.makedirs(out_dir, exist_ok=True)
        with open(result_path, "w", encoding="utf-8") as fh:
            json.dump(an.result, fh, ensure_ascii=False, indent=2)
        with open(report_path, "w", encoding="utf-8") as fh:
            fh.write(fd.render_html(an))
        res = an.result
        bad = res.get("status") != "ok" or bool(res.get("warnings")) or \
            any(r.get("low_confidence") for r in (res.get("repetition_data") or []))
        return {"status": "warning" if bad else "ok", "message": build_message(res),
                "result_path": result_path, "report_path": report_path}, (1 if bad else 0)
    except (fd.CaptureFormatError, fd.NoUsableSignalError) as exc:
        return {"status": "error",
                "message": "No se pudo analizar la toma FTSST: " + str(exc) +
                           "\nLa captura se guardó; repita la toma si es necesario.",
                "result_path": "", "report_path": ""}, 2
    except Exception as exc:  # nunca dejar a Vimov sin respuesta
        return {"status": "error", "message": "Error inesperado en el análisis FTSST: " + repr(exc),
                "result_path": "", "report_path": ""}, 2


def main(argv):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if len(argv) != 3:
        print(json.dumps({"status": "error", "message": "uso: ftsst_run.py <captura.json> <carpeta_salida>",
                          "result_path": "", "report_path": ""}, ensure_ascii=False))
        return 2
    out, code = run(argv[1], argv[2])
    print(json.dumps(out, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv))
