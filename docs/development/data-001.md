# DATA-001 — Arquitectura unificada de persistencia

## Resultado del hito

El esquema operativo nuevo se crea vacío en `data/public_grants.sqlite3`; los archivos quedan en `data/storage/originals/` y `data/storage/derived/`. La aplicación solo abre ese almacén a través de SQLAlchemy 2 y su esquema se versiona con Alembic. DATA-001 no migra ni consume los almacenes anteriores.

La aplicación mantiene convocatoria como `Grant` y fuente como entidad separada. Una captura versionada conserva el payload íntegro. `DocumentObject.sha256` deduplica los bytes y `DocumentReference` permite que varias convocatorias/capturas apunten al mismo objeto. Las representaciones dependen del objeto y de procesador, versión y hash de configuración; por ello una configuración idéntica no procesa repetidamente un documento compartido. Chunks y ocurrencias separan texto deduplicable de cada procedencia.

## Auditoría previa

### Bases de datos

La inspección de solo lectura encontró las siguientes bases canónicas y sus esquemas. No se modificaron.

| Ruta | Tablas de dominio y campos |
|---|---|
| `corpus/index.sqlite3` | `calls(source, source_id, acquisition_status)`; `captures(id, source, source_id, captured_at, raw_json, status, manifest_json)`; `documents(id, source, reference, metadata_json, is_external)`; `contents(sha256, size_bytes, path, verified)`; `document_observations(id, document_id, capture_id, status, sha256, observed_sha256, size_bytes, path, error, metadata_json)`; `document_occurrences(occurrence_key, source, source_id, capture_id, page, result_position, reference, identifier_json, call_identifier_json, language_json, url, relation, source_path, document_id, metadata_json)`; `relations(id, source, source_id, document_id, relation, capture_id)`; `runs(id, source, started_at, status, plan_json, plan_identity, mode)`; `run_calls(run_id, source_id, status, capture_id, error, updated_at)`. |
| `corpus/rag/rag.sqlite3` | `indexed_documents(document_id, source_content_id, source_content_sha256, representation_id, representation_sha256, representation_type, path, language, processing_fingerprint, metadata_json, alternate_representations_json, config_version)`; `document_relations(relation_id, indexed_document_id, source, source_id, capture_id, corpus_document_id, document_occurrence_key, relation, language, provenance_json)`; `chunks(chunk_id, indexed_document_id, text, position, block_type, section_hierarchy_json, locator_json, page_start, page_end, chunking_version, representation_type, representation_sha256, token_estimate, context_text)`; `chunk_occurrences(occurrence_id, chunk_id, source, source_id, capture_id, corpus_document_id, document_occurrence_key, relation, language, provenance_json)`; `chunk_builds(indexed_document_id, representation_type, representation_sha256, chunking_version, source_representation_type, source_representation_sha256, relations_generation, occurrences_generation, build_status, error, primary_representation_available)`; `chunk_limitations(limitation_id, indexed_document_id, code, path, detail)`; `catalog_limitations(limitation_id, code, source, source_id, capture_id, path, detail)`; `document_relation_state(indexed_document_id, generation)`, `document_occurrence_state(indexed_document_id, generation)`, `rag_meta(key, value)`; `lexical_entries(chunk_id, fts_rowid, content_fingerprint)`, `lexical_meta(key, value)` y la tabla FTS5 `lexical_fts(text, context, chunk_id)` (con sus tablas internas SQLite). |
| `corpus/rag/embeddings.sqlite3` | `embedding_profiles(profile_id, provider, model, requested_revision, effective_revision, dimensions, dtype, normalization, semantic_config_json, operational_config_json, profile_fingerprint, created_at)`; `chunk_embeddings(profile_id, chunk_id, input_fingerprint, vector_blob, dimensions, dtype, normalized, window_count, token_count, truncated, created_at)`; `embedding_builds(profile_id, status, chunk_generation, target_chunks, embedded_chunks, pending_chunks, error_count, run_id, started_at, finished_at, details_json)`; `embedding_runs(run_id, profile_id, status, started_at, finished_at, manifest_path, details_json)`; `embedding_errors(profile_id, chunk_id, input_fingerprint, error, updated_at)`; `embedding_meta(key, value)`. |
| `corpus_exp001/call-search.sqlite3` | `call_search_profiles(profile, kind, model, version, embedding_model, dimensions, created_at, document_count)`; `call_search_documents(profile, source, source_id, title, official_description, summary, topics_json, sectors_json, activities_json, target_entities_json, geographic_scope_json, participation_mode, funding_type, programme, status, closing_date, url, representation, representation_fingerprint, classification_id, classification_context_fingerprint, vector, dimensions, representation_kind)`; `call_search_fts(profile, source, source_id, title, content)` (FTS5 e tablas internas). |

