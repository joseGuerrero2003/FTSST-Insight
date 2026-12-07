#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ftsst_detector.py  -  Detector OFFLINE de repeticiones del Five Times Sit-to-Stand
===========================================================================

Lee un JSON generado por mhealth-emotion-intel (Capture -> CaptureTest ->
KinectMachineStatus -> SkeletonLocation -> JointLocation) y devuelve:

  * cuantas repeticiones sentado-de pie-sentado detecto,
  * tiempo total del test,
  * tiempo de cada repeticion (y de sus fases),
  * advertencias cuando algo no cuadra (en vez de inventar un resultado).

Solo usa la libreria estandar de Python (>= 3.8): corre en cualquier PC sin
instalar nada.

ESTADO: EXPERIMENTAL (v0.1). Los umbrales por defecto son un punto de partida
razonable, NO estan calibrados contra video ni cronometro. Ver DetectorConfig.

Uso:
    python ftsst_detector.py captura.json
    python ftsst_detector.py captura.json --html reporte.html --out resultado.json
"""
from __future__ import annotations

import argparse
import html
import json
import math
import sys
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional, Tuple

DETECTOR_VERSION = "0.2.0-experimental"


# ---------------------------------------------------------------------------
# Errores propios (para fallar con mensajes claros, no con un traceback)
# ---------------------------------------------------------------------------
class CaptureFormatError(Exception):
    """El JSON no tiene la estructura esperada de mhealth-emotion-intel."""


class NoUsableSignalError(Exception):
    """No hay ninguna senal utilizable (sin movimiento o sin tracking)."""


# ---------------------------------------------------------------------------
# Configuracion
# ---------------------------------------------------------------------------
@dataclass
class DetectorConfig:
    # Articulaciones usadas. Su altura (-y) se normaliza y se promedia.
    signals: Tuple[str, ...] = ("Head", "SpineBase")

    expected_reps: int = 5

    # Correccion de perspectiva: "altura" = -y * z en lugar de -y. En el JSON y es
    # fraccion de imagen; si la persona se acerca a la camara (p. ej. camina hacia
    # ella despues de la prueba) la misma altura real ocupa mas imagen y la senal
    # se infla. Multiplicar por la distancia Z (metros) la devuelve a una escala
    # casi constante. Solo importa el cociente (la normalizacion posterior absorbe
    # la constante del campo de vision), por eso no hace falta el FOV.
    perspective_correction: bool = True

    # Modo de rescate para tomas donde la profundidad falla (Z=0, estado NotTracked)
    # pero MoveNet sigue dando X/Y 2D: usa la altura 2D de TODOS los frames, sin
    # correccion de perspectiva, y lo avisa como baja calidad. Los tiempos de los
    # eventos siguen siendo utiles; las amplitudes/velocidades NO son comparables.
    allow_untracked_2d: bool = False

    # Si tras la ultima repeticion esperada la persona sigue de pie mas de esto,
    # se considera que la prueba termino al ponerse de pie (protocolo FTSST) y
    # lo que venga despues (caminar, volver a sentarse) NO se analiza como parte
    # de esa repeticion.
    final_stand_max_dwell_s: float = 3.0

    # Remuestreo a rejilla uniforme (el timestamp del JSON es reloj de software
    # y tiene jitter; la rejilla uniforme hace que derivadas y suavizado sean
    # consistentes).
    resample_hz: float = 30.0

    # Huecos de tracking mas largos que esto se consideran "hueco largo": se
    # interpola igual (para no romper la senal) pero se avisa y se marcan las
    # repeticiones afectadas como de baja confianza.
    max_gap_s: float = 0.5

    # Suavizado: media movil simetrica (sin retraso de fase), aplicada 2 veces.
    smooth_window_s: float = 0.20

    # Nivel "sentado" y "de pie" de cada senal, estimados con percentiles de la
    # propia grabacion (robustos a picos de ruido).
    # low_percentile = 25: ancla "sentado" en la meseta de sentado. Con 5 la cabeza,
    # al inclinarse hacia adelante, baja mas que la meseta y la senal sentada
    # queda por encima del umbral de contacto con la silla, lo que fusionaba
    # repeticiones (calibrado con 51 tomas de 4 sesiones; sin conjunto de validacion
    # independiente).
    low_percentile: float = 25.0
    high_percentile: float = 95.0

    # Umbrales sobre la senal normalizada (0 = sentado, 1 = de pie).
    #   seat_off_level: cruzar hacia arriba = "despegue"; hacia abajo = "contacto con la silla".
    #   stand_level:    superar = "de pie"; bajar de el = "inicio del descenso".
    # Dos umbrales distintos = histeresis: el ruido cerca de un umbral no
    # genera repeticiones falsas.
    seat_off_level: float = 0.15
    stand_level: float = 0.85

    # Calidad minima de una senal para entrar al promedio.
    min_tracked_fraction: float = 0.60
    # Excursion minima (unidades del JSON, rango [-1,1] de imagen) para aceptar
    # que esa articulacion realmente se movio.
    min_range: float = 0.05


# ---------------------------------------------------------------------------
# Lectura del JSON
# ---------------------------------------------------------------------------
def load_capture(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            return json.load(fh)
    except (OSError, ValueError) as exc:
        raise CaptureFormatError(f"No se pudo leer '{path}' como JSON: {exc}") from exc


def _frames_from_capture(capture: dict) -> List[dict]:
    try:
        machines = capture["CaptureTest"]["KinectMachineStatus"]
        frames = machines[0]["SkeletonLocation"]
    except (KeyError, IndexError, TypeError) as exc:
        raise CaptureFormatError(
            "Estructura inesperada: se esperaba "
            "CaptureTest -> KinectMachineStatus[0] -> SkeletonLocation. "
            f"Detalle: {exc!r}"
        ) from exc
    if not isinstance(frames, list) or not frames:
        raise CaptureFormatError("La captura no contiene frames de esqueleto.")
    return frames


def extract_series(capture: dict, joint_names: Tuple[str, ...], perspective: bool = False,
                   untracked_2d: bool = False):
    """Devuelve (t_seg, {joint: [altura o None]}, n_frames).

    altura = -JointPointY  (en la imagen y crece hacia abajo; asi "arriba" = mayor).
    None = articulacion no rastreada (o basura en (0,0,0)).
    """
    frames = _frames_from_capture(capture)

    rows = []
    for idx, fr in enumerate(frames):
        try:
            ts_ms = float(fr["Timestamp"])
            joints = fr["JointLocation"]
        except (KeyError, TypeError, ValueError) as exc:
            raise CaptureFormatError(f"Frame {idx} sin 'Timestamp' o 'JointLocation': {exc!r}") from exc
        rows.append((ts_ms / 1000.0, joints))

    # Orden y deduplicacion defensiva por timestamp.
    rows.sort(key=lambda r: r[0])
    t: List[float] = []
    clean = []
    for ts, joints in rows:
        if t and ts <= t[-1]:
            continue
        t.append(ts)
        clean.append(joints)

    series: Dict[str, List[Optional[float]]] = {name: [] for name in joint_names}
    for joints in clean:
        by_type = {}
        for j in joints:
            try:
                by_type[j["JointType"]] = j
            except (KeyError, TypeError):
                continue
        for name in joint_names:
            j = by_type.get(name)
            value = None
            if j is not None:
                try:
                    tracked = j.get("JointTrackingState") == "Tracked"
                    x = float(j["JointPointX"])
                    y = float(j["JointPointY"])
                    z = float(j["JointPointZ"])
                    if untracked_2d:
                        if not (x == 0.0 and y == 0.0):
                            value = -y
                    elif tracked and not (x == 0.0 and y == 0.0 and z == 0.0):
                        if perspective:
                            value = -y * z if z > 0.0 else None
                        else:
                            value = -y
                except (KeyError, TypeError, ValueError):
                    value = None
            series[name].append(value)

    if len(t) < 2:
        raise CaptureFormatError("Menos de 2 frames utilizables en la captura.")
    return t, series, len(t)


# ---------------------------------------------------------------------------
# Procesamiento de senal (puro Python)
# ---------------------------------------------------------------------------
def _percentile(sorted_vals: List[float], p: float) -> float:
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    k = (n - 1) * p / 100.0
    f = int(math.floor(k))
    c = min(f + 1, n - 1)
    return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)


def _resample(t: List[float], v: List[Optional[float]], fs: float, t0: float, t1: float,
              max_gap_s: float):
    """Interpola linealmente a rejilla uniforme. Devuelve (valores, huecos_largos)."""
    valid = [(ti, vi) for ti, vi in zip(t, v) if vi is not None]
    if len(valid) < 2:
        return None, []
    tv = [a for a, _ in valid]
    vv = [b for _, b in valid]

    n = int(math.floor((t1 - t0) * fs)) + 1
    out: List[float] = []
    j = 0
    for i in range(n):
        g = t0 + i / fs
        if g <= tv[0]:
            out.append(vv[0])
            continue
        if g >= tv[-1]:
            out.append(vv[-1])
            continue
        while j + 1 < len(tv) and tv[j + 1] <= g:
            j += 1
        span = tv[j + 1] - tv[j]
        frac = (g - tv[j]) / span if span > 0 else 0.0
        out.append(vv[j] + (vv[j + 1] - vv[j]) * frac)

    gaps: List[Tuple[float, float]] = []
    if tv[0] - t0 > max_gap_s:
        gaps.append((t0, tv[0]))
    for a, b in zip(tv[:-1], tv[1:]):
        if b - a > max_gap_s:
            gaps.append((a, b))
    if t1 - tv[-1] > max_gap_s:
        gaps.append((tv[-1], t1))
    return out, gaps


def _moving_average(x: List[float], window: int) -> List[float]:
    """Media movil simetrica (fase cero) con bordes extendidos."""
    if window <= 1:
        return list(x)
    half = window // 2
    w = 2 * half + 1
    padded = [x[0]] * half + list(x) + [x[-1]] * half
    cs = [0.0]
    for a in padded:
        cs.append(cs[-1] + a)
    return [(cs[i + w] - cs[i]) / w for i in range(len(x))]


def _smooth(x: List[float], fs: float, window_s: float) -> List[float]:
    w = max(1, int(round(window_s * fs)))
    if w % 2 == 0:
        w += 1
    return _moving_average(_moving_average(x, w), w)


# ---------------------------------------------------------------------------
# Segmentacion: maquina de estados con histeresis
# ---------------------------------------------------------------------------
def _segment(grid: List[float], n: List[float], seat_off: float, stand: float):
    """SENTADO -> ASCENSO -> DE PIE -> DESCENSO -> SENTADO.

    Devuelve (repeticiones_crudas, advertencias). Cada repeticion cruda es un dict
    con t_start, t_stand, t_descent y t_end (t_end None si el registro termino
    estando de pie).
    """
    warnings: List[str] = []
    reps: List[dict] = []

    def cross(i: int, level: float) -> float:
        x0, x1 = n[i - 1], n[i]
        t0, t1 = grid[i - 1], grid[i]
        if x1 == x0:
            return t1
        return t0 + (level - x0) * (t1 - t0) / (x1 - x0)

    if n[0] < seat_off:
        state = "SITTING"
    else:
        state = "WAIT_SIT"
        warnings.append(
            "La grabacion empieza con el paciente fuera de la posicion sentada; "
            "se ignora hasta que se siente por primera vez."
        )

    cur: Optional[dict] = None
    for i in range(1, len(n)):
        x = n[i]
        if state == "WAIT_SIT":
            if x <= seat_off:
                state = "SITTING"
        elif state == "SITTING":
            if x > seat_off:
                cur = {"t_start": cross(i, seat_off)}
                state = "RISING"
        elif state == "RISING":
            if x >= stand:
                cur["t_stand"] = cross(i, stand)
                state = "STANDING"
            elif x <= seat_off:  # falso arranque: volvio a bajar sin llegar a pie
                cur = None
                state = "SITTING"
        elif state == "STANDING":
            if x < stand:
                cur["t_descent"] = cross(i, stand)
                state = "DESCENDING"
        elif state == "DESCENDING":
            cur["_vmin"] = min(cur.get("_vmin", x), x)
            if x >= stand:  # volvio a subir antes de sentarse: misma repeticion
                cur.pop("t_descent", None)
                warnings.append(
                    f"Repeticion {len(reps) + 1}: la persona volvio a subir sin sentarse del todo "
                    f"(minimo {cur['_vmin']:.2f} de la altura normalizada; el contacto con la silla "
                    f"se da por debajo de {seat_off:g}). Se cuenta como una sola repeticion; "
                    "puede haber una repeticion sin sentarse completamente."
                )
                cur.pop("_vmin", None)
                state = "STANDING"
            elif x <= seat_off:
                cur["t_end"] = cross(i, seat_off)
                reps.append(cur)
                cur = None
                state = "SITTING"

    if state in ("STANDING", "DESCENDING") and cur is not None:
        cur.setdefault("t_descent", None)
        cur["t_end"] = None
        reps.append(cur)
        warnings.append(
            "El registro termina con el paciente de pie o descendiendo: la ultima "
            "repeticion no tiene 'contacto con la silla'."
        )
    elif state == "RISING":
        warnings.append("El registro termina en medio de un ascenso incompleto (se descarta).")

    return reps, warnings


# ---------------------------------------------------------------------------
# Analisis completo
# ---------------------------------------------------------------------------
@dataclass
class Analysis:
    result: dict
    grid: List[float] = field(default_factory=list)
    combined: List[float] = field(default_factory=list)
    per_signal: Dict[str, List[float]] = field(default_factory=dict)
    gaps: List[Tuple[float, float]] = field(default_factory=list)
    config: Optional[DetectorConfig] = None


def _r(x: Optional[float], nd: int = 3) -> Optional[float]:
    return None if x is None else round(float(x), nd)


def analyze(capture: dict, cfg: Optional[DetectorConfig] = None, source_name: str = "") -> Analysis:
    cfg = cfg or DetectorConfig()
    warnings: List[str] = []

    t, series, n_frames = extract_series(capture, cfg.signals, cfg.perspective_correction,
                                         untracked_2d=cfg.allow_untracked_2d)
    if cfg.allow_untracked_2d:
        warnings.append("MODO 2D DE BAJA CALIDAD: se usa la altura 2D sin profundidad ni "
                        "correccion de perspectiva; los tiempos son utiles pero amplitudes y "
                        "velocidades no son comparables con tomas normales.")
    t0, t1 = t[0], t[-1]
    fs = cfg.resample_hz

    normalized: Dict[str, List[float]] = {}
    quality: Dict[str, dict] = {}
    gap_msgs: List[Tuple[str, List[Tuple[float, float]]]] = []
    all_gaps: List[Tuple[float, float]] = []

    for name in cfg.signals:
        raw = series[name]
        tracked_fraction = sum(1 for x in raw if x is not None) / len(raw)
        q = {"tracked_fraction": _r(tracked_fraction), "used": False}
        quality[name] = q

        if tracked_fraction < cfg.min_tracked_fraction:
            q["excluded_reason"] = "poco tracking"
            warnings.append(
                f"{name}: solo {tracked_fraction * 100:.0f}% de frames rastreados "
                f"(minimo {cfg.min_tracked_fraction * 100:.0f}%); no se usa."
            )
            continue

        grid_vals, gaps = _resample(t, raw, fs, t0, t1, cfg.max_gap_s)
        if grid_vals is None:
            q["excluded_reason"] = "sin datos"
            warnings.append(f"{name}: sin datos suficientes; no se usa.")
            continue

        smooth = _smooth(grid_vals, fs, cfg.smooth_window_s)
        srt = sorted(smooth)
        lo = _percentile(srt, cfg.low_percentile)
        hi = _percentile(srt, cfg.high_percentile)
        rng = hi - lo
        q["range"] = _r(rng, 4)
        if rng < cfg.min_range:
            q["excluded_reason"] = "sin excursion"
            warnings.append(
                f"{name}: excursion vertical de {rng:.3f} (< {cfg.min_range}); "
                "parece que no hubo movimiento medible; no se usa."
            )
            continue

        normalized[name] = [(x - lo) / rng for x in smooth]
        q["used"] = True
        q["long_gaps"] = len(gaps)
        all_gaps.extend(gaps)
        if gaps:
            gap_msgs.append((name, list(gaps)))

    if not normalized:
        raise NoUsableSignalError(
            "Ninguna articulacion tiene tracking y movimiento suficientes. "
            "Detalle por senal: " + json.dumps(quality, ensure_ascii=False)
        )

    grid = [t0 + i / fs for i in range(len(next(iter(normalized.values()))))]
    names_used = list(normalized.keys())
    combined = [sum(normalized[nm][i] for nm in names_used) / len(names_used) for i in range(len(grid))]

    raw_reps, seg_warnings = _segment(grid, combined, cfg.seat_off_level, cfg.stand_level)
    warnings.extend(seg_warnings)

    # Derivada central de la senal normalizada: unidades = "excursion / s".
    deriv = [0.0] * len(combined)
    for i in range(1, len(combined) - 1):
        deriv[i] = (combined[i + 1] - combined[i - 1]) * fs / 2.0

    def idx_range(ta: float, tb: float) -> range:
        a = max(0, int(math.floor((ta - t0) * fs)))
        b = min(len(grid) - 1, int(math.ceil((tb - t0) * fs)))
        return range(a, b + 1)

    def overlaps_gap(ta: float, tb: float) -> bool:
        return any(g0 < tb and g1 > ta for g0, g1 in in_test_gaps)

    notes: List[str] = []
    exp_n = cfg.expected_reps
    if len(raw_reps) >= exp_n:
        last_raw = raw_reps[exp_n - 1]
        td = last_raw.get("t_descent")
        if td is None or (td - last_raw["t_stand"]) > cfg.final_stand_max_dwell_s:
            # La prueba termina al estar de pie; lo posterior no se analiza.
            last_raw["t_descent"] = None
            last_raw["t_end"] = None
            last_raw["terminal"] = True
            if td is None and (t1 - last_raw["t_stand"]) <= cfg.final_stand_max_dwell_s:
                notes.append(
                    f"Repeticion {exp_n}: el registro termina antes de que la persona se siente "
                    "(se corto durante o justo despues de pararse). Solo hay tiempo 'hasta de pie'; "
                    "no hay tiempo 'hasta sentarse'."
                )
            else:
                notes.append(
                    f"Repeticion {exp_n}: se queda de pie mas de {cfg.final_stand_max_dwell_s:g} s despues de pararse; "
                    "la prueba se da por terminada al estar de pie (descenso y recorrido posteriores no se analizan)."
                )
            # El registro puede terminar sin "terminar" la rep: quitar el aviso de _segment.
            warnings[:] = [w for w in warnings if not w.startswith("El registro termina con el paciente de pie")]

    # Huecos de tracking: solo avisan (warning) si caen dentro de la parte analizada de la
    # prueba; los posteriores a la 5.a parada (caminar) van a 'notes'.
    analysis_end = t1
    if len(raw_reps) >= exp_n and raw_reps[exp_n - 1].get("terminal"):
        analysis_end = raw_reps[exp_n - 1]["t_stand"]
    in_test_gaps: List[Tuple[float, float]] = []
    for name, gl in gap_msgs:
        inside = [(a, b) for a, b in gl if a < analysis_end]
        outside = [(a, b) for a, b in gl if a >= analysis_end]
        if inside:
            where = ", ".join(f"{a:.2f}-{b:.2f} s" for a, b in inside)
            warnings.append(
                f"{name}: {len(inside)} hueco(s) de tracking > {cfg.max_gap_s}s en [{where}] "
                "(se interpolan; si el hueco cubre un movimiento completo esa repeticion puede NO detectarse)."
            )
            in_test_gaps.extend(inside)
        if outside:
            where = ", ".join(f"{a:.2f}-{b:.2f} s" for a, b in outside)
            notes.append(f"{name}: hueco(s) de tracking en [{where}], despues de terminada la prueba (sin efecto).")

    rep_out: List[dict] = []
    for k, rp in enumerate(raw_reps, start=1):
        t_start, t_stand = rp["t_start"], rp["t_stand"]
        t_desc, t_end = rp.get("t_descent"), rp.get("t_end")
        t_last = t_end if t_end is not None else (t_desc if t_desc is not None else t_stand)

        up = [deriv[i] for i in idx_range(t_start, t_stand)]
        peak_up = max(up) if up else None
        peak_down = None
        if t_desc is not None and t_end is not None:
            dn = [deriv[i] for i in idx_range(t_desc, t_end)]
            peak_down = -min(dn) if dn else None

        rep_out.append({
            "repetition": k,
            "start_time": _r(t_start),
            "stand_time": _r(t_stand),
            "descent_start_time": _r(t_desc),
            "end_time": _r(t_end),
            "duration": _r(t_end - t_start) if t_end is not None else None,
            "rise_time": _r(t_stand - t_start),
            "stand_dwell": _r(t_desc - t_stand) if t_desc is not None else None,
            "descent_time": _r(t_end - t_desc) if (t_desc is not None and t_end is not None) else None,
            "peak_rise_velocity": _r(peak_up),
            "peak_descent_velocity": _r(peak_down),
            "low_confidence": bool(overlaps_gap(t_start, t_last)),
            "terminal": bool(rp.get("terminal", False)),
        })

    detected = len(rep_out)
    exp = cfg.expected_reps

    if detected < exp:
        warnings.append(f"Se detectaron {detected} repeticiones; se esperaban {exp}.")
    elif detected > exp:
        warnings.append(
            f"Se detectaron {detected} repeticiones; se esperaban {exp}. "
            f"Los totales se calculan con las primeras {exp}."
        )
    for rp in rep_out:
        if rp["low_confidence"]:
            warnings.append(f"Repeticion {rp['repetition']}: cruza un hueco largo de tracking (baja confianza).")

    total_stand = total_sit = None
    if detected >= exp:
        first, last = rep_out[0], rep_out[exp - 1]
        total_stand = last["stand_time"] - first["start_time"]
        if last["end_time"] is not None:
            total_sit = last["end_time"] - first["start_time"]

    status = "ok" if (detected == exp and not warnings) else "warning"

    result = {
        "test": "FTSST",
        "detector_version": DETECTOR_VERSION,
        "status": status,
        "repetitions_expected": exp,
        "repetitions_detected": detected,
        # Dos definiciones de 'tiempo total' porque el protocolo del FTSST varia:
        #  - to_stand: del despegue de la rep 1 a estar de pie en la rep 5 (definicion clasica del test)
        #  - to_sit:   hasta el contacto con la silla tras la rep 5
        # Hay que ELEGIR UNA en el documento de tesis y compararla con la referencia (cronometro).
        "total_time_to_stand_s": _r(total_stand),
        "total_time_to_sit_s": _r(total_sit),
        "repetition_data": rep_out,
        "warnings": warnings,
        "notes": notes,
        "signal_quality": quality,
        "signals_used": names_used,
        "units_note": (
            "Tiempos en segundos (reloj de software de la app, relativo al inicio de la grabacion). "
            "Las velocidades estan en 'excursion sentado->de pie por segundo' (adimensional/s), "
            "NO en m/s: x e y del JSON son fracciones de imagen."
        ),
        "source": {
            "file": source_name,
            "capture_type_test": capture.get("TypeTest"),
            "camera": capture.get("Camera"),
            "frames": n_frames,
            "duration_s": _r(t1 - t0),
        },
        "parameters": asdict(cfg),
    }
    return Analysis(result=result, grid=grid, combined=combined, per_signal=normalized, gaps=all_gaps, config=cfg)


# ---------------------------------------------------------------------------
# Reporte HTML autocontenido (SVG inline, cero dependencias)
# ---------------------------------------------------------------------------
def render_html(an: Analysis) -> str:
    res, cfg = an.result, an.config
    W, H = 1000, 380
    ml, mr, mt, mb = 118, 20, 30, 45
    pw, ph = W - ml - mr, H - mt - mb
    t0, t1 = an.grid[0], an.grid[-1]
    y_min, y_max = -0.25, 1.25

    def X(t: float) -> float:
        return ml + (t - t0) / (t1 - t0) * pw if t1 > t0 else ml

    def Y(v: float) -> float:
        v = max(y_min, min(y_max, v))
        return mt + (y_max - v) / (y_max - y_min) * ph

    def poly(vals: List[float], color: str, width: float, opacity: float = 1.0) -> str:
        step = max(1, len(vals) // 1500)
        pts = " ".join(f"{X(an.grid[i]):.1f},{Y(vals[i]):.1f}" for i in range(0, len(vals), step))
        return (f'<polyline fill="none" stroke="{color}" stroke-width="{width}" '
                f'stroke-opacity="{opacity}" points="{pts}"/>')

    parts: List[str] = [f'<svg viewBox="0 0 {W} {H}" width="100%" xmlns="http://www.w3.org/2000/svg" '
                        f'font-family="Segoe UI, Arial, sans-serif" font-size="12">']
    parts.append(f'<rect x="{ml}" y="{mt}" width="{pw}" height="{ph}" fill="#fafafa" stroke="#ccc"/>')

    # Repeticiones sombreadas
    shade = ["#dbeafe", "#fde68a"]
    for rp in res["repetition_data"]:
        a = rp["start_time"]
        b = rp["end_time"] if rp["end_time"] is not None else (rp["descent_start_time"] or rp["stand_time"])
        col = shade[(rp["repetition"] - 1) % 2]
        parts.append(f'<rect x="{X(a):.1f}" y="{mt}" width="{max(1.0, X(b) - X(a)):.1f}" height="{ph}" '
                     f'fill="{col}" fill-opacity="0.65"/>')
        parts.append(f'<text x="{(X(a) + X(b)) / 2:.1f}" y="{mt + 14}" text-anchor="middle" '
                     f'fill="#1e3a8a" font-weight="bold">Rep {rp["repetition"]}</text>')
        parts.append(f'<line x1="{X(rp["stand_time"]):.1f}" x2="{X(rp["stand_time"]):.1f}" y1="{mt + 20}" '
                     f'y2="{mt + ph}" stroke="#16a34a" stroke-dasharray="4 3"/>')

    # Huecos de tracking (gris): ahi la senal es solo una interpolacion
    for g0, g1 in an.gaps:
        gx0, gx1 = max(ml, X(g0)), min(ml + pw, X(g1))
        parts.append(f'<rect x="{gx0:.1f}" y="{mt}" width="{max(1.0, gx1 - gx0):.1f}" height="{ph}" '
                     f'fill="#6b7280" fill-opacity="0.38" stroke="#4b5563" stroke-dasharray="3 2"/>')
        parts.append(f'<text x="{(gx0 + gx1) / 2:.1f}" y="{mt + ph - 8}" text-anchor="middle" '
                     f'fill="#374151" font-size="11">sin tracking</text>')

    # Lineas de referencia / umbrales
    for lvl, label, col in [(0.0, "sentado (0)", "#999"), (cfg.seat_off_level, f"despegue ({cfg.seat_off_level})", "#b45309"),
                            (cfg.stand_level, f"de pie ({cfg.stand_level})", "#15803d"), (1.0, "de pie (1)", "#999")]:
        parts.append(f'<line x1="{ml}" x2="{ml + pw}" y1="{Y(lvl):.1f}" y2="{Y(lvl):.1f}" stroke="{col}" '
                     f'stroke-dasharray="2 4" stroke-opacity="0.8"/>')
        parts.append(f'<text x="{ml - 6}" y="{Y(lvl) + 4:.1f}" text-anchor="end" fill="{col}">{html.escape(label)}</text>')

    palette = ["#94a3b8", "#c4b5fd", "#fca5a5", "#86efac"]
    for i, (nm, vals) in enumerate(an.per_signal.items()):
        parts.append(poly(vals, palette[i % len(palette)], 1.2, 0.9))
    parts.append(poly(an.combined, "#0f172a", 2.4))

    # Eje de tiempo
    span = t1 - t0
    tick = 1 if span <= 20 else 2 if span <= 40 else 5
    tk = math.ceil(t0)
    while tk <= t1:
        parts.append(f'<line x1="{X(tk):.1f}" x2="{X(tk):.1f}" y1="{mt + ph}" y2="{mt + ph + 5}" stroke="#666"/>')
        parts.append(f'<text x="{X(tk):.1f}" y="{mt + ph + 19}" text-anchor="middle" fill="#444">{tk:.0f}s</text>')
        tk += tick
    parts.append("</svg>")
    svg = "\n".join(parts)

    def fmt(v):
        return "-" if v is None else f"{v:.2f}"

    rows = "".join(
        "<tr><td>{r}</td><td>{d}</td><td>{ri}</td><td>{dw}</td><td>{de}</td><td>{pv}</td><td>{pd}</td><td>{lc}</td></tr>".format(
            r=rp["repetition"], d=fmt(rp["duration"]), ri=fmt(rp["rise_time"]), dw=fmt(rp["stand_dwell"]),
            de=fmt(rp["descent_time"]), pv=fmt(rp["peak_rise_velocity"]), pd=fmt(rp["peak_descent_velocity"]),
            lc="baja" if rp["low_confidence"] else "ok")
        for rp in res["repetition_data"])

    warn_html = "".join(f"<li>{html.escape(w)}</li>" for w in res["warnings"]) or "<li>Sin advertencias.</li>"
    badge_col = "#16a34a" if res["status"] == "ok" else "#d97706"
    src = res["source"]

    return f"""<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8"><title>FTSST - reporte del detector</title>
