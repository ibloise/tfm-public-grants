# EVAL-005A — Benchmark del asistente conversacional

## Diseño y alcance

Se prepararon **40 escenarios**: 10 de descubrimiento, 15 de investigación documental, 10 de elegibilidad y 5 multiturno. Los mensajes de usuario están separados de respuestas y evidencias en `scenarios.jsonl` y `reference-answers.jsonl`. No se ejecutó el asistente ni se hizo inferencia de modelos.

Puntos de entrada operativos inspeccionados: `ApplicationService.create_conversation()`, `run_assistant_turn()`, `conversation_data()` y `export_conversation()`; el turno delega en AssistantService/ChatController y ConversationTools, con KnowledgeService/CorpusRetrieval e investigadores y servicios de elegibilidad existentes. La ejecución futura debe crear una conversación nueva por escenario/configuración y exportarla con los mecanismos existentes.

## Corpus congelado

La SQLite local fue consultada en modo `mode=ro`; no se inicializó ApplicationService, pues `run_assistant_turn()` inicializa embeddings y algunas rutas de retrieval pueden persistir perfiles. El manifiesto registra hashes e inventario: **120 convocatorias** (BDNS 60, SEDIA 60), 120 capturas vigentes, 354 objetos documentales, 44018 chunks indexados y 120 convocatorias con caracterización completada distinta. La cobertura de caracterización no se equipara con la cobertura RAG de EVAL-003. El modo operativo configurado es `metadata` y EVAL-003 registró `rag`. Sin recalcular representaciones ni embeddings.

## Configuraciones

`experiment-configurations.json` define A (Qwen local en los cuatro roles operativos), B (configuración actual) y C (GPT-6 Luna en orquestación, investigación, verificación y compliance). Classification usa la caracterización precalculada de Qwen en las tres. ModelRuntime dirige `gpt-*` al proveedor Codex CLI y modelos restantes a Ollama. Esto verifica compatibilidad de enrutamiento en el código, no disponibilidad del CLI, credenciales, modelo local, GPU ni capacidad JSON real; no se realizó smoke test ni inference.

## Escenarios y referencias

Los escenarios reflejan el catálogo real y contienen consultas en español. D10 es un control negativo basado en el catálogo congelado. En relevancia, los positivos explícitos se anotaron por inspección de títulos/metadatos. Los demás registros no revisados permanecen sin etiquetar; por ello la mayoría de conjuntos no son exhaustivos y no corresponde informar Recall@k ni nDCG. El control negativo se limita a búsqueda en los 120 registros, no demuestra ausencia normativa fuera del corpus.

Las evidencias seleccionadas proceden de chunks vinculados a referencias de convocatoria y se guardan con SHA-256, chunk, localizador y procedencia. La selección es un punto de partida: referencias y relaciones de elegibilidad son **provisionales**; la revisión humana debe confirmar aplicabilidad, integridad de anexos y datos de cada convocatoria antes del benchmark. Algunos documentos genéricos pueden aparecer vinculados a muchas convocatorias; la rúbrica exige comprobar si la condición general resulta aplicable al topic. El documento específico de HORIZON-INFRA-2027-01-EOSC-02 no aparece entre las representaciones locales del expediente, aunque haya documentos de infraestructura/EOSC de 2025; no se reutilizaron como evidencia del topic 2027. Para la ayuda municipal al emprendimiento (943733) no se localizó un plazo inequívoco en las representaciones consultadas. En esos casos el esperado conserva la incertidumbre y registra la brecha, en vez de completar con conocimiento externo. `reference-review.xlsx` solo contiene referencias/expectativas; no se ejecutó ningún agente candidato.

La fecha de referencia para preguntas temporales es 2026-12-13. El expediente congelado puede incluir convocatorias cerradas o futuras: el estado de elegibilidad documental se separa de la posibilidad actual de presentar.

## Aislamiento y reutilización

La investigación se reutiliza por fingerprint de documentos, configuración/prompt/modelo y objetivo; el resultado previo se busca globalmente, incluso entre conversaciones. La elegibilidad reutiliza resultados completados dentro de conversación solo si coinciden documentos, perfil, identidades/configuraciones y contratos; verificación por requisito también compara fingerprints. Esto evita reutilización entre configuraciones distintas cuando el fingerprint cambia, pero no impide toda reutilización entre escenarios de la misma configuración. Para la ejecución posterior, registrar `reused` y `source` de cada llamada. Si una investigación previa cambia el contexto experimental, la adaptación mínima sería exponer un interruptor de bypass/namespace de caché experimental en el servicio existente; no duplicar DB ni arquitectura. En los diálogos sí se mantiene la reutilización dentro de esa conversación.

## Métricas y preguntas de investigación

La rúbrica define puntuaciones ordinales 0/1/2 y no evaluable por dimensión, sin puntuación global ponderada. Preguntas: (1) cómo varía la utilidad de descubrimiento y la evidencia final entre A/B/C; (2) qué diferencias aparecen en corrección, fundamentación, aplicabilidad, completitud suficiente e incertidumbre; (3) si las configuraciones identifican requisitos y datos faltantes sin declarar elegibilidad prematuramente; (4) qué costes/latencias, herramientas, iteraciones y errores acompañan las diferencias. Se separan ranking interno y recomendaciones finales.

## Limitaciones

- Solo existen 120 registros en el corpus local al congelarlo; las anotaciones de descubrimiento no son exhaustivas salvo el control negativo limitado.
- Las respuestas de referencia requieren revisión documental humana. No se llamó a GPT-6 Astra porque la inspección local bastó para preparar borradores y esta tarea no autoriza ejecutar lotes experimentales.
- La cobertura y calidad de documentos varía; catálogos con metadatos procesados no garantizan expedientes íntegros o vigentes.
- Las diferencias de proveedor (GPU/local vs Codex CLI, structured output y parámetros disponibles) pueden confundir la comparación; registrar versión y capacidades efectivas al ejecutar.
- El aislamiento de investigaciones entre conversaciones es incompleto debido a caché global por fingerprint. Las huellas de configuración reducen contaminación entre A/B/C, pero debe auditarse el indicador de reutilización.
- No se modificaron EVAL-003/004, el clasificador, retrieval, configuración permanente, índice, documentos, embeddings ni base de datos.

## Artefactos

Manifiesto: `corpus-manifest.json`; escenarios: `scenarios.jsonl`; respuestas: `reference-answers.jsonl`; evidencias: `reference-evidence.jsonl`; relevancia: `discovery-relevance.jsonl`; configuraciones: `experiment-configurations.json`; protocolo: `evaluation-rubric.json`; revisión: `reference-review.xlsx`; hashes y comprobaciones: `reproducibility.json`.