Hay copias experimentales equivalentes bajo `corpus_exp001/index.sqlite3`, `corpus_exp001/rag/rag.sqlite3` y `corpus_exp001/rag/embeddings.sqlite3`; el índice de corpus añade `agent001_classifications` y `agent001_search_feedback`. Además de duplicar esquemas, contienen subconjuntos solapados: el índice principal y el experimental comparten 3 de 6 identidades fuente/ID, 40 de 40 identificadores de documento y 18 de 30 hashes de contenido. Revisión de conteos observada en esta auditoría: corpus principal 6 convocatorias, 12 capturas, 30 contenidos, 33 documentos indexados, 11 107 chunks/embeddings; corpus experimental 60 convocatorias, 60 capturas, 91 contenidos, 75 documentos indexados, 17 612 chunks/embeddings y 180 documentos de búsqueda. Las cantidades describen el estado auditado y pueden variar.

### Persistencia fuera de SQLite

- Agent-001 guarda clasificaciones y resultados de búsqueda en `reports/agent-001/classifications.jsonl`, `search_runs.jsonl`, logs JSON, `pilot.json`, configuración y exportaciones; también escribe feedback/clasificación de pilotaje en tablas añadidas al corpus experimental.
- Agent-002 (`EvaluationStore`) guarda manifiesto, memoria y resultado por evaluación en JSON, con acciones/evidencias en JSONL y logs JSON.
- Agent-003 (`Agent003Store`) guarda verificaciones, follow-ups, overlays de hallazgos/contradicciones y evaluaciones en JSON.
- Agent-004 (`ConversationStore`) guarda conversación completa, perfiles/historial, turnos, referencias y resultados como JSON; eventos, acciones e inferencias se anexan en JSONL. Sus artefactos de resultados también son archivos JSON.
- Scripts `scripts/agent_001.py` a `agent_005.py`, `exp_*`, `agent_005_scenarios.py` y `review_experiments.py` dependen de rutas `corpus*`, índices SQLite de RAG/búsqueda, pilotos y manifiestos/resultados JSON/JSONL en `reports/`. Son herramientas de experimentación/revisión y no deben ser dependencias de ejecución de la aplicación consolidada.

### Servicios que deberán adaptarse

DATA-002 debe migrar la capa de catálogo/adquisición y acceso documental: `corpus.py`, `services.py`, `bdns_acquisition.py`, `sedia_acquisition.py`, `processing.py`, `eu_document_downloader.py`, `sedia_reconciliation.py`. DATA-003 deberá adaptar `rag/index.py`, `rag/vector.py`, `rag/retrieval.py`, `rag/chunking.py`, `rag/hybrid.py`, `rag/applicability.py`, `rag/evidence.py`, `agent001/*`, `agent002/*`, `agent003/*`, `agent004/*` y la interfaz Streamlit que los consuma. Los exportadores pueden seguir produciendo informes derivados, que no serán entrada de recuperación.

## Diagrama entidad-relación

