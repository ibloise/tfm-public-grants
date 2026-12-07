# DATA-002 — Pipeline integrado de incorporación de conocimiento

## Alcance

DATA-002 añade adquisición limitada por manifiesto y sincronización local incremental sobre `data/public_grants.sqlite3` y `data/storage/`. No importa datos de los almacenes anteriores. Las dependencias de red, Docling, embeddings y LLM se inyectan; la integración automatizada utiliza dobles sintéticos. No se han descargado convocatorias, documentos ni modelos, ni se han ejecutado inferencias reales.

La inicialización aplica Alembic hasta `0002_integrated_pipeline`. El modelo SQLAlchemy también contiene las entidades de conversación y evaluación introducidas en DATA-001, pero su adaptación operativa queda para DATA-003.

## Arquitectura

```mermaid
erDiagram
  SOURCES ||--o{ GRANTS : publica
  GRANTS ||--o{ GRANT_CAPTURES : captura
  ACQUISITION_RUNS ||--o{ GRANT_CAPTURES : produce
  GRANT_CAPTURES ||--o{ DOCUMENT_REFERENCES : enumera
  DOCUMENT_OBJECTS ||--o{ DOCUMENT_REFERENCES : materializa
  DOCUMENT_OBJECTS ||--o{ DOCUMENT_REPRESENTATIONS : procesa
  PROCESSING_TASKS ||--o{ DOCUMENT_REPRESENTATIONS : genera
  DOCUMENT_REPRESENTATIONS ||--o| INDEXED_DOCUMENTS : indexa
  INDEXED_DOCUMENTS ||--o{ CHUNKS : fragmenta
  CHUNKS ||--o{ CHUNK_OCCURRENCES : aparece
  GRANT_CAPTURES ||--o{ CHUNK_OCCURRENCES : procedencia
  DOCUMENT_REFERENCES ||--o{ CHUNK_OCCURRENCES : localiza
  CHUNKS ||--o{ CHUNK_EMBEDDINGS : representa
  EMBEDDING_PROFILES ||--o{ CHUNK_EMBEDDINGS : configura
  GRANTS ||--o{ GRANT_CLASSIFICATIONS : caracteriza
  GRANTS ||--o{ GRANT_SEARCH_REPRESENTATIONS : describe
  GRANT_SEARCH_REPRESENTATIONS ||--o{ GRANT_LEXICAL_INDEX : indexa
  GRANT_SEARCH_REPRESENTATIONS ||--o{ GRANT_EMBEDDINGS : vectoriza
  EMBEDDING_PROFILES ||--o{ GRANT_EMBEDDINGS : configura
  GRANTS ||--o{ INVESTIGATIONS : investiga
  INVESTIGATIONS ||--o{ FINDINGS : produce
  INVESTIGATIONS ||--o{ EVIDENCES : cita
  DOCUMENT_REPRESENTATIONS ||--o{ EVIDENCES : versiona
  CHUNKS ||--o{ EVIDENCES : origina
  FINDINGS ||--o{ FINDING_EVIDENCE : relaciona
  EVIDENCES ||--o{ FINDING_EVIDENCE : relaciona
  CONVERSATIONS ||--o{ TURNS : contiene
  CONVERSATIONS ||--o{ MESSAGES : conserva
  CONVERSATIONS ||--o{ APPLICANT_PROFILES : versiona
  APPLICANT_PROFILES ||--o{ PROFILE_FACTS : recoge
  CONVERSATIONS ||--o{ ELIGIBILITY_EVALUATIONS : evalua
  ELIGIBILITY_EVALUATIONS ||--o{ REQUIREMENT_ASSESSMENTS : desglosa
  PIPELINE_RUNS ||--o{ PIPELINE_TASKS : registra
  SEARCH_RUNS ||--o{ SEARCH_RESULTS : ordena
```

FTS5 `document_fts` y `grant_fts` se mantienen desde sus tablas relacionales con triggers SQLite. Las puntuaciones, posiciones léxicas/vectoriales y RRF quedan registradas en `search_runs` y `search_results`. Los vectores `float32` se guardan como BLOB en la misma base, con perfil, dimensiones, hash de entrada y huella de la representación.

## Diccionario de datos

