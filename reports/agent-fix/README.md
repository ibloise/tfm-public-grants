# AGENT-FIX — cierre de intervención

## Alcance y restricciones destructivas identificadas

La investigación documental descartaba conclusiones útiles si una afirmación no tenía un identificador de hallazgo reconocible por frase, y sustituía resultados parciales por textos genéricos. Los errores de proveedor o el agotamiento podían ocultar hallazgos ya persistidos. El contexto recortaba texto de evidencias y listas de condiciones. En elegibilidad, una investigación parcial bloqueaba la evaluación, la verificación no plenamente aceptada impedía cualquier evaluación informativa y una contradicción podía prevalecer sobre un incumplimiento obligatorio independiente. En la conversación había rutas de error que devolvían mensajes técnicos pese a existir resultados, una precondición de selección innecesaria y reintentos que no podían recuperar acciones previas compatibles.

## Cambios realizados

- La investigación conserva la conclusión original y la presentada, hallazgos, referencias válidas, referencias inválidas, incidencias de fundamentación, cuestiones pendientes, limitaciones, estado técnico y motivo de terminación. Las afirmaciones sin respaldo quedan señaladas como no verificadas. La cita puede cubrir un párrafo o bloque semántico.
- Los caminos de agotamiento, errores y prevención de bucles intentan síntesis dentro del presupuesto disponible; si no cabe otra inferencia, devuelven un resultado parcial construido con hallazgos y evidencias persistidos. Los textos semánticos de hallazgos y evidencias ya no se truncan silenciosamente.
- La elegibilidad admite inventarios parciales y consultas focalizadas. Una verificación parcial permite un resultado provisional; un error técnico permanece identificado como tal. Un incumplimiento obligatorio confirmado independiente puede dar resultado negativo con cobertura incompleta, mientras que la elegibilidad global positiva sigue siendo conservadora.
- El orquestador conserva resultados ante fallos posteriores, admite evaluación directa por identificador y reintenta acciones completadas solo cuando coincide la versión de comportamiento. Los argumentos opcionales vacíos inequívocos se normalizan sin inventar intención. Las proyecciones conservan alcance, incertidumbre, condiciones, excepciones y limitaciones.
- Se actualizaron fingerprints/versiones de investigación, verificación, evaluación y orquestación para que las ejecuciones nuevas no reutilicen resultados incompatibles. No se sobrescribieron investigaciones históricas deliberadamente.

## Pruebas de regresión

Comando ejecutado:

```bash
.venv/bin/python -m pytest -q tests/test_domain_services.py tests/test_application_interface.py tests/test_eligibility_partial_inventory.py tests/test_known_call_title_resolution.py tests/test_codex_open_json_arguments.py
```

Resultado: **56 pruebas aprobadas**. Incluyen conservación de conclusiones parciales y referencias inválidas, resultados anteriores a errores, reutilización de acciones compatibles, rechazo de acciones de versiones anteriores, evaluación focalizada/parcial, resultados provisionales y consolidación conservadora de elegibilidad. Se amplió la prueba existente de inventario parcial para invocar la evaluación sin selección previa.

## Validación operativa real

Se utilizó la configuración local existente A con `qwen3.5:9b` en Ollama, sin Astra. La comprobación de runtime observó el digest `56671c2a…`, cuantización Q4_K_M, `num_ctx=8192`, runner `llamacpp` y ejecución `100% GPU`. No se regeneraron embeddings documentales ni contextos RAG. Los artefactos completos de cada escenario y sus trazas están en `operational-runs/`.

| Escenario | Estado | Resultado | Llamadas | Tokens entrada/salida | Latencia sumada del modelo |
|---|---|---|---:|---:|---:|
| R01 — investigación con pérdida histórica de conclusión | Completo con estado funcional parcial | Se conserva una conclusión detallada, 3 hallazgos y 8 referencias de evidencia. Los bloques no enlazados se señalan como no verificados. | 3 | 9.332 / 853 | 24,8 s |
| E01 — elegibilidad desde inventario parcial | Completo con estado funcional parcial | Se evaluaron y verificaron 8 requisitos. La cobertura insuficiente produjo conclusión global indeterminada, sin elegibilidad positiva injustificada. | 20 | 24.947 / 5.399 | 148,5 s |
| D03 — turno conversacional integrado | Completo tras recuperar el turno persistido | El orquestador usó búsqueda y sintetizó 5 resultados; ninguno correspondía a vivienda pública. Expuso el desajuste y propuso una búsqueda focalizada. La recuperación sustantiva no resolvió el escenario. | 31 | 66.692 / 7.375 | 210,1 s |