```mermaid
erDiagram
  SOURCES ||--o{ GRANTS : publica
  SOURCES ||--o{ ACQUISITION_RUNS : origen
  GRANTS ||--o{ GRANT_CAPTURES : versiona
  ACQUISITION_RUNS ||--o{ GRANT_CAPTURES : genera
  ACQUISITION_RUNS ||--o{ ACQUISITION_ERRORS : registra
  GRANTS ||--o{ DOCUMENT_REFERENCES : enlaza
  GRANT_CAPTURES ||--o{ DOCUMENT_REFERENCES : declara
  DOCUMENT_OBJECTS ||--o{ DOCUMENT_REFERENCES : deduplica
  DOCUMENT_OBJECTS ||--o{ DOCUMENT_REPRESENTATIONS : procesa
  DOCUMENT_REPRESENTATIONS ||--o| INDEXED_DOCUMENTS : indexa
  INDEXED_DOCUMENTS ||--o{ CHUNKS : divide
  CHUNKS ||--o{ CHUNK_OCCURRENCES : aparece
  DOCUMENT_REFERENCES ||--o{ CHUNK_OCCURRENCES : procedencia
  EMBEDDING_PROFILES ||--o{ CHUNK_EMBEDDINGS : perfila
  CHUNKS ||--o{ CHUNK_EMBEDDINGS : vectoriza
  GRANTS ||--o{ INVESTIGATIONS : investiga
  INVESTIGATIONS ||--o{ EVIDENCES : recupera
  CHUNKS ||--o{ EVIDENCES : fundamenta
  DOCUMENT_REPRESENTATIONS ||--o{ EVIDENCES : versiona
  INVESTIGATIONS ||--o{ FINDINGS : produce
  FINDINGS ||--o{ FINDING_EVIDENCE : vincula
  EVIDENCES ||--o{ FINDING_EVIDENCE : soporta
  CONVERSATIONS ||--o{ TURNS : contiene
  CONVERSATIONS ||--o{ MESSAGES : conserva
  CONVERSATIONS ||--o{ APPLICANT_PROFILES : versiona
  APPLICANT_PROFILES ||--o{ PROFILE_FACTS : expresa
  CONVERSATIONS ||--o{ ELIGIBILITY_EVALUATIONS : evalua
  ELIGIBILITY_EVALUATIONS ||--o{ REQUIREMENT_ASSESSMENTS : desglosa
  GRANTS ||--o{ ELIGIBILITY_EVALUATIONS : considera
```

## Diccionario de datos

| Grupo | Tablas | Uso y claves principales |
|---|---|---|
| Fuentes/catálogo | `sources`, `grants`, `grant_captures`, `document_objects`, `document_references` | `grants` tiene unicidad `(source_id, official_id)`; `source_metadata` y `raw_payload` conservan originales. `document_objects.sha256` es único. Referencias N:M efectivas entre convocatoria/captura y objeto. |
| Adquisición | `acquisition_runs`, `acquisition_errors` | Estado, selección explícita, timestamps y errores de ejecución. Captura diferencia `technical_status`, `document_coverage` y `regulatory_coverage`. |
| Procesamiento | `processing_tasks`, `document_representations`, `indexed_documents`, `chunks`, `chunk_occurrences` | Configuración/versionado y hash de proceso; representación única por objeto/procesador/versión/configuración; chunk conserva hash, posición, páginas, localizador y jerarquía. |
| Recuperación | `embedding_profiles`, `chunk_embeddings`, `lexical_documents`, `document_fts`, `grant_classifications`, `grant_search_representations`, `grant_embeddings`, `grant_lexical_index`, `grant_fts` | Embeddings BLOB en la DB; FTS5 está alojado en la misma DB. Las representaciones de convocatoria son derivadas; los metadatos de `grants` siguen disponibles sin clasificación. |
| Investigación | `investigations`, `evidences`, `findings`, `finding_evidence`, `verifications`, `pending_questions` | Investigación única por convocatoria/hash documental relevante. Evidencia guarda representación y chunk; hallazgos se vinculan a varias evidencias. `kind` permite requisito, condición, excepción o contradicción; `pending_questions` registra cuestiones abiertas. |
| Conversación/elegibilidad | `conversations`, `turns`, `messages`, `applicant_profiles`, `profile_facts`, `conversation_grants`, `eligibility_evaluations`, `requirement_assessments`, `conversation_references` | Estado reanudable, versiones de perfil y hechos etiquetados con certeza (explícito/inferido/desconocido/hipotético), relación con convocatorias y evaluación individual frente al perfil. |
| Trazabilidad | `model_configurations`, `model_inferences`, `action_executions`, `tool_executions` | Modelo solicitado/efectivo, configuración y versiones de prompts/contratos, tokens, latencia, estado, error e intentos. |

