# RAG-006 — extracción estructurada mediante LLM

## 1. Resumen ejecutivo

La primera extracción vertical está implementada: tarea → recuperación léxica o
EvidenceBundle reutilizado → prompt versionado → proveedor Ollama/sintético →
JSON Schema → validación Pydantic → artefactos JSON. Hay resultados reales de
BDNS y SEDIA y se conservaron respuestas inválidas y truncadas.

**Estado: baseline funcional completada; CONDITIONAL GO para RAG-007.** Las
nueve llamadas históricas se ejecutaron en CPU y se conservaron. La
continuación reanudó `qwen3.5:9b` en la RTX 3060, confirmó `100% GPU` y realizó
cuatro ejecuciones de extracción sobre bundles existentes. La suite completa pasó. Los
resultados permiten continuar con verificación semántica y consolidación, pero
no constituyen una evaluación de precisión ni demuestran suficiencia de citas.

## 2. Componentes ya implementados

- Catálogo versionado con diez campos: seis económicos, duración y tres de
  elegibilidad. Los importes se modelan con `Decimal`; el esquema distingue
  presupuesto global/topic y límites de ayuda.
- Estados semánticos separados de errores operativos; `not_found` no implica
  `not_stated`.
- Protocolos `GenerationRequest`, `GenerationResult` y `LLMProvider`; adaptador
  Ollama HTTP local y proveedor sintético offline.
- Estrategias `fieldwise` y `grouped`; consultas fijas en catálogo y
  recuperación léxica/vectorial/híbrida configurable desde CLI.
- Prompt v2 con esquema por campo, contexto y salida limitados, original literal,
  cita requerida y tratamiento del contenido documental como dato no confiable.
- Validación de JSON, forma, estados, tipos, unidades, moneda, límites y citas
  resolubles. La validación no certifica que una cita respalde semánticamente
  el dato.
- Persistencia explícita e inmutable bajo `runs/<run_id>/`: tarea, bundle,
  prompt, respuesta cruda, resultado y validación. `extract inspect` inspecciona
  la ejecución sin volver a inferir.

## 3. Modelo y entorno de inferencia

Ollama CLI 0.40.17. `qwen3.5:9b` fue elegido provisionalmente de los modelos
locales existentes; `ollama show` indica 9B, Q4_K_M, contexto teórico 262.144 y
requisito Ollama >=0.30.0. El digest observado fue
`56671c2ab9385f9cfcb404638e32cd62d88e3501d44822208363c010179a3c90`.
Configuración usada en esta exploración: contexto 8.192, temperatura 0, semilla
42, salida 512–1.024 tokens, `num_gpu=0`. `ollama ps` confirmó 100% CPU, modelo
cargado de 6,5 GB y contexto efectivo 8.192. La API devolvió `prompt_eval_count`,
`eval_count` y duraciones.

No se descargaron modelos. En la continuación, `ollama ps` confirmó
`qwen3.5:9b` Q4_K_M con procesador `100% GPU`, contexto efectivo 4.096 y runner
`llamacpp`. La GPU reportó aproximadamente 6,9 GiB usados tras las extracciones. El contexto
anunciado de 262.144 no se asumió utilizable. El adaptador ahora aborta antes
de `/api/chat` cuando `/api/ps` no confirma GPU.

## 4. Corpus y evidencias

La base del checkout tenía cero chunks. Se copió `corpus/` a
`/tmp/rag006-corpus`, donde `rag build`, `rag chunk` e `index-lexical` dejaron
33 documentos, 1.790 relaciones, 11.107 chunks, 500.409 ocurrencias y 11.107
entradas FTS sincronizadas. No se escribieron artefactos RAG en el corpus
original ni se generaron embeddings nuevos. La recuperación de las corridas
nuevas fue léxica; bundles RAG-005 existentes se reutilizaron para contrastar
estrategias con el mismo contexto.

El checkout no tiene un perfil de embeddings válido disponible, por lo que la
recuperación vectorial/híbrida no se incluyó en estas extracciones. El cierre
debe probarla cuando se disponga de un perfil vigente, sin regenerar embeddings
que ya existan.

## 5. Ejecuciones reales observadas

Todas las ejecuciones completas guardan prompt, bundle, respuesta y validación
en `runs/`. Los resultados son exploratorios y no constituyen una evaluación
de precisión.

