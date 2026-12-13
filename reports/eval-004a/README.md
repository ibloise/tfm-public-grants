# EVAL-004A

Evaluación determinista de los campos categóricos y piloto del juez semántico sobre predicciones EVAL-003. Los artefactos fuente de EVAL-003 se leen sin modificarlos. Cada contexto se comprueba recalculando su fingerprint con el contexto y la traza RAG congelados.

## Alcance ejecutado

- 1.280 pares candidato-referencia cargados: 8 modelos × 20 convocatorias × 8 campos.
- 320 comparaciones categóricas: 80 Gold y 240 Silver. `unknown` se trata como categoría válida. Las métricas se denominan concordancia con referencia; Silver no representa verdad factual confirmada.
- 960 pares semánticos previstos: 240 Gold y 720 Silver.
- Muestras congeladas con semilla `20261213`: calibración de 24 pares y validación independiente de 48 pares. La validación no comparte convocatorias con calibración. Cuotas resultantes: cuatro observaciones por campo y tres por modelo en calibración; ocho por campo y seis por modelo en validación. Ambas muestras incluyen SEDIA y BDNS y ambos niveles de referencia. Se conservan las desviaciones de balance como distribución observada en los JSON.
- Se ejecuta el juez únicamente sobre calibración. La evaluación semántica completa y la validación del juez no se ejecutan en esta etapa.

## Resultado categórico

Concordancia exacta agregada por modelo (20 convocatorias por campo):

| Modelo | participation_mode | funding_type |
|---|---:|---:|
| `gemma4:e4b` | 15/20 (75 %) | 12/20 (60 %) |
| `gpt-6-luna` | 17/20 (85 %) | 15/20 (75 %) |
| `ministral-3:8b` | 3/20 (15 %) | 13/20 (65 %) |
| `phi4-mini:latest` | 4/20 (20 %) | 14/20 (70 %) |
| `qwen3.5:2b` | 7/20 (35 %) | 14/20 (70 %) |
| `qwen3.5:4b` | 13/20 (65 %) | 13/20 (65 %) |
| `qwen3.5:9b` | 10/20 (50 %) | 14/20 (70 %) |
| `qwen3:4b` | 9/20 (45 %) | 13/20 (65 %) |

Son concordancias con las referencias consolidadas; incluyen Silver y `unknown` como categoría. Los desgloses Gold/Silver, fuente, categoría, abstenciones y matrices están en los JSON agregados. El caso European City Facility conserva el Gold `unknown`; la sensibilidad está aislada en el artefacto específico.

## Piloto semántico de calibración

Se valoraron los 24 pares solicitados (24/24 completados; 18 llamadas agrupadas finales). La ejecución acumuló 12 intentos fallidos iniciales: un fallo de conectividad al descubrimiento de rutas y once rechazos de schema por `uniqueItems`. Tras retirar esa palabra clave no soportada y validar unicidad localmente, se completaron los 24 pares; luego se repitió el piloto con las definiciones originales requeridas. Los 30 resultados e intentos obsoletos se conservan en el JSONL y apuntan al intento que los sustituyó; el intento más reciente de cada par es completo. Codex CLI confirmó `codex-cli 0.177.3`.

Los 24 resultados finales consumieron 285.097 tokens de entrada, 8.942 de salida y 3.212 de razonamiento; latencia acumulada de las llamadas finales: 289 s. La escala ordinal final fue 10 correcto, 16 parcialmente correcto, 11 incorrecto y 1 indeterminado. Hubo una incidencia de referencia (`LIFE-2025-CET-EUCF`, `target_entities`), registrada sin modificar el benchmark. Las valoraciones incluyen aplicabilidad incorrecta entre topics, omisiones, confusión de roles y abstención no justificada; una respuesta contextual se marcó indeterminada donde el contexto no permitía confirmar los sectores. También se aceptó información adicional válida frente a referencias menos informativas. Estos juicios sirven para calibración humana, no para ajustar automáticamente el prompt. La hoja de calibración permite revisar la calidad de esas decisiones.

La muestra de calibración contiene 12 SEDIA y 12 BDNS, 7 Gold y 17 Silver; valida 4 por campo y 3 por modelo. La muestra de validación contiene 28 SEDIA y 20 BDNS, 12 Gold y 36 Silver; valida exactamente 8 por campo y 6 por modelo, sin convocatorias compartidas. Las desviaciones entre fuentes y niveles se deben al muestreo conjunto sujeto a esas cuotas y a la disjunción por convocatoria.

## Artefactos

- `categorical-predictions.jsonl`: comparaciones individuales.
- `categorical-metrics.json`, `confusion-matrices.json`, `categorical-model-comparison.csv`: métricas por modelo, campo, fuente y nivel.
- `sensitivity-analysis.json`: comparación principal con Gold intacto y sensibilidad `unknown`/`grant` limitada a `LIFE-2025-CET-EUCF`.
- `calibration-sample.json`, `validation-sample.json`: muestras congeladas con contextos exactos.
- `sample-id-manifest.json`: correspondencia de identidad para los IDs ocultos en las hojas humanas.
- XLSX de calibración y validación: no exponen modelo ni nivel de referencia; la validación no contiene resultados del juez.
- `calibration-judge-results.jsonl`: salidas, errores de contrato/proveedor, latencias, uso de tokens y trazas por llamada.
- `judge-configuration.json`, `reproducibility.json`: prompt/schema y trazabilidad.

## Juez

Configuración inicial: proveedor Codex CLI existente, `gpt-6-astra`, razonamiento `high`. La llamada recibe título e identificador, definiciones originales de campo del prompt clasificador, contexto congelado, referencias y predicciones solo para los campos solicitados. No recibe modelo candidato, identidad de origen de la referencia, nivel Gold/Silver, métricas técnicas ni datos de otros jueces. El proveedor deshabilita shell, apps y búsqueda web. El score numérico se añade localmente desde `rating`.

La agrupación efectiva es por modelo candidato y convocatoria; los seis campos se envían juntos cuando la selección contiene varios campos de esa combinación. La identidad del candidato solo se utiliza para agrupar/registrar la llamada y no forma parte del prompt.

## Ejecución reproducible

```bash
PYTHONPATH=src python reports/eval-004a/run_eval_004a.py
PYTHONPATH=src pytest -q tests/test_semantic_evaluation.py
```

La primera orden vuelve a ejecutar únicamente las 24 evaluaciones de calibración con el proveedor remoto autorizado; no vuelve a inferir el clasificador. Requiere Codex CLI autenticado y disponible.