### Preparación calculada

No se guarda un único booleano «preparado». Se calcula desde filas vinculadas a la convocatoria: adquisición desde captura/ejecución y sus errores; procesamiento desde referencias→objetos→tareas/representaciones; fragmentación desde ocurrencias/chunks; léxico desde entradas FTS vinculadas; vectorial desde embeddings y perfiles efectivos; caracterización desde clasificación; descubrimiento desde metadatos originales (no requiere clasificación); investigación desde la existencia de una investigación cuyo fingerprint documental coincide con sus objetos/representaciones vigentes. Añadir otra convocatoria no altera fingerprints de documentos ni invalida investigaciones ajenas.

## Configuración y manifiesto

`config/application.yaml` valida ruta de base, almacén, modelo/revisión de embeddings, modelos por función, proceso, recuperación y límites de inferencia. Valores `unset` son explícitos y requieren selección antes de activar esas funciones. La configuración de modelo no se escoge por antigüedad; cada perfil tiene identidad/configuración persistida y solo puede existir una configuración activa por función.

`config/corpus.yaml` usa esquema v1 y solo admite `bdns` y `sedia`, `enabled`, `selection.mode: explicit` e identificadores únicos. El pipeline leerá esta selección al adquirir; no es filtro de recuperación. Cambiarlo no borra filas existentes. DATA-001 valida el archivo y no consulta redes.

## Uso y verificación

```bash
public-grants init
```

También: `public-grants init --config config/application.yaml --corpus-manifest config/corpus.yaml`. El comando valida ambas configuraciones, crea carpetas y aplica migraciones hasta `head`; repetirlo no crea otro almacén ni borra datos.

Pruebas unitarias sintéticas: `python -m pytest -q tests/test_data001_persistence.py` — **6 passed**. Cubren inicialización idempotente y vacía, FK, unicidad de convocatoria, hash documental, documento compartido, chunks/evidencia con procedencia, BLOB, conversación/elegibilidad, almacenamiento por hash y YAML válido/inválido. No se ejecutaron integraciones externas, inferencias, descargas ni procesamiento de corpus.

## Decisiones y límites pendientes

- No hay migración histórica ni capa de compatibilidad; los esquemas previos siguen intactos hasta hitos posteriores.
- Las columnas de payload originales son JSON SQLAlchemy/SQLite, permitiendo preservación completa pero sin normalización interna de cada API. Algunos campos comunes facilitan búsqueda y filtros.
- La restricción de selección por fuente de manifiesto se valida en código; no se usa como ACL de la aplicación.
- La disponibilidad documental está derivada, pero DATA-002/003 deberá implementar y optimizar sus consultas de estado.
- Los tipos de estado/facto son texto para permitir evolución; validadores de servicio deberán imponer vocabularios y transiciones.
- Las tablas de FTS5 se gestionan por la migración inicial y los disparadores mantienen altas, cambios y bajas.
- `config/application.yaml` deja modelos LLM como `unset`: no se infieren proveedores ni modelos operativos sin decisión de configuración del proyecto.