| Fuente y campos | Estrategia | Resultado técnico | Tokens entrada/salida | Latencia |
|---|---|---|---:|---:|
| BDNS 945390, `total_budget` | fieldwise, prompt v2 | Extraído `1817944.00 EUR`, ámbito convocatoria, cita `E003`; validación válida | 1.352 / 208 | 121,2 s |
| BDNS 945390, `total_budget`, `max_grant` | grouped, prompt v1 | `total_budget` rechazado: separadores españoles dentro de `amount`; `max_grant` `not_found` | 1.448 / 148 | 91,2 s |
| SEDIA FARM2FORK-03, `total_budget`, `max_grant` | grouped, prompt v1 | Ambos `not_found`; validación válida | 1.745 / 254 | 107,7 s |
| SEDIA FARM2FORK-03, `max_grant` | fieldwise, mismo bundle | `not_found`; distingue contribución esperada de límite máximo | 1.569 / 173 | 76,4 s |
| SEDIA FARM2FORK-03, cuatro campos económicos | grouped, prompt v1 | Respuesta truncada al límite de 512 tokens; JSON inválido conservado | 2.064 / 512 | 216,6 s |
| SEDIA FARM2FORK-03, `total_budget` | fieldwise, mismo bundle | `not_found` con posibles alternativas/ámbito incierto; estado requiere revisión semántica | 1.649 / 471 | 196,9 s |
| SEDIA FARM2FORK-03, `project_duration` | fieldwise | `not_found`; sin duración numérica explícita en evidencias | 1.440 / 144 | 82,2 s |
| SEDIA FARM2FORK-03, elegibilidad (tres campos) | grouped, prompt v1 | Rechazado: faltaron citas en campos `extracted` y país `not_found` incluyó lista vacía | 1.360 / 725 | 298,0 s |
| SEDIA FARM2FORK-03, `max_grant` | fieldwise, prompt v1 | Valor monetario en texto libre; rechazo de dominio, respuesta conservada | 3.948 / 77 | 130,4 s |

Continuación GPU sobre bundles sin reconstruir:

| Fuente y campos | Estrategia | Resultado técnico | Tokens entrada/salida | Latencia |
|---|---|---|---:|---:|
| SEDIA FARM2FORK-03, `eligible_countries`, `eligible_entity_types` | grouped, prompt v2 | Válido: tipos de entidad extraídos; países `not_found`. La justificación menciona E005 sin citarlo, por lo que requiere revisión semántica | 1.288 / 523 | 12,5 s |
| BDNS 945390, `total_budget`, `max_grant` | grouped, prompt v2 | `total_budget` extraído `1817944.00 EUR` (E003); `max_grant` ambiguo sin alternativas y rechazado por validador | 1.555 / 457 | 11,5 s |
| BDNS 945390, mismos campos y bundle | fieldwise, prompt v2 | `total_budget` extraído y `max_grant` `not_found`; ambos formatos/citas formalmente válidos | 2.731 / 612 | 14,5 s en dos llamadas |
| SEDIA FARM2FORK-03, `project_duration` | fieldwise, prompt v2 | `not_found`, respaldado por evidencias de plantilla sin duración numérica | 1.547 / 195 | 5,6 s |

La comparación BDNS mantiene bundle y modelo. Grouped reduce a una llamada,
pero aquí falla la forma del estado ambiguo; fieldwise usa dos llamadas y
valida ambos objetos. `not_found` y las citas son formalmente válidos, no una
confirmación de que la evidencia sea semánticamente suficiente.

La tabla conserva las incidencias, incluso cuando una ejecución quedó marcada
`completed_with_issues`. Una extracción agrupada v2 de dos campos de
elegibilidad fue iniciada y luego interrumpida por el usuario; no generó un
artefacto de ejecución final.

## 6. Estado de validación y pruebas

La suite completa posterior a RAG-006 terminó con **317 passed, 7 skipped, 0
failed**. Los siete skips son integraciones HTTP opcionales (`TFM_INTEGRATION=1`).
Se añadieron pruebas que verifican que Ollama no llama al modelo cuando `/api/ps`
informa CPU o un contexto distinto. La inferencia GPU se verificó aparte con
`ollama ps` y `nvidia-smi`.

Errores reales que la validación detectó: objeto monetario devuelto como texto,
decimal con formato regional en vez de cadena decimal canónica, falta de citas,
campo con `not_found` y lista vacía, y respuesta cortada por límite de salida.
La respuesta original y sus métricas se conservaron. Se añadió el prompt v2 para
explicitar formato decimal, original literal, citas y propiedades requeridas;
la extracción individual BDNS v2 pasó validación determinista.

## 7. Limitaciones y recomendación

La evaluación es pequeña; `not_found` no implica ausencia documental y la
validación de citas solo confirma que el identificador existe en el bundle.
Los documentos y resultados asociados están en `reports/rag-006/runs/`.
Quedan para siguientes fases el gold standard, evaluación formal de relevancia,
verificación semántica de citas, comparación de modelos y consolidación legal.

**Recomendación: CONDITIONAL GO para RAG-007**, condicionado a que RAG-007
consuma las extracciones como candidatas trazables y realice allí la revisión
de suficiencia/correspondencia entre afirmación y evidencia. No utilizar estos
resultados como decisión de elegibilidad sin revisión.

No se realizó commit ni push. La evaluación formal, comparación de modelos,
gold standard, verificación semántica con segundo LLM y consolidación legal
siguen fuera de este hito inicial.
