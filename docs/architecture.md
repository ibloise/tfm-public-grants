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
`assistant`, `investigation` y `eligibility` consumen la misma interfaz
`KnowledgeService`; no mantienen recuperadores ni almacenes paralelos. La UI y CLI
llaman a `ApplicationService` y al pipeline existente. Los clientes externos
solo se invocan desde operaciones explícitas de adquisición, nunca desde un turno
conversacional.

## Flujo

```text
config/corpus.yaml -> acquisition -> catalog / persistence
                                      |
                 documents -> retrieval -> classification
                                      |
                          KnowledgeService
                         /       |       \
                 assistant investigation eligibility
                         \       |       /
                      ApplicationService
                        /           \
                      CLI          Streamlit
```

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
