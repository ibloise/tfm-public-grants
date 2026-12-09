# Arquitectura funcional

## Dominios

| Paquete | Responsabilidad |
|---|---|
| `acquisition` | Clientes BDNS y SEDIA, HTTP, selección y documentos descargados. |
| `catalog` | Contexto común y normalización de metadatos BDNS/SEDIA. |
| `corpus` | Coordinación de etapas incrementales de adquisición y preparación. |
| `documents` | Almacén físico, procesamiento, fragmentación y preparación documental. |
| `retrieval` | Proveedores de embeddings y consulta léxica común para la recuperación. |
| `classification` | Caracterización y resolución de resultados compatibles. |
| `investigation` | Investigación iterativa, memoria y evidencias documentales. |
| `eligibility` | Verificación de requisitos y evaluación contra perfiles. |
| `assistant` | Conversaciones persistentes, herramientas, perfil y referencias. |
| `llm` | Proveedores y runtime centralizado de modelos. |
| `persistence` | Modelos SQLAlchemy, sesiones y configuración centralizada. |
| `ui` | Presentación Streamlit; delega en servicios de aplicación. |

## Dependencias permitidas

`persistence.models` es el esquema compartido. `corpus.pipeline.CorpusPipeline` coordina las etapas del corpus y delega en los adaptadores y componentes de dominio. `catalog.temporal`, `catalog.normalization` y `documents.readiness` contienen reglas de negocio asociadas a sus dominios. Los dominios pueden usar modelos y
sesiones a través de servicios, pero no importan vistas de Streamlit ni la CLI.
`documents.formats` identifica originales por firma y estructura, conserva MIME y
procedencia, y `classify-objects` permite reclasificarlos localmente. La etapa de
procesamiento excluye páginas HTML genéricas y formatos no compatibles sin borrar
originales ni referencias.
Los PDF de más de `processing.page_batch_size` páginas (50 por defecto) usan el
`page_range` nativo de Docling. Cada rango completado se conserva bajo su tarea
para poder reanudar; la representación consolidada solo se registra al terminar
todos los lotes. La estrategia, el SHA-256 original y los rangos quedan en la
representación índice. Este límite operativo no cambia la huella de las
representaciones existentes.
La CLI y Streamlit llaman a `ApplicationService`, que compone las sesiones,
el proveedor de embeddings y el runtime de modelos. El módulo `ui/chat.py`
renderiza cada turno y usa los casos de uso públicos para selección contextual,
edición de perfil y reintentos.

`KnowledgeService` recibe un `CorpusRetrieval` y el almacén documental. El
recuperador consulta los índices vigentes con configuración, sesiones y
embeddings. El manifiesto de adquisición, los clientes HTTP y Docling se usan
en las operaciones explícitas de preparación del corpus.

## Flujos

- **Escritura.** `CorpusPipeline` coordina `acquisition/service.py`,
  `documents/processing.py`, caracterización e `retrieval/indexing.py`.
  Estas operaciones conservan el orden de etapas, los puntos de persistencia
  y las reglas de identidad que también utiliza la lectura.
- **Lectura.** `retrieval/service.py` consulta catálogo e índices. En búsqueda
  documental filtra por captura vigente y aplicabilidad antes de combinar
  BM25 y similitud vectorial mediante RRF. KnowledgeService carga detalle,
  procedencia y originales cuando el consumidor los solicita.
- **Turno.** `assistant/service.py` compone controlador, herramientas y almacén.
  Las herramientas registran las referencias de convocatoria y de evidencia
  en la conversación, y delegan investigación y elegibilidad. El perfil
  vincula los hechos conversacionales al mensaje de usuario activo.
- **Investigación.** `investigation/controller.py` decide qué acciones permite
  el presupuesto. `tools.py` mantiene el progreso efímero y prepara las
  proyecciones para el modelo. `store.py` conserva la memoria y las trazas
  en SQLite. El servicio decide vigencia, reutilización y reanudación.
- **Elegibilidad.** El servicio verifica cada requisito con sus evidencias,
  evalúa los requisitos respaldados frente al perfil y consolida la cobertura,
  dudas y resultados mediante `eligibility/decision.py`.

## Persistencia

La aplicación utiliza `data/public_grants.sqlite3` con SQLAlchemy 2, claves
foráneas, Alembic y FTS5. Los embeddings se guardan en la base de datos. Los
originales y derivados se guardan bajo `data/storage/` y se registran en SQLite.
`reports/` contiene exportaciones y no es una fuente operativa. No hay bases de
datos vectoriales externas ni almacenes JSON/JSONL operativos.

## Puntos de entrada

- CLI: `public-grants` (`public_grants.cli:main`).
- Streamlit: `streamlit run src/public_grants/ui/streamlit_app.py`.
- Servicios compartidos: `public_grants.application.ApplicationService` y
  `public_grants.knowledge.KnowledgeService`.
