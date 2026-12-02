# RAG-006 — estado parcial (ejecución detenida)

## 1. Resumen ejecutivo

La primera extracción vertical está implementada: tarea → recuperación léxica o
EvidenceBundle reutilizado → prompt versionado → proveedor Ollama/sintético →
JSON Schema → validación Pydantic → artefactos JSON. Hay resultados reales de
BDNS y SEDIA y se conservaron respuestas inválidas y truncadas.

**Estado: PARCIAL; no emitir GO para RAG-007.** Por indicación del usuario se
detuvieron las inferencias. El modelo se había ejecutado solo por CPU y el
rendimiento (76–298 s por llamada) es demasiado lento para continuar la
evaluación. **La siguiente ejecución debe pasar Ollama a GPU y comprobar el
dispositivo/contexto efectivos antes de proseguir.** No se usó GPU en esta
sesión.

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

No se descargaron modelos ni se iniciaron servicios. No se repitió CUDA. En la
reanudación hay que autorizar y configurar ejecución GPU en Ollama, comprobar
con `ollama ps` que el procesador no sea 100% CPU y medir memoria/contexto real
en RTX 3060 12 GB. El contexto anunciado de 262.144 no se debe asumir utilizable.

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

La tabla conserva las incidencias, incluso cuando una ejecución quedó marcada
`completed_with_issues`. Una extracción agrupada v2 de dos campos de
elegibilidad fue iniciada y luego interrumpida por el usuario; no generó un
artefacto de ejecución final.

## 6. Estado de validación y pruebas

La suite específica de extracción se ejecutó: **11 passed**. La suite completa
posterior a RAG-006 todavía no se ha ejecutado. RAG-005 cerró con 304 passed y
7 skipped antes de estos cambios; ese dato no sustituye la regresión final.

Errores reales que la validación detectó: objeto monetario devuelto como texto,
decimal con formato regional en vez de cadena decimal canónica, falta de citas,
campo con `not_found` y lista vacía, y respuesta cortada por límite de salida.
La respuesta original y sus métricas se conservaron. Se añadió el prompt v2 para
explicitar formato decimal, original literal, citas y propiedades requeridas;
la extracción individual BDNS v2 pasó validación determinista.

## 7. Pendientes al reanudar

1. Pasar Ollama a GPU RTX 3060 y verificar dispositivo, memoria y contexto
   efectivos antes de más inferencias.
2. Completar la corrida grouped v2 de elegibilidad detenida, o repetirla con GPU.
3. Ejecutar fieldwise y grouped para varios campos económicos con el mismo
   EvidenceBundle y revisar resultados frente a evidencia.
4. Añadir/terminar los casos de CLI e integraciones de extracción que falten.
5. Ejecutar suite completa, documentar skips y actualizar `test-results.md`.
6. Completar `metrics.json`, `REPRODUCE.md`, ejemplos representativos y sección
   final de limitaciones antes de recomendar GO/CONDITIONAL GO para RAG-007.

No se realizó commit ni push. La evaluación formal, comparación de modelos,
gold standard, verificación semántica con segundo LLM y consolidación legal
siguen fuera de este hito inicial.
