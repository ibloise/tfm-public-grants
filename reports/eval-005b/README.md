# EVAL-005B — Benchmark conversacional

## Alcance y estado

Este benchmark restringe la experimentación a las 20 convocatorias seleccionadas en EVAL-003. Reutiliza el `ApplicationService`, el asistente conversacional, sus herramientas, los servicios de conocimiento e investigación, la persistencia SQLite y las exportaciones operativas. No crea un corpus, índice documental ni agente alternativo. EVAL-003 y EVAL-004 permanecen como fuentes históricas de entrada.

El diseño congelado contiene 30 escenarios y 38 mensajes de usuario: seis de descubrimiento, doce de investigación, ocho de elegibilidad y cuatro conversaciones de tres turnos. La ejecución prevista comprende 90 conversaciones y 114 turnos en las configuraciones A, B y C. La clasificación Qwen es precalculada y común a todas ellas.

Estado de los trabajos: véase `execution-status.json` cuando exista. Las respuestas asistidas por GPT-6 Astra se identifican como provisionales hasta revisión humana. Este bloque no incluye evaluación semántica final de respuestas candidatas ni selección de modelo.

## Resultado de la ejecución

La ejecución completa alcanzó las 90 combinaciones y terminó con fallos conservados: 40 conversaciones completadas (incluidas las respuestas con estado `partial`) y 50 fallidas. El sistema produjo 102 de los 114 turnos de usuario previstos; los turnos posteriores a un fallo de orquestación no se ejecutaron. Hay 91 filas de conversación acumuladas porque el timeout de proveedor en B:E01 se reintentó una vez. Los artefactos distinguen los 90 resultados efectivos de ese intento sustituido.

| Configuración | Conversaciones efectivas | Completadas o parciales | Fallidas | Turnos registrados | Tokens entrada / salida | Latencia LLM acumulada |
|---|---:|---:|---:|---:|---:|---:|
| A — Local | 30 | 21 | 9 | 36 | 425.563 / 15.057 | 540,7 s |
| B — Híbrida actual | 30 | 19 | 11 | 36 | 432.493 / 15.186 | 676,0 s |
| C — Frontera | 30 | 0 | 30 | 30 | 1.820.881 / 12.486 | 883,1 s |

A produjo 192 llamadas LLM; B, 196; C, 90. Los tokens de razonamiento separados no están disponibles en la persistencia instalada. Las métricas efectivas son las que se usan para la comparación; los intentos sustituidos se conservan en `conversation-results.jsonl`, `turn-results.jsonl` y `execution-status.json`.

Las fallas observadas fueron principalmente de contrato del agente. En A, 9; y en B, 11; las conversaciones fallidas incluyeron acciones con `filters.identifier` vacío. En C hubo 30 fallos: 18 acciones `search_calls` sin `query` y 12 acciones `update_profile` sin una lista `changes` no vacía. Las llamadas a GPT-6 Luna se completaron, pero las respuestas no superaron la validación del asistente. No se repitieron los fallos de contrato para intentar mejorarlos. Varias investigaciones también agotaron el límite operativo de 12 acciones y terminaron `partial`; ese comportamiento queda en las trazas.

En el piloto (12 conversaciones, 18 turnos previstos), 7 conversaciones completaron o devolvieron una respuesta parcial y 5 quedaron fallidas. El primer intento B:E01 sufrió `ReadTimeout`; el reintento único completó. B:R01 falló por contrato y no se repitió. Las cuatro conversaciones C del piloto fallaron por contrato. Estos resultados forman parte de las cifras completas y no son ejecuciones adicionales.

La indexación experimental verificó CUDA (`cuda:0`, RTX 3060) y conservó 120 convocatorias operativas. Las 20 representaciones del benchmark usan las caracterizaciones Qwen RAG seleccionadas de EVAL-003. Antes/después se mantuvieron 44.018 chunks y 44.018 embeddings de chunks, 354 objetos documentales y 337 clasificaciones; se registran fingerprints compactos de esos conjuntos. Se actualizaron exclusivamente las representaciones semánticas y léxicas de las convocatorias seleccionadas. La advertencia del codificador sobre una entrada de 551 tokens frente a su longitud de secuencia de 512 quedó registrada; no se alteró el modelo ni la configuración para evitarla.

La construcción de referencias realizó 14 llamadas GPT-6 Astra/high satisfactorias: 389.804 tokens de entrada, 43.454 de salida y 1.103,6 s acumulados. Una llamada suplementaria fue rechazada por el proveedor al emitir un evento de herramienta; quedó registrada como intento fallido. La corrección posterior de cinco referencias se hizo mediante inspección de la captura local completa y fragmentos fuente: FARM2FORK incluye resultados específicos, fechas 20/04/2027–23/09/2027 y presupuesto de 11,8 M€ (5–6 M€ por proyecto); EUCF exige al menos tres solicitantes no afiliados de tres países elegibles y fija hasta 60.000 € por concepto; IMCAP abre el 22/10/2026 y cierra el 21/01/2027. Los borradores anteriores y sus incidencias se conservan en los registros de referencia. Todas las referencias continúan provisionales y pendientes de revisión humana.

## Adaptación del corpus

