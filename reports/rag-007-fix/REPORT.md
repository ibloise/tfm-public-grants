# RAG-007-FIX — Informe correctivo

## Resumen

Se corrigieron los ocho hallazgos de revisión sin modificar ejecuciones históricas. El estado de extracción, las incidencias del proveedor, la verificación y la selección de consolidación se conservan ahora como dimensiones separadas. La suite offline finaliza con **351 pruebas superadas y 7 integraciones omitidas**.

## Hallazgos y cambios

1. **Revalidación e incidencias operativas.** `DeterministicVerifier` conserva la validación histórica, la revalidación actual y las incidencias de proveedor, truncamiento y advertencias. Un JSON revalidable que terminó por longitud queda como no evaluable y no puede pasar a verificación semántica. La consolidación también excluye respuestas con error o `finish_reason=length`.
2. **Identidad del candidato.** Se añadió `candidate_fingerprint`, calculado sobre ejecución, índice, campo, estado, valores, alternativas, condiciones, citas, bundle y esquema. Las verificaciones guardan una instantánea del candidato; la consolidación recalcula la huella y exige coincidencia de huella, extracción y bundle. Artefactos históricos sin identidad suficiente permanecen `not_evaluated`.
3. **Promoción conservadora.** Solo se selecciona una afirmación extraída con valor utilizable, validación positiva, sin bloqueo operativo y verificación de afirmación respaldada. Un candidato discrepante pendiente, inválido o sin verificación no se descarta para resolver el campo.
4. **Comparabilidad.** `compare_candidates()` distingue equivalencia, compatibilidad, ámbito diferente, incompatibilidad e indeterminación. Compara importes con Decimal, reconoce listas sin orden significativo y conserva operadores, moneda, condiciones y ámbito. Las duraciones mínima y máxima pueden ser complementarias. La política no realiza conversión de moneda ni inferencia jurídica.
5. **Inmutabilidad.** El verificador prepara copias independientes. La justificación se excluye solo del prompt y no se modifica el candidato recibido.
6. **Alternativas e interrupciones.** Cada llamada de alternativa conserva prompt, respuesta, proveedor, juicio y métricas. La persistencia incremental guarda cada subllamada al terminar; una interrupción conserva llamadas ya completadas.
7. **Preflight común.** Extracción y verificación reutilizan `generation_preflight()`. Estima los mensajes efectivos y registra el tamaño del esquema aparte, margen, reserva de salida y tokenizer aproximado. No elimina citas ni recorta mensajes. El recuento real del proveedor se registra después.
8. **Afirmación frente a estado.** La verificación declara `assertion` o `extraction_state`. Un estado de incertidumbre respaldado no significa que exista un valor positivo. `not_found` e `insufficient_evidence` siguen sin demostrar ausencia documental global; `not_applicable` requiere citas y respaldo explícito.

## Compatibilidad histórica

Los runs de RAG-006 y RAG-007 no se reescribieron. Las verificaciones antiguas que solo asocian ejecución/campo/bundle no tienen huella de candidato verificable y, por tanto, no se enlazan automáticamente en una consolidación nueva. Esto puede convertir una selección histórica previamente resuelta en `unknown` hasta que exista una asociación explícita; se conserva el artefacto original y la política es intencionalmente conservadora.

El candidato BDNS `total_budget=1817944.00 EUR` y E003 se mantiene como referencia histórica, no como gold standard. La inspección literal confirma el importe y su referencia a la convocatoria; el juicio semántico de EXP-000 señaló también una posible diferencia entre “cuantía máxima prevista” y “dotación total”.

## Verificación

Comando: `.venv/bin/python -m pytest -q -rs`

Resultado: **351 passed, 7 skipped, 0 failed** (13,98 s). Los skips corresponden a integraciones HTTP marcadas `TFM_INTEGRATION=1`.

Las pruebas nuevas cubren truncamiento con JSON revalidable, proveedor fallido, candidato inmutable, huellas por valor/cita/ámbito/alternativa, cita de bundle discordante, candidato pendiente discrepante, comparabilidad de importes/listas/duraciones, alternativas persistidas y conservación de subllamadas ante interrupción. Las pruebas deterministas y sintéticas no requieren Ollama, GPU ni red.

## Estado técnico

**GO para congelar el baseline técnico corregido**, condicionado a mantener las verificaciones históricas no enlazables como no evaluadas. Los casos de salida LLM inválida o no respaldada son errores observables que deben permanecer en el conjunto experimental; no invalidan por sí solos la integridad del pipeline.
