# -*- coding: utf-8 -*-
"""Analiza las capturas FTSST del PC y abre un reporte en el navegador.

Uso (normalmente desde ANALIZAR_FTSST.bat):
    python analizar_ftsst.py [carpeta_de_capturas] [--todas] [--ultima]

- Por defecto lee  <usuario>\\Downloads\\Captures  y analiza solo las capturas
  cuyo TypeTest es "Five Times Sit to Stand".
- --todas  : analiza cualquier JSON de captura (p. ej. las grabadas antes como
             "Timed up and Go" con el protocolo de 5 repeticiones).
- --ultima : solo la captura mas reciente.
Escribe en  <carpeta>\\analisis_ftsst\\  : indice.html, un reporte por toma y resumen.csv.
Detector EXPERIMENTAL: no es un dispositivo medico ni esta validado clinicamente.
"""
import csv, html, json, os, sys, webbrowser, datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ftsst_detector as fd

FIVE = "Five Times Sit to Stand"


def find_captures(folder, todas):
    items = []
    for name in os.listdir(folder):
        if not name.lower().endswith(".json") or name.lower() == "history.json":
            continue
        path = os.path.join(folder, name)
        try:
            data = fd.load_capture(path)
        except Exception:
            continue
        if not isinstance(data, dict) or "CaptureTest" not in data:
            continue
        tipo = data.get("TypeTest") or data.get("Capture", {}).get("TypeTest") or ""
        if not todas and tipo != FIVE:
            continue
        items.append((os.path.getmtime(path), path, tipo, data))
    items.sort()
    return items


def run_one(data, label):
    cfg = fd.DetectorConfig()
    try:
        return fd.analyze(data, cfg, source_name=label), False
    except fd.NoUsableSignalError:
        cfg2 = fd.DetectorConfig(allow_untracked_2d=True)
        return fd.analyze(data, cfg2, source_name=label), True


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    todas = "--todas" in argv
    ultima = "--ultima" in argv
    folder = args[0] if args else os.path.join(os.path.expanduser("~"), "Downloads", "Captures")
    if not os.path.isdir(folder):
        print("No existe la carpeta:", folder)
        return 2
    items = find_captures(folder, todas)
    if ultima:
        items = items[-1:]
    if not items:
        print("No hay capturas para analizar en", folder)
        print('(Por defecto solo "%s". Usa --todas para analizar cualquier captura.)' % FIVE)
        return 1

    out = os.path.join(folder, "analisis_ftsst")
    os.makedirs(out, exist_ok=True)
    rows, links = [], []
    for i, (mt, path, tipo, data) in enumerate(items, 1):
        fecha = datetime.datetime.fromtimestamp(mt).strftime("%Y-%m-%d %H:%M")
        label = "toma_%02d (%s)" % (i, fecha)  # sin nombre del paciente
        try:
            an, modo2d = run_one(data, label)
        except (fd.CaptureFormatError, fd.NoUsableSignalError) as exc:
            rows.append({"toma": i, "fecha": fecha, "estado": "ERROR: %s" % exc})
            continue
        r = an.result
        fn = "toma_%02d.html" % i
        with open(os.path.join(out, fn), "w", encoding="utf-8") as fh:
            fh.write(fd.render_html(an))
        links.append((i, fn))
        rows.append({
            "toma": i, "fecha": fecha, "tipo_en_app": tipo, "estado": r["status"] + (" (2D baja calidad)" if modo2d else ""),
            "repeticiones": r["repetitions_detected"],
            "tiempo_hasta_de_pie_s": r.get("total_time_to_stand_s"),
            "tiempo_hasta_sentarse_s": r.get("total_time_to_sit_s"),
            "reporte": fn,
        })

    keys = ["toma", "fecha", "tipo_en_app", "estado", "repeticiones",
            "tiempo_hasta_de_pie_s", "tiempo_hasta_sentarse_s", "reporte"]
    with open(os.path.join(out, "resumen.csv"), "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=keys, extrasaction="ignore")
        w.writeheader(); w.writerows(rows)

    tr = "".join(
        "<tr><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>" % (
            r["toma"], html.escape(str(r.get("fecha", ""))), html.escape(str(r.get("estado", ""))),
            r.get("repeticiones", ""), r.get("tiempo_hasta_de_pie_s", ""), r.get("tiempo_hasta_sentarse_s", ""),
            ('<a href="%s">ver</a>' % r["reporte"]) if r.get("reporte") else "")
        for r in rows)
    idx = ("<!doctype html><meta charset='utf-8'><title>FTSST analisis</title>"
           "<style>body{font-family:Segoe UI,Arial;margin:24px}table{border-collapse:collapse}"
           "td,th{border:1px solid #bbb;padding:6px 12px;text-align:right}th{background:#eee}</style>"
           "<h2>FTSST: analisis de capturas</h2>"
           "<p>Detector experimental (%s). Tiempo 'hasta de pie' = regla SPPB; 'hasta sentarse' = regla Shirley Ryan. "
           "No es un dispositivo medico ni esta validado clinicamente.</p>"
           "<table><tr><th>Toma</th><th>Fecha</th><th>Estado</th><th>Reps</th><th>Hasta de pie (s)</th>"
           "<th>Hasta sentarse (s)</th><th>Reporte</th></tr>%s</table>" % (fd.DETECTOR_VERSION, tr))
    ip = os.path.join(out, "indice.html")
    with open(ip, "w", encoding="utf-8") as fh:
        fh.write(idx)
    print("Analizadas %d capturas. Resultados en: %s" % (len(rows), out))
    try:
        webbrowser.open("file:///" + ip.replace("\\", "/"))
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
