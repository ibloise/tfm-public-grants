# DATA-003 — Integración de agentes sobre persistencia unificada

## Alcance

DATA-003 añade la ruta operacional de AGENT-002, AGENT-003 y AGENT-004 sobre SQLAlchemy y la base SQLite del corpus, consolida el acceso común a conocimiento y corrige la recuperación léxica documental para puntuar cada chunk con FTS5/BM25. Reutiliza controladores, contratos, prompts y políticas existentes. AGENT-001 permanece como caracterizador y buscador; sus representaciones compatibles tienen fallback a metadatos oficiales.

No se migran datos, no se consultan APIs, ni se ejecutan modelos reales. Los módulos de pilotos y almacenes antiguos permanecen como código histórico, sin ser invocados por la nueva ruta operacional.

## Relaciones principales

```mermaid
erDiagram
  GRANT ||--o{ GRANT_CAPTURE : snapshots
  SOURCE ||--o{ GRANT : publishes
  GRANT_CAPTURE ||--o{ DOCUMENT_REFERENCE : lists
  DOCUMENT_OBJECT ||--o{ DOCUMENT_REFERENCE : resolves
  DOCUMENT_OBJECT ||--o{ DOCUMENT_REPRESENTATION : derives
  DOCUMENT_REPRESENTATION ||--o{ INDEXED_DOCUMENT : indexes
  INDEXED_DOCUMENT ||--o{ CHUNK : splits
  CHUNK ||--o{ CHUNK_OCCURRENCE : appears_as
  CHUNK ||--o| CHUNK_LEXICAL_INDEX : searchable_by
  CHUNK ||--o{ CHUNK_EMBEDDING : represented_by
  GRANT ||--o{ GRANT_CLASSIFICATION : characterized
  GRANT ||--o{ GRANT_SEARCH_REPRESENTATION : searchable_as
  GRANT_SEARCH_REPRESENTATION ||--o| GRANT_LEXICAL_INDEX : indexed_by
  GRANT_SEARCH_REPRESENTATION ||--o{ GRANT_EMBEDDING : vectorized_by
  GRANT ||--o{ INVESTIGATION : investigated
  INVESTIGATION ||--o{ EVIDENCE : cites
  CHUNK ||--o{ EVIDENCE : supports
  DOCUMENT_REPRESENTATION ||--o{ EVIDENCE : provenance
  CONVERSATION ||--o{ MESSAGE : contains
  CONVERSATION ||--o{ TURN : contains
  CONVERSATION ||--o{ APPLICANT_PROFILE : versions
  CONVERSATION ||--o{ CONVERSATION_RESULT : records
  INVESTIGATION ||--o{ VERIFICATION : verifies
  VERIFICATION ||--o{ ELIGIBILITY_EVALUATION : evaluates
  ELIGIBILITY_EVALUATION ||--o{ REQUIREMENT_ASSESSMENT : details
```

El esquema completo y las columnas están definidos en `persistence/models.py`. Las relaciones de procedencia en los resultados de búsqueda y evidencias apuntan a chunk, representación, captura y referencia; la selección de una ocurrencia compartida queda acotada a la convocatoria y captura consultadas.

## Diccionario de datos (resumen)

| Área | Entidades persistentes | Responsabilidad |
| --- | --- | --- |
| Catálogo y adquisición | `Source`, `Grant`, `GrantCapture`, `DocumentObject`, `DocumentReference`, `AcquisitionRun`, `AcquisitionError` | Catálogo común, identidad fuente+identificador, snapshots, bytes deduplicados y referencias conocidas/resueltas. |
| Procesamiento | `DocumentRepresentation`, `IndexedDocument`, `Chunk`, `ChunkOccurrence`, `ChunkLexicalIndex`, `ProcessingTask` | Derivaciones versionadas, fragmentos, procedencia de ocurrencias e índice FTS5 por fragmento. |
| Búsqueda | `EmbeddingProfile`, `ChunkEmbedding`, `GrantClassification`, `GrantSearchRepresentation`, `GrantLexicalIndex`, `GrantEmbedding`, `SearchRun`, `SearchResult` | Representaciones versionadas y recuperadores léxicos/vectoriales; cada ejecución conserva filtros, ranking y procedencia. |
| Investigación | `Investigation`, `Finding`, `Evidence`, `FindingEvidence`, `PendingQuestion`, `Verification`, `RequirementAssessment`, `EligibilityEvaluation` | Inventario documental focalizado, citas, verificación independiente y evaluación condicionada al perfil. |
| Conversación | `Conversation`, `Message`, `Turn`, `ApplicantProfile`, `ProfileFact`, `ConversationGrant`, `ConversationReference`, `ConversationResult` | Estado reanudable, versiones del perfil, hechos tipados, referencias cortas y resultados de herramientas. |
| Trazabilidad | `ModelConfiguration`, `ModelInference`, `ActionExecution`, `ToolExecution` | Modelo solicitado/efectivo, configuración, tokens, latencia, intentos, errores y acciones. |

