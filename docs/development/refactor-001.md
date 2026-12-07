# REFACTOR-001 — Organización funcional del paquete

## Resultado

El paquete ya no organiza componentes operativos por identificadores de hitos. La
implementación integrada queda distribuida así:

```text
src/public_grants/
├── acquisition/       # BDNS, SEDIA, HTTP y referencias/descarga
├── assistant/         # conversación, contratos, herramientas y servicio
├── catalog/           # contexto y normalización de metadatos
├── classification/    # caracterización de convocatorias
├── corpus/            # coordinación del ciclo incremental del corpus
├── documents/         # almacenamiento, lectura, fragmentación, preparación
├── eligibility/       # verificación y evaluación
├── investigation/     # investigación, persistencia de memoria y evidencias
├── llm/               # proveedores y runtime de modelos
├── persistence/       # modelos, configuración, sesiones y estado de preparación
├── retrieval/         # embeddings y normalización de consultas léxicas
├── ui/                # Streamlit
├── application.py     # servicios de aplicación consumidos por CLI/UI
├── knowledge.py       # lectura/recuperación compartida
└── cli.py             # único punto de entrada CLI
```

Streamlit se inicia con `streamlit run src/public_grants/ui/streamlit_app.py`.
La CLI instalada es `public-grants`. Ambas usan `ApplicationService`; los agentes
usan `KnowledgeService` y el mismo recuperador del corpus.

## Correspondencia de módulos

| Ubicación anterior | Ubicación funcional actual |
|---|---|
| `agent001/classification.py` | `classification/service.py` |
| `agent001/search.py` | `retrieval/query.py` |
| `agent002/{evaluator,models,operational}.py` | `investigation/{controller,contracts,service}.py` |
| `agent003/{contracts,eligibility,operational}.py` | `eligibility/{contracts,decision,service}.py` |
| `agent004/{controller,models,operational,tools}.py` | `assistant/{controller,contracts,service,tools}.py` |
| `rag/chunking.py` | `documents/chunking.py` |
| `rag/embeddings.py` | `retrieval/embeddings.py` |
| `rag/*` SQLite auxiliar | Eliminado; la recuperación operativa permanece en la base unificada |
| `persistence/pipeline.py` | `corpus/pipeline.py` |
| `persistence/storage.py` | `documents/storage.py` |
| `persistence/readiness.py` | `catalog/temporal.py`, `classification/compatibility.py` y `documents/readiness.py` |
| `persistence/knowledge.py` | `knowledge.py` |
| `persistence/application.py` | `application.py` |
| `llm.py` y `persistence/model_runtime.py` | `llm/providers.py` y `llm/runtime.py` |
| `streamlit_app.py` | `ui/streamlit_app.py` |
| `bdns.py`, `eu.py`, `http.py`, `eu_documents.py` | Módulos especializados dentro de `acquisition/` |

## Código retirado

Se eliminaron del código activo las carpetas `agent001` a `agent004`, los módulos
RAG con almacén SQLite propio, clientes/servicios duplicados de adquisición,
visores y CLI de pilotos, scripts de experimentos sustituidos y pruebas ligadas a
esas implementaciones. Se preservan las migraciones, documentos históricos de
hitos, especificaciones API y artefactos de usuario bajo `reports/`. No se importan
ni consultan los almacenes anteriores.

Se conservaron pruebas unitarias aplicables y se renombraron según su propósito:
persistencia, pipeline del corpus, servicios de dominio e interfaz integrada.
Las pruebas que dependían del descargador histórico eliminado también se retiraron;
la descarga vigente se prueba a través de los clientes/adaptadores actuales.

## Decisiones

- La normalización multifuente y las reglas temporales residen en `catalog`; los identificadores oficiales
  y metadatos originales siguen almacenándose sin pérdida.
- `CorpusPipeline` queda bajo `corpus`, fuera de persistencia. Coordina el ciclo,
  mientras adquisición, documentos, clasificación y recuperación conservan sus
  implementaciones de dominio.
- `KnowledgeService` es una interfaz compartida de aplicación y no un modelo ni
  una responsabilidad de base de datos. No lee `corpus.yaml` para recuperar.
- El almacén físico vive en `documents`; los modelos ORM y sesiones continúan en
  `persistence`.
- No se añaden aliases de compatibilidad para los imports anteriores.
- Los estados funcionales de índice se nombran por el catálogo (`catalog-search-v1`)
  y no por un piloto experimental.

## Validación

Comandos ejecutados:

```sh
python -m compileall -q src/public_grants
python -m pytest -q
```

La suite aplicable usa proveedores/transportes simulados y finalizó con 109
pruebas aprobadas y 7 omitidas. Las omitidas pertenecen a `tests/integration/`,
que consulta APIs reales y permanece opcional según las instrucciones del
repositorio. No se ejecutaron modelos reales, descargas ni procesamiento del
corpus real.

## Limitaciones

`CorpusPipeline` es todavía el coordinador que implementa internamente algunas
etapas y operaciones de búsqueda del catálogo. La estructura ya lo sitúa fuera de
persistencia y reutiliza componentes de dominio, pero una extracción adicional
de cada etapa en servicios separados elevaría el alcance y el riesgo de cambio
funcional de este correctivo. `ApplicationService` también conserva consultas de
lectura específicas para las vistas, aunque Streamlit no ejecuta SQL de negocio.