<style>
 body{{font-family:Segoe UI,Arial,sans-serif;margin:24px;color:#0f172a;max-width:1040px}}
 h1{{font-size:20px;margin:0 0 4px}} .sub{{color:#64748b;margin-bottom:16px}}
 .kpis{{display:flex;gap:16px;margin:12px 0 18px}}
 .kpi{{border:1px solid #e2e8f0;border-radius:8px;padding:10px 16px;min-width:150px}}
 .kpi b{{display:block;font-size:24px}} .kpi span{{color:#64748b;font-size:12px}}
 table{{border-collapse:collapse;margin-top:10px}} th,td{{border:1px solid #e2e8f0;padding:5px 12px;text-align:right}}
 th{{background:#f1f5f9}} .badge{{display:inline-block;color:#fff;background:{badge_col};border-radius:12px;padding:2px 10px;font-size:12px}}
 .note{{color:#475569;font-size:12px;margin-top:14px}}
</style></head><body>
<h1>FTSST &mdash; reporte del detector <span class="badge">{html.escape(res["status"])}</span></h1>
<div class="sub">Archivo: {html.escape(str(src["file"]))} &middot; c&aacute;mara: {html.escape(str(src["camera"]))}
 &middot; {src["frames"]} frames &middot; {src["duration_s"]} s &middot; detector {html.escape(DETECTOR_VERSION)} (experimental)</div>
<div class="kpis">
 <div class="kpi"><b>{res["repetitions_detected"]} / {res["repetitions_expected"]}</b><span>repeticiones detectadas</span></div>
 <div class="kpi"><b>{fmt(res["total_time_to_stand_s"])} s</b><span>total hasta estar de pie (rep {res["repetitions_expected"]})</span></div>
 <div class="kpi"><b>{fmt(res["total_time_to_sit_s"])} s</b><span>total hasta sentarse tras la rep {res["repetitions_expected"]}</span></div>
</div>
{svg}
<div class="note">L&iacute;nea negra: se&ntilde;al combinada (0 = sentado, 1 = de pie). L&iacute;neas finas: cada articulaci&oacute;n
 ({html.escape(", ".join(res["signals_used"]))}). Bandas de color: repeticiones. Banda gris: hueco de tracking (se\u00f1al interpolada). L&iacute;nea verde discontinua: instante "de pie".</div>
<table><tr><th>Rep</th><th>Duraci&oacute;n (s)</th><th>Ascenso (s)</th><th>De pie (s)</th><th>Descenso (s)</th>
<th>V. pico ascenso</th><th>V. pico descenso</th><th>Confianza</th></tr>{rows}</table>
<h3>Advertencias</h3><ul>{warn_html}</ul>
<div class="note">{html.escape(res["units_note"])}</div>
</body></html>"""


# ---------------------------------------------------------------------------
# Linea de comandos
# ---------------------------------------------------------------------------
def _print_summary(res: dict) -> None:
    print("=" * 60)
    print(f" FTSST detector {res['detector_version']}  -  estado: {res['status'].upper()}")
    print("=" * 60)
    src = res["source"]
    print(f" Archivo : {src['file']}")
    print(f" Camara  : {src['camera']}   Prueba (etiqueta de la app): {src['capture_type_test']}")
    print(f" Frames  : {src['frames']}   Duracion: {src['duration_s']} s")
    print(f" Senales : {', '.join(res['signals_used'])}")
    print("-" * 60)
    print(f" Repeticiones detectadas: {res['repetitions_detected']} (esperadas {res['repetitions_expected']})")
    print(f" Tiempo total hasta estar de pie : {res['total_time_to_stand_s']} s")
    if res["total_time_to_sit_s"] is not None:
        print(f" Tiempo total hasta sentarse     : {res['total_time_to_sit_s']} s")
    print("-" * 60)
    print(" Rep | duracion | ascenso | de pie | descenso")
    for rp in res["repetition_data"]:
        f = lambda v: "   -  " if v is None else f"{v:6.2f}"
        print(f"  {rp['repetition']:>2} |  {f(rp['duration'])}  | {f(rp['rise_time'])} | {f(rp['stand_dwell'])} | {f(rp['descent_time'])}"
              + ("   (baja confianza)" if rp["low_confidence"] else ""))
    for nt in res.get("notes", []):
        print(f"  (i) {nt}")
    if res["warnings"]:
        print("-" * 60)
        print(" ADVERTENCIAS:")
        for w in res["warnings"]:
            print(f"  * {w}")
    print("=" * 60)


print_summary = _print_summary  # nombre publico (lo usa el notebook de Colab)


def main(argv: Optional[List[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # consola de Windows
        except Exception:
            pass

    ap = argparse.ArgumentParser(description="Detector offline de repeticiones FTSST (experimental).")
    ap.add_argument("capture", help="JSON generado por mhealth-emotion-intel")
    ap.add_argument("--out", help="guardar el resultado en este .json")
    ap.add_argument("--html", help="guardar un reporte visual en este .html")
    ap.add_argument("--signals", nargs="+", default=list(DetectorConfig().signals),
                    help="articulaciones a usar (por defecto: Head SpineBase)")
    ap.add_argument("--expected", type=int, default=5, help="repeticiones esperadas (5)")
    ap.add_argument("--seat-off", type=float, default=DetectorConfig().seat_off_level,
                    help="umbral de despegue/contacto, 0..1 (0.15)")
    ap.add_argument("--stand", type=float, default=DetectorConfig().stand_level,
                    help="umbral de 'de pie', 0..1 (0.85)")
    ap.add_argument("--2d", dest="two_d", action="store_true",
                    help="rescate: usar altura 2D aunque falle la profundidad (baja calidad)")
    args = ap.parse_args(argv)

    cfg = DetectorConfig(signals=tuple(args.signals), expected_reps=args.expected,
                         seat_off_level=args.seat_off, stand_level=args.stand,
                         allow_untracked_2d=args.two_d)
    if not (0.0 < cfg.seat_off_level < cfg.stand_level < 1.0):
        print("ERROR: se requiere 0 < seat-off < stand < 1.", file=sys.stderr)
        return 2

    try:
        capture = load_capture(args.capture)
        an = analyze(capture, cfg, source_name=args.capture)
    except (CaptureFormatError, NoUsableSignalError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    _print_summary(an.result)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(an.result, fh, ensure_ascii=False, indent=2)
        print(f"Resultado guardado en: {args.out}")
    if args.html:
        with open(args.html, "w", encoding="utf-8") as fh:
            fh.write(render_html(an))
        print(f"Reporte guardado en:   {args.html}")
    return 0 if an.result["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
