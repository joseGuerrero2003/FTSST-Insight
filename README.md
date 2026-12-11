# FTSST-Insight

Medición automática del **Five Times Sit to Stand (FTSST)** a partir del esqueleto que entrega una cámara de profundidad Intel RealSense D455F en la aplicación del laboratorio i2t (Universidad Icesi).

La prueba consiste en levantarse de una silla y volver a sentarse cinco veces lo más rápido posible. Tradicionalmente se cronometra a mano; aquí el detector lee la captura de la cámara y entrega el tiempo total, el tiempo de cada repetición y advertencias cuando la toma no es confiable.

Proyecto de Grado 2, Ingeniería Telemática. Autor: José Fernando Guerrero Mosquera. Director: Andrés Navarro Cadavid.

> **Estado: experimental (v0.2.0).** No es un dispositivo médico ni está validado clínicamente. La evaluación fue una evidencia inicial con muestra pequeña (sección *Evaluación*).

## Probar en dos minutos

No hay que instalar nada, solo Python 3.

1. Descargar el repositorio: botón verde **Code → Download ZIP**, y descomprimirlo.
2. Abrir una terminal (PowerShell o CMD en Windows) dentro de la carpeta descomprimida.
3. Analizar la captura sintética de ejemplo y generar el reporte:

```bash
python scripts/ftsst_detector.py examples/ejemplo_SINTETICO_captura.json --html reporte.html
```

Imprime en pantalla las cinco repeticiones con su tiempo y sus advertencias, y crea `reporte.html` (se abre con el navegador). Para correr las pruebas automáticas: `python -m unittest discover -s tests`. Para recalcular las cifras de la evaluación: `python scripts/resumen_evaluacion.py`.

En Windows, si `python` no se reconoce, usar `py` en su lugar.

## Qué contiene este repositorio

```
scripts/
  ftsst_detector.py   Detector offline (solo biblioteca estándar, Python 3, probado en 3.11 y 3.12)
  ftsst_run.py        Puente con la aplicación: analiza una captura, escribe .ftsst.json/.html
                      e imprime una línea JSON con el resumen para el médico
  analizar_ftsst.py   Analiza una carpeta de capturas y genera un índice HTML
  resumen_evaluacion.py  Recalcula las cifras de la evaluación desde docs/resultados_evaluacion.csv
tests/                31 pruebas (detector y puente) con capturas sintéticas de verdad conocida
examples/             Una captura sintética y su reporte, para probar sin datos reales
docs/                 Tabla anónima de resultados de la evaluación (19 tomas)
```

La integración en C++/Qt con la aplicación (`CaptureController`, `cameramenu`, `choosetest`) modifica código del laboratorio y no se publica aquí; ver *Integración con la aplicación*.

## Cómo funciona el detector

1. **Lectura.** Carga el JSON de captura de la aplicación (capturas → estado de la cámara → esqueleto → articulaciones).
2. **Señal.** Usa la altura de `Head` y `SpineBase`, corregida por perspectiva (altura = −y · z) para que acercarse a la cámara no infle la señal, y la promedia solo si cada articulación tiene al menos 60 % de seguimiento y una excursión mínima.
3. **Limpieza.** Remuestrea a 30 Hz (el reloj de la captura tiene jitter), interpola huecos de seguimiento y suaviza con media móvil simétrica de 0,2 s aplicada dos veces, sin retraso de fase.
4. **Normalización.** Lleva la señal a 0 = sentado y 1 = de pie con percentiles de la propia toma (25 y 95).
5. **Segmentación con histéresis.** Dos umbrales (0,15 para despegar de la silla, 0,85 para estar de pie) evitan que el ruido genere repeticiones falsas. Cada repetición se divide en ascenso, permanencia de pie y descenso.
6. **Reglas de calidad.** Si faltan repeticiones, hay huecos de seguimiento de más de 0,5 s o la persona sigue de pie más de 3 s tras la quinta repetición, el resultado lo advierte y marca la repetición como de baja confianza. El detector **prefiere avisar a inventar un número**.

## Uso

```bash
python scripts/ftsst_detector.py captura.json
python scripts/ftsst_detector.py captura.json --html reporte.html --out resultado.json

# carpeta completa, con índice HTML
python scripts/analizar_ftsst.py carpeta_de_capturas --todas

# probar con la captura sintética
python scripts/ftsst_detector.py examples/ejemplo_SINTETICO_captura.json --html reporte.html
```

Los umbrales están en `DetectorConfig` (`scripts/ftsst_detector.py`) con su justificación en comentarios.

## Pruebas

```bash
pip install pytest
python -m pytest tests
# o, sin instalar nada:
python -m unittest discover -s tests
```

