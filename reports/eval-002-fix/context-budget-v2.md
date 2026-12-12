# EVAL-002-FIX — presupuesto de contexto v2

## Calibración

Se analizaron 133 inferencias locales de caracterización con estimación previa y contador de entrada real. Los ratios son `tokens reales / tokens estimados`:

| Modalidad | n | Media | Mediana | Máximo | p90 | p95 | p99 |
|---|---:|---:|---:|---:|---:|---:|---:|
| metadata | 124 | 0,640 | 0,634 | 0,736 | 0,674 | 0,701 | 0,725 |
| rag, todas | 9 | 1,307 | 1,332 | 1,383 | 1,383 | 1,383 | 1,383 |
| rag, excluyendo 2 respuestas potencialmente truncadas | 7 | 1,285 | 1,268 | 1,358 | 1,357 | 1,358 | 1,358 |
| total | 133 | 0,685 | 0,635 | 1,383 | 0,704 | 1,232 | 1,375 |

Las dos respuestas potencialmente truncadas fueron separadas porque sus contadores podrían no representar toda la entrada original. Se fija un factor `1,5`: cubre el máximo observado, incluida esa observación censurada, con margen adicional. Es una elección empírica conservadora para este corpus, no una garantía estadística frente al truncamiento.

El detalle reproducible y las observaciones están en [estimator-calibration.json](estimator-calibration.json).

## Cambio aplicado

El preflight y el constructor RAG comparten ahora la misma fórmula y configuración:

`ceil(estimated_input_tokens * 1.5) + 1200 + 512 <= 8192`

El estimador original sigue siendo `utf8-bytes-div-4-v1`; la estrategia de seguridad queda identificada como `estimated-input-scale-v1`. El factor y la estrategia forman parte de los fingerprints para no reutilizar contextos ni inferencias incompatibles. La configuración experimental está en `config/evaluation.yaml`; no se cambió la configuración operativa de otros roles. Las trazas conservan estimación original/corregida, factor, margen, ventana solicitada, fragmentos seleccionados/excluidos, contadores reales y motivo de finalización.

## Repetición Qwen: BDNS 918664

Resultado completo y validado contra los ocho campos. Qwen 3.5 9B ejecutó con digest `56671c2a…179a3c90`, ventana Ollama 8192 y confirmación `100% GPU`. Registró 5330 tokens de entrada, 400 de salida y `finish_reason=stop`. El preflight estimó 4205 tokens y 6308 corregidos; `6308 + 512 + 1200 = 8020`, dentro de 8192. Seleccionó 5 fragmentos y excluyó 7 por presupuesto. Identificadores: caracterización `d2cb4d96-d069-4544-b796-b898b79d0418`, inferencia `5acc1b3d-ee5d-4a92-81f3-4cdda4508d8f`.

## Piloto con presupuesto definitivo

Se completaron las cuatro convocatorias con cada modelo, sin errores de inferencia. Las caracterizaciones exportadas contienen 32 anotaciones por modelo. `context-budget-v2-comparison.json` verifica que, para cada convocatoria, Qwen y Astra recibieron el mismo objeto contextual, fingerprint y lista de chunks; conserva también los chunks excluidos y las trazas de inferencia.

| Convocatoria | Qwen entrada/salida | Astra entrada/salida | Chunks seleccionados |
|---|---:|---:|---:|
| DIGITAL-ECCC-2024-DEPLOY-NCC-06-MS-COORDINATION | 5633 / 223 | 13607 / 249 | 6 |
| HORIZON-CL6-2027-02-FARM2FORK-03 | 5185 / 335 | 13291 / 385 | 5 |
| BDNS 918664 | 5330 / 400 | 13461 / 373 | 5 |
| BDNS 896999 | 5015 / 326 | 13309 / 307 | 4 |

Qwen confirmó ventana 8192 y GPU en las cuatro ejecuciones. Astra terminó con `finish_reason=completed`; su proveedor registra uso de tokens de Codex, incluyendo el contexto de servicio y esquema, y no consume el parámetro local `context_window` como límite del modelo. Por ello, las cifras reales de entrada de Astra no se comparan directamente con la ventana de Ollama. El presupuesto determinista común limita la evidencia suministrada (y se comprueba por fingerprint), pero no puede imponer a Codex una ventana de 8192 que el proveedor no expone en este contrato.

La cobertura de campos informados en estas cuatro anotaciones por campo fue: Qwen, 31/32 informados y un `unknown` en `participation_mode`; Astra, 25/32 informados, dos listas vacías y cinco `unknown` (cuatro en `participation_mode`). Son conteos descriptivos, no una evaluación de calidad semántica.

Artefactos completos:

- [Exportación Qwen](qwen-rag-context-budget-v2.json)
- [Exportación Astra](astra-rag-context-budget-v2.json)
- [Comparación, fingerprints y fragmentos](context-budget-v2-comparison.json)
- [Calibración detallada](estimator-calibration.json)

Las exportaciones previas (`qwen-rag.json`, `astra-rag.json` y demás) se conservan sin cambios como artefactos históricos.

## Validación y recomendación

La suite unitaria completa, excluyendo `tests/integration`, pasó: **190 passed**. No se ejecutaron integraciones externas adicionales. El factor recomendado para congelar el benchmark del clasificador es `1,5`, con ventana Qwen de 8192, salida máxima de 1200 y margen de 512. La configuración mantiene el mismo contexto documental para todos los modelos; los límites de ventana efectivos propios de cada proveedor siguen sujetos a lo que este informe puede verificar.

No se ejecutó el lote de 20 convocatorias.