| Dominio | Tablas principales | Contenido y claves de procedencia |
|---|---|---|
| Fuente y catálogo | `sources`, `grants` | Fuente + identificador oficial único; campos normalizados, plazos, presupuesto, URL y JSON original completo en `source_metadata`. |
| Adquisición | `acquisition_runs`, `acquisition_errors`, `grant_captures`, `document_references`, `document_objects` | Capturas versionadas de respuesta; referencias pendientes/descargadas; objetos deduplicados por SHA-256. Los originales residen bajo `storage/originals/`. |
| Procesamiento | `processing_tasks`, `document_representations`, `indexed_documents` | Procesador, versión, hash de configuración, tipo y hash del derivado. JSON estructurado/Markdown residen bajo `storage/derived/`. |
| Fragmentación e índices | `chunks`, `chunk_occurrences`, `lexical_documents`, `embedding_profiles`, `chunk_embeddings` | Texto, jerarquía, páginas/localizador, versión de fragmentación y ocurrencias por captura/referencia. Índice FTS5 y vector por perfil activo. |
| Caracterización y búsqueda de catálogo | `grant_classifications`, `grant_search_representations`, `grant_lexical_index`, `grant_embeddings`, `search_runs`, `search_results` | Ocho campos de AGENT-001, huella del contexto, representación de metadatos siempre disponible, ranking BM25/vectorial/RRF y posiciones recuperadoras. |
| Investigación documental | `investigations`, `findings`, `evidences`, `finding_evidence`, `verifications`, `pending_questions` | Identidad por convocatoria, huella documental, objetivo, alcance y configuración. Cada evidencia apunta a representación y chunk concretos. |
| Conversación y elegibilidad | `conversations`, `turns`, `messages`, `applicant_profiles`, `profile_facts`, `conversation_grants`, `eligibility_evaluations`, `requirement_assessments`, `conversation_references` | Estado conversacional y versiones del perfil, hechos con certeza, selección de convocatorias y evaluación individual de requisitos. Adaptación del servicio pendiente de DATA-003. |
| Ejecución | `model_configurations`, `model_inferences`, `tool_executions`, `action_executions`, `pipeline_runs`, `pipeline_tasks` | Identidad/configuración de modelos, tokens, latencia, errores, intentos y progreso persistente por etapa. |

## Configuración y adquisición

`config/application.yaml` concentra DB, almacén, perfil E5, modelos por función, opciones Docling, fragmentación, recuperación y límites por rol. La revisión E5 fijada es `d2648e288f5fe1641aeab663a7fa6d1f0d1daff2`, dimensión 384, CUDA explícita, sin descargas automáticas; el runtime valida revisión y dispositivo efectivo antes de escribir vectores. La configuración Qwen 3.5 9B usa ventana operativa de 8192; verificación 4096. Se puede seleccionar otro perfil de manera explícita modificando esta configuración.

`config/corpus.yaml` solo limita adquisiciones. Acepta fuentes `bdns` y `sedia`, modo `explicit` y listas de identificadores. Cambiarlo no borra el catálogo y no se consulta durante la recuperación. BDNS mapea `descripcion`, `organo`, `presupuestoTotal`, `fechaInicioSolicitud`, `fechaFinSolicitud`, `textInicio`, `textFin` y `abierto`; no interpreta `fechaRecepcion` como plazo. Las variantes, idiomas, documentos y respuestas brutas SEDIA se preservan en captura/metadatos.

## Ejecución

Comandos operativos:

```bash
public-grants init
public-grants acquire --dry-run
public-grants acquire --source bdns --id 12345
public-grants acquire --source sedia --id <identificador>
public-grants sync --dry-run
public-grants sync
public-grants sync --source bdns --id 12345 --stage process --stage chunk
public-grants status
public-grants status --source sedia --id <identificador>
public-grants check
```

Para construir después el corpus real, declarar primero cada identificador en `config/corpus.yaml`, ejecutar `public-grants init`, `public-grants acquire` y finalmente `public-grants sync`. `acquire` es el único comando del pipeline que consulta las APIs. `sync` trabaja sobre capturas y archivos locales; no vuelve a consultar fuentes. No se ha ejecutado ninguno de esos comandos contra fuentes reales.