Los identificadores oficiales proceden directamente de `config/evaluation.yaml` y se cotejan con EVAL-003. El manifiesto de caracterizaciones enlaza cada predicción Qwen 3.5 9B con su registro persistido, intento de inferencia, modo RAG, prompt/configuración, fingerprints de contexto, captura y objetos documentales. No se regeneran clasificaciones. El ejecutor activa esas caracterizaciones al indexar las representaciones semánticas y léxicas de las 20 convocatorias; la comprobación compara IDs de documentos, chunks, embeddings documentales y hashes de objetos antes y después.

El ámbito experimental se pasa explícitamente a las instancias de aplicación creadas por el ejecutor. Búsqueda semántica, léxica e híbrida, selección por identificador, documentos y expansiones de fragmentos respetan el conjunto admitido antes de limitar resultados. Las instancias normales, sin ámbito, conservan el catálogo completo. La reutilización de investigaciones se delimita por conversación experimental, mientras que documentos, chunks, embeddings y caracterizaciones se comparten legítimamente.

## Escenarios y referencias

`scenarios.jsonl` contiene únicamente los mensajes que se envían al asistente y objetivos separados. `reference-answers.jsonl`, `reference-evidence.jsonl` y `discovery-relevance.jsonl` son referencias de evaluación y nunca se agregan a los prompts candidatos. La matriz de descubrimiento cubre las 6 consultas por las 20 convocatorias; los valores no evaluables se representan como `null`, no como irrelevancia. El control negativo pregunta por un observatorio astronómico escolar y se juzga frente a esa necesidad exacta.

Las referencias se preparan usando artefactos documentales locales y chunks de las capturas vigentes, no solamente el contexto del clasificador. Las citas de Astra se validan frente a los identificadores efectivamente proporcionados. Los documentos originales no se duplican. Las preguntas temporales fijan fecha de referencia explícita. Los artefactos Excel son hojas de revisión humana; las etiquetas asistidas por LLM no equivalen a anotación humana.

La muestra mantiene una pregunta de diagnóstico de European City Facility, pero limita su peso a tres preguntas de investigación y dos escenarios de elegibilidad. Los cuatro pares de elegibilidad permiten examinar requisitos concretos y no implican por sí mismos una decisión global positiva. Los escenarios multiturno fijan los mensajes por adelantado y documentan el perfil esperado; no se adaptan durante la ejecución a la respuesta de una configuración.

## Configuraciones y ejecución

Las configuraciones experimentales están en `experiment-configurations.json`. El ejecutor adapta los modelos en memoria; no modifica `config/application.yaml`. La ejecución es serial para evitar interferencias entre modelos locales y recursos GPU. Los proveedores, modelos efectivos, turnos, llamadas disponibles, latencia, tokens, herramientas, errores y reutilización se conservan en trazas y exportaciones conversacionales.

Comandos desde la raíz del repositorio:

```bash
PYTHONPATH=src python scripts/build_experimental_conversation_benchmark.py
PYTHONPATH=src python scripts/review_experimental_references.py
PYTHONPATH=src python scripts/run_conversation_benchmark.py --pilot
PYTHONPATH=src python scripts/run_conversation_benchmark.py --full --resume
PYTHONPATH=src python scripts/run_conversation_benchmark.py --status
```

La revisión Astra usa Codex CLI con esfuerzo `high`, sin herramientas ni búsqueda web, y lee solamente persistencia/representaciones locales. El ejecutor bloquea el reuso si cambian los hashes de escenarios, referencias, evidencias, relevancia, rúbrica, configuraciones o manifiestos congelados. Reanudar conserva el historial de conversaciones fallidas y no repite conversaciones ya completadas.

## Métricas previstas

Descubrimiento: Precision@5, Hit@5, Recall@5, MRR y nDCG@5, reportando como principales relevancia ≥1 y complementariamente relevancia =2. En un control sin relevantes no se calculan recall ni nDCG. Se informan por separado el ranking interno y las recomendaciones finales.

Investigación: valoración ordinal por corrección factual, fundamentación, aplicabilidad, completitud suficiente, incertidumbre y cumplimiento de la pregunta. Elegibilidad: concordancia por requisito y decisión global, incumplimientos, requisitos omitidos, datos faltantes y afirmaciones positivas no justificadas. Conversación: objetivo por turno y conversación, conservación/actualización de perfil, resolución de referencias y aclaraciones. No se calcula una puntuación global ponderada.

Rendimiento: latencia, llamadas y tokens por rol, herramientas, iteraciones, errores de proveedor y contrato, presupuestos y reutilización. La persistencia disponible no expone tokens de razonamiento como contador separado; se documentará como no disponible, sin estimarlo.

## Límites

- Las referencias de relevancia y respuestas asistidas por Astra son provisionales y requieren revisión humana independiente.
- La exhaustividad de documentos se limita a expedientes y representaciones ya presentes en el corpus congelado; no se adquieren documentos ni se corrigen las limitaciones de recuperación de European City Facility.
- La aplicación registra el ranking y resultados de herramientas que expone en sus trazas; algunos parámetros efectivos del proveedor Codex CLI pueden no ser verificables desde la capa operativa.
- Las representaciones de convocatoria sí pueden actualizarse para usar las caracterizaciones RAG seleccionadas; no se recalculan embeddings de chunks ni procesamiento documental.
- Los resultados del piloto y del benchmark son ejecuciones del sistema, no anotaciones de calidad. La revisión semántica se reserva para EVAL-005C.
