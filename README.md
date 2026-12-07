# FTSST-Insight

Detector offline de repeticiones del **Five Times Sit to Stand (FTSST)** a partir del esqueleto que entrega una cámara de profundidad (Intel RealSense D455F) en la aplicación Te-Motion Intel del laboratorio i2t, Universidad Icesi.

Proyecto de Grado 2, Ingeniería Telemática. Autor: José Fernando Guerrero Mosquera. Director: Andrés Navarro Cadavid.

> **Estado: experimental (v0.2.0).** No es un dispositivo médico ni está validado clínicamente. La evaluación fue una evidencia inicial con una muestra pequeña (ver el documento del proyecto).

## Qué hace

Lee el JSON de una captura y devuelve:

- cuántas repeticiones sentado → de pie → sentado detecta,
- tiempo total de la prueba,
- tiempo de cada repetición y de sus fases,
- advertencias cuando algo no cuadra (por ejemplo, pérdida de seguimiento), en lugar de entregar un tiempo dudoso.

Solo usa la biblioteca estándar de Python (≥ 3.8). No hay nada que instalar.

## Uso

```bash
python ftsst_detector.py captura.json
python ftsst_detector.py captura.json --html reporte.html --out resultado.json
```

Para analizar una carpeta de capturas y abrir un índice en el navegador:

```bash
python analizar_ftsst.py carpeta_de_capturas --todas
```

Hay una captura **sintética** en `examples/` para probar sin datos reales:

```bash
python ftsst_detector.py examples/ejemplo_SINTETICO_captura.json --html reporte.html
```

## Pruebas

```bash
python -m unittest test_ftsst_detector
```

21 pruebas con capturas sintéticas de verdad conocida (una y cinco repeticiones, velocidades distintas, ruido, huecos de seguimiento y anonimización de la salida).

## Datos

Este repositorio **no incluye datos de participantes** (capturas, reportes, videos ni consentimientos). Las capturas reales se obtuvieron con consentimiento informado y se identifican por código; no se publican. El `.gitignore` bloquea los formatos de captura y de salida para evitar subirlos por error.

## Integración con la aplicación

La integración con Te-Motion Intel (basada en `mhealth-emotion-intel`, del laboratorio i2t) no está en este repositorio: pertenece al código de la aplicación del laboratorio.