Las opciones `--source` y `--id` de `sync` limitan los objetos locales seleccionados. Las de `status` solo filtran la salida. Los comandos antiguos `process`, `rag`, `corpus`, `extract` y flujos de experimento permanecen como código transicional y no son invocados por `OperationalPipeline`; no forman parte del camino para construir el corpus DATA-002.

## Preparación, idempotencia e integridad

`preparation_status()` deriva el resultado de la captura más reciente y sus referencias, hashes físicos, representaciones con configuración vigente, chunks y ocurrencias, índices léxico/vectorial y perfil de embeddings configurado. Distingue cobertura documental y normativa de preparación técnica. No exige una investigación previa y no interpreta falta de documentos indexados como falta de requisitos.

La investigación se puede diferenciar por huella documental, objetivo, alcance y configuración. El estado temporal es dinámico: `open`, `upcoming`, `closed` o `unknown`; cancelaciones oficiales se indican además mediante `official_cancellation`. Un plazo indefinido no reemplaza el estado temporal.

`check()` valida FK, `PRAGMA integrity_check`, integridad de FTS5, hashes de objetos/derivados, dimensión/tipo/longitud/valores finitos/normalización de BLOB y correspondencia con el perfil y huella de representación.

## Interfaces para DATA-003

- Búsqueda: `OperationalPipeline.search_grants(query, source, identifier, temporal, limit)` y `search_documents(query, grant_id, limit)`.
- Preparación: `status()`, `status_one(grant_id)` y `check()`.
- Persistencia: `session_factory`, `session_scope`, modelos bajo `public_grants.persistence.models` y `DocumentStorage`.
- Caracterización: `GrantClassification` conserva los ocho campos y el servicio reusa `classification_prompt`, `validate_characterization` y `classify_context` de AGENT-001, sin su almacén JSON/SQLite histórico.
- Recuperación documental: los resultados incluyen chunk, captura, referencia, representación, localizador, puntuaciones y posiciones. Las evidencias nuevas podrán persistirse en `Evidence` con esos identificadores.

En DATA-003 deberán adaptarse `agent002` (elegibilidad), `agent003` (investigación), `agent004` (orquestación/conversaciones), `agent005`/Streamlit y las herramientas conversacionales; usar referencias a `grant_id`, `investigation_id`, representación y evidencia del esquema operativo. No se adapta aquí el ciclo conversacional completo.

## Decisiones y límites pendientes

- No se migran datos antiguos ni se leen las bases históricas. El manifiesto de adquisición tampoco es un filtro de consulta.
- El adaptador BDNS conserva el payload original y reconoce referencias documentales mediante claves conocidas del cliente actual; la heterogeneidad de ciertos payloads requiere validación al adquirir cada fuente.
- El adaptador SEDIA conserva páginas/variantes y metadatos documentales del cliente actual. Si un campo oficial no está disponible, queda desconocido y se conserva la respuesta original.
- Los estados técnicos se verifican por relaciones y hashes; la cobertura normativa sigue siendo una declaración conservadora de referencias obtenidas, no una certificación de exhaustividad jurídica.
- No hay descubrimiento masivo, consulta durante conversación, colas, servicio externo, base vectorial ni persistencia en `reports/`.
- La ejecución real de Docling, E5 y clasificación requiere dependencias/modelos locales compatibles y configuración de GPU verificada. Se deja sin ejecutar por las restricciones de este hito.
- Las conversaciones históricas JSON y sus servicios no se conectan automáticamente al nuevo esquema; esa adaptación y validación funcional corresponden a DATA-003.

## Verificación realizada

```text
PYTHONPATH=src python -m pytest -q tests/test_data001_persistence.py tests/test_data002_pipeline.py
11 passed

PYTHONPATH=src python -m pytest -q --ignore=tests/integration
532 passed, 6 skipped
```

Las pruebas usan SQLite temporal, llamadas HTTP simuladas, procesador sintético, embeddings deterministas y clasificador ficticio. Se excluyeron `tests/integration/`, que pueden acceder a APIs reales. Streamlit no está instalado en el entorno; sus dos pruebas opcionales se omiten mediante `importorskip`.