**Consumo total:** 54 llamadas, 100.971 tokens de entrada, 13.627 de salida y 383,4 s (6,39 min) de latencia acumulada del modelo. El tiempo de pared de R01 fue 60,5 s y el paso de evaluación E01 189,0 s. D03 necesitó una ejecución inicial interrumpida por el límite del proceso y reanudaciones del mismo turno; su JSON conserva el turno final y la traza acumulada, por eso el tiempo de pared de esa última reanudación no representa todo el escenario. La suma de latencia de modelo permanece por debajo del límite operativo de 15 minutos. No se hicieron nuevas inferencias tras D03.

La comparación descriptiva con la ejecución histórica de D03 es limitada: el escenario sigue sin recuperar una convocatoria pertinente, aunque la nueva ruta preservó cinco candidatos, hizo explícito que ninguno respondía al objetivo y pidió autorización para una búsqueda dirigida. R01 sí corrigió la pérdida de conclusión observada históricamente. E01 demuestra que la evaluación parcial se ejecuta y mantiene indeterminada la conclusión global.

## Resultados completos, parciales y no ejecutados

- **Completos:** regresiones sintéticas (56/56); tres escenarios reales ejecutados al menos hasta un resultado final persistido; métricas de consumo obtenidas de las trazas.
- **Parciales por cobertura/datos:** R01 mantiene afirmaciones no verificadas; E01 no cubre todo el inventario; D03 no encontró una oportunidad pertinente. «Completo» describe la ejecución técnica, no la corrección factual o éxito funcional.
- **No ejecutados:** EVAL-005B completo, EVAL-006 completo y EVAL-007; no se ejecutó el conjunto de 14 regresiones como suite completa fuera de los módulos afectados; no hubo anotaciones humanas nuevas ni validación humana independiente. Las tres pruebas reales no sustituyen esos benchmarks.

## Problemas pendientes y limitaciones

- El caso D03 evidencia una limitación de recuperación/ranking vigente; este cambio no modifica ni reindexa el corpus ni garantiza que el sistema encuentre convocatorias pertinentes.
- Las pruebas sintéticas no acreditan corrección factual general. La validación real comprende solo tres escenarios y un modelo local.
- Una afirmación no trazable se preserva con señalización de incertidumbre; el sistema no valida automáticamente su veracidad semántica.
- Los resultados históricos se conservan, pero los componentes con fingerprint nuevo deben volver a ejecutarse para medir el comportamiento nuevo. No se regeneraron todos los artefactos históricos.
- No se modificaron Streamlit ni la memoria del TFM; los artefactos funcionales expuestos al orquestador sí conservan los campos de estado y fundamentación.

## Repetición posterior de benchmarks afectados

Ejecutar en un worktree/entorno aislado con la misma base y corpus congelados, guardando los resultados en directorios nuevos. EVAL-005B completo requiere que previamente se acepte el micro-piloto FIX2:

```bash
.venv/bin/python scripts/run_conversation_benchmark.py --full --config A --config C --resume --output-dir reports/eval-005b-agent-fix
```

EVAL-006 permite repetir bloques por separado; `R`, `E` y `M` son los más directamente afectados por cambios de investigación y elegibilidad:

```bash
.venv/bin/python scripts/run_eval006.py --block R --block E --block M --config A --config C --resume
```

EVAL-007 debe repetirse mediante su ejecutor/configuración existentes para medir los cambios del orquestador conversacional. No se inicia ninguno de estos comandos en esta intervención.

## Artefactos históricos reutilizables y regeneración necesaria

Se mantienen reutilizables las muestras/escenarios congelados, documentos originales, fragmentos, embeddings documentales, capturas, manifiestos y referencias experimentales: esta intervención no alteró su contenido. Los informes históricos EVAL-005B, EVAL-006 y EVAL-007 se conservaron intactos y sirven como comparación descriptiva, no como medición de la política nueva. Al repetir evaluación se deben regenerar los resultados de investigación, verificación, elegibilidad y turnos conversacionales afectados por los fingerprints y prompts nuevos. No hace falta readquirir, reprocesar, reindexar ni regenerar embeddings.

## Recomendación operativa

Mantener **Qwen 3.5 9B** como modelo operativo provisional: se ejecutó en la GPU configurada y completó los tres escenarios técnicamente, y no hay evidencia comparativa nueva suficiente para recomendar otra alternativa. Esta recomendación no implica que D03 haya satisfecho su objetivo ni que la validación limitada sustituya los benchmarks pendientes.