31 pruebas: una y cinco repeticiones, velocidades distintas, ruido, huecos de seguimiento, pausa final de pie, capturas vacías o mal formadas, anonimización de la salida y el contrato del puente (códigos de salida 0 ok, 1 advertencia, 2 error).

## Integración con la aplicación

Con la opción "Five Times Sit to Stand" seleccionada, al guardar la captura la aplicación lanza `ftsst_run.py` con el Python empotrado; el script escribe `<captura>.ftsst.json` y `.ftsst.html` en una subcarpeta (`analisis_ftsst`) para que no se suban como si fueran capturas, e imprime una línea JSON `{status, message, result_path, report_path}` que la aplicación muestra al médico. Un fallo del análisis nunca impide guardar ni subir la captura original. El código C++ de esa integración vive en el repositorio del laboratorio.

**Cómo se compila la aplicación** (aplicación del laboratorio, no este repositorio): es un proyecto **C++ con Qt 6.8.7 y CMake**, compilado con el kit *Desktop Qt 6.8.7 MSVC2022 64-bit* en modo Release, en Windows. Se abre `mhealth-emotion-intel/CMakeLists.txt` en Qt Creator y se compila con Ctrl+B. CMake copia la carpeta `scripts/` junto al ejecutable, y el análisis corre con el Python 3.11 empotrado de la aplicación (`dependencies/python311`). Los cambios de la integración tocan `CaptureController`, `CameraMenu` y `ChooseTest` (más `ui/choosetest.ui`), y se agregaron `scripts/ftsst_detector.py`, `scripts/ftsst_run.py` y sus pruebas.

## Estado de verificación

| Qué | Estado |
|---|---|
| Detector y puente en Python (31 pruebas en este repositorio; 49 en la aplicación) | Verificado, con integración continua |
| Compilación de la aplicación con la integración, clonada desde la rama `integracion-ftsst` | Verificado: Qt 6.8.3, MSVC2022, CMake 3.30.5, Release; la aplicación abre y llega a la detección de la cámara |
| Toma real con la cámara y análisis FTSST en la interfaz | **Pendiente**: requiere la cámara del laboratorio |
| Regresión de Timed Up and Go en la aplicación | **Pendiente**, misma razón |

El análisis se probó con capturas reales exportadas por la aplicación (19 tomas de la evaluación). Lo que falta es la prueba de extremo a extremo con la cámara conectada.

## Evaluación

Evidencia inicial, no validación clínica (detalle en el documento del proyecto). Las cifras se recalculan con `python scripts/resumen_evaluacion.py` a partir de [`docs/resultados_evaluacion.csv`](docs/resultados_evaluacion.csv):

- 19 tomas evaluadas (9 + 10), con cinco repeticiones detectadas en las 19.
- Frente al video: diferencia media de −0,32 s (DE 0,21 s; límites de acuerdo −0,73 a +0,08 s); 8 de 10 tomas por debajo de 0,5 s. La incertidumbre del propio video es de ±0,2 s.
- Frente al promedio de dos cronómetros: −0,75 s (DE 0,30 s). Entre dos cronómetros humanos la diferencia fue de 0,65 s en promedio, y de hasta 2,32 s.
- El detector mide menos que el video y los cronómetros, siempre en el mismo sentido.
- Calibración sobre 52 tomas (3 adultos jóvenes), 51 procesadas; 48 de 51 coinciden con un contador de picos. Cambiar el percentil inferior de 5 a 25 subió ese acuerdo de 39 a 48 de 51, sin conjunto de validación independiente.
- Participantes: 13 personas de 30 a 78 años.

## Datos

`docs/resultados_evaluacion.csv` es la única tabla de resultados publicada: una fila por toma con un identificador anónimo (`T01`–`T19`), la sesión (1 o 2), las repeticiones detectadas y los tiempos del detector, del video y de los cronómetros (los cronómetros solo existen en la sesión 2). No tiene nombres, códigos de participante, edades, sexos ni fechas, y no permite saber a quién corresponde cada fila. Los tiempos están en segundos, con punto decimal.

Fuera de esa tabla, el repositorio **no incluye datos de participantes** (capturas, reportes, videos ni consentimientos). Las capturas reales se obtuvieron con consentimiento informado y se identifican por código. El `.gitignore` bloquea los formatos de captura y de salida para evitar subirlos por error.

## Cómo citar

Guerrero Mosquera, J. F. (2026). *FTSST-Insight: medición automática del Five Times Sit to Stand con cámara de profundidad* [Software, v0.2.0-experimental]. Proyecto de Grado, Ingeniería Telemática, Universidad Icesi. https://github.com/joseGuerrero2003/FTSST-Insight