Los datos originales de APIs permanecen en payloads y metadatos fuente. Los requisitos verificados son distintos de su evaluación contra un perfil. Los artefactos JSON de `ConversationResult` son resultados derivados en SQLite, no almacenamiento JSON externo.

## Interfaces operativas

- `persistence.knowledge.KnowledgeService`: catálogo, ficha y caracterización vigente, referencias, preparación, búsqueda de grants/chunks, lectura de chunk, ampliación de contexto y procedencia.
- `persistence.pipeline.OperationalPipeline`: adquisición/sincronización, indexación y `check()`; la búsqueda ordinaria no consulta el manifiesto.
- `agent002.operational.investigate(...)`: investigación con el controlador AGENT-002 existente, memoria/hallazgos/evidencias en SQLite y comprobación previa de preparación.
- `agent003.operational.OperationalEligibilityService`: inventario elegibilidad, verificación y evaluación separadas; conserva verificaciones compatibles al cambiar el perfil.
- `agent004.operational.run_turn(...)`, `SQLConversationStore`, `OperationalConversationTools`: turnos reanudables y herramientas del controlador existente.
- `persistence.model_runtime.OperationalModelService`: perfiles explícitos por propósito y preflight de proveedor; las pruebas pasan proveedores sintéticos y no invocan esta ruta real.
- CLI: `public-grants agent status` y `public-grants agent conversation --id ID` consultan la persistencia unificada.

Las operaciones persistentes delimitan transacciones breves; inferencias y operaciones extensas ocurren entre transacciones. Para AGENT-002/003 se inyecta proveedor, lo que permite pruebas sin inferencia real; para runtime configurado se usa `OperationalModelService.role_provider(role)`.

## Correctivos de DATA-002

- FTS5/BM25 documental ahora tiene una fila por chunk con texto/contexto; los filtros de convocatoria, captura y representación vigente se aplican antes del ranking. La fusión híbrida conserva similitud coseno y RRF y reutiliza `_lexical_terms` para stopwords y términos técnicos.
- `search_grants` admite estados, límites de apertura/cierre, intersección temporal, referencia determinista e inclusión histórica; por defecto excluye cerradas/canceladas, y la ficha directa no depende de ese filtro.
- La resolución de caracterización comprueba ejecución, modelo, versiones, huella contextual y fingerprint de configuración; la falta de caracterización usa metadatos oficiales.
- `check()` verifica hashes, FKs, FTS, BLOBs y cobertura de chunks y representaciones/índices/vectorización de convocatorias con perfil efectivo. No equipara preparación técnica con cobertura normativa; esta última permanece explícitamente desconocida/parcial cuando la captura deja referencias pendientes.
- Migraciones 0003–0007 añaden índice léxico por chunk, procedencia de evidencia/búsqueda, resultados conversacionales y compatibilidad de caracterizaciones.

## Pruebas

Validación local de DATA-003 ejecutada con base temporal y proveedores sintéticos:

```bash
PYTHONPATH=src:tests python -m pytest -q tests/test_data002_pipeline.py tests/test_data001_persistence.py tests/test_data003_operational.py
```

Resultado: **13 passed**. Incluye upgrade Alembic desde esquema vacío a 0007, construcción multifuente sintética, persistencia de investigación y flujo conversacional de búsqueda/selección/evaluación. No se descargaron documentos o modelos ni se ejecutaron inferencias reales.

La prueba completa de regresión aplicable debe volver a ejecutarse después de los últimos cambios en cobertura de `check()`; las pruebas externas/integración real quedan excluidas según las restricciones del proyecto.

## Dependencias históricas eliminadas de la nueva ruta

La ruta operacional no usa `EvaluationStore` de archivos, `reports/agent-002`, `corpus_exp001`, RAG/embeddings SQLite anteriores, `ConversationStore` JSON, manifiestos de pilotos ni inicializadores experimentales. Permanecen APIs históricas en módulos legacy para transición, sin compatibilidad de almacenamiento en los servicios operacionales.

## Decisiones y límites pendientes

1. Los contratos operacionales son adaptadores alrededor de controladores y prompts existentes, no una reescritura de agentes.
2. No se construye el corpus real ni se validan respuestas de proveedores reales en este hito.
3. La revisión de pesos de modelos requiere ejecutar preflight/inferencia en el runtime autorizado; DATA-003 no descarga ni carga pesos.
4. El soporte real de SEDIA/BDNS y su cobertura documental sigue sujeto al pipeline sintético de DATA-002 hasta una adquisición posterior autorizada.
5. AGENT-004 entrega interfaces de servicio para DATA-004; Streamlit no se reconstruye aquí.
6. La serialización de resultados de herramientas en `ConversationResult` preserva datos de reanudación, pero su esquema de payload sigue siendo el contrato de cada herramienta.

## Interfaces previstas para DATA-004

Streamlit puede consumir `KnowledgeService`, `SQLConversationStore`/`run_turn`, las vistas de preparación de `OperationalPipeline`, `OperationalEligibilityService` y el comando de exportación que se añada como derivación. Ninguna interfaz debe leer directamente `reports/`, el manifiesto para filtrar catálogo o almacenes anteriores.
