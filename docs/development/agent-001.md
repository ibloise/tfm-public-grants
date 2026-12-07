# AGENT-001: caracterización y recuperación de convocatorias

## Sincronización operativa del corpus

El manifiesto `reports/agent-001/pilot.json`, las clasificaciones y los perfiles `agent-001-v1` se conservan como artefactos experimentales. El flujo operativo recorre el corpus local completo y escribe perfiles separados: `baseline:operational-v1` y `enriched:qwen:operational-v1`. Este último usa una clasificación de la versión vigente y la huella contextual actual cuando existe; en caso contrario indexa la representación original. La columna `representation_kind` identifica `classification` u `original` por convocatoria.

Comandos para sincronizar las 60 convocatorias actuales:

```bash
python scripts/agent_001.py status --corpus corpus_exp001
python scripts/agent_001.py classify-corpus --corpus corpus_exp001 --model qwen
python scripts/agent_001.py index --corpus corpus_exp001
python scripts/agent_001.py status --corpus corpus_exp001
```

La clasificación solo invoca el modelo para convocatorias sin resultado compatible. Para simular la selección sin inferencia, añadir `--dry-run`. La sincronización del índice se puede repetir: solo calcula embeddings para representaciones nuevas o modificadas, conserva convocatorias previas y actualiza FTS y vectores juntos.

Para incorporar convocatorias nuevas de BDNS, después de adquirirlas y guardarlas en el corpus:

```bash
python scripts/agent_001.py classify-corpus --corpus corpus_exp001 --source bdns --model qwen
python scripts/agent_001.py index --corpus corpus_exp001 --source bdns
python scripts/agent_001.py status --corpus corpus_exp001
```

Se pueden limitar las convocatorias de trabajo con `--id ID` (repetible) y `--limit N`. La indexación acepta los mismos filtros. El índice RAG documental no forma parte de estos comandos y no se reconstruye.

## Fuentes y persistencia

- `corpus/index.sqlite3` contiene convocatorias, capturas originales, relaciones y documentos descargados. AGENT-001 añade `agent001_classifications` de forma explícita al ejecutar `classify`; las filas guardan dimensiones funcionales, modelo, versión, fingerprint de entrada y referencias a contexto/log.
- Las ejecuciones completas se guardan bajo `reports/agent-001/logs/`. Los contextos compactos y congelados se comparten entre los modelos en `reports/agent-001/contexts/` y se identifican mediante fingerprint.
- El recuperador reutiliza el índice léxico documental existente en modo solo lectura únicamente cuando la descripción original es breve. No sincroniza, migra ni reconstruye ese índice.
- `corpus/<...>/call-search.sqlite3` es un índice independiente a nivel de convocatoria. Sus perfiles son `baseline`, `enriched:qwen:agent-001-v1` y `enriched:ministral:agent-001-v1`; no comparte tablas con el índice de chunks.
- Las valoraciones de caracterización y relevancia de búsqueda se guardan por separado en `reports/agent-001/classification-reviews.jsonl` y `search-relevance.jsonl`.

La muestra se selecciona de forma determinista con semilla `1701`, agrupando por programa y recorriendo los grupos en rondas. La versión actual se prepara sobre `corpus_exp001`, que contiene 60 convocatorias; la muestra congelada contiene 20 IDs y contextos idénticos para Qwen y Ministral. Las consultas piloto versionadas están en `src/public_grants/agent001/data/evaluation-queries-v1.json`.

## Instalación y ejecución

Desde la raíz del proyecto:

```bash
.venv/bin/pip install -e '.[review,embeddings]'
.venv/bin/python scripts/agent_001.py prepare
.venv/bin/python scripts/agent_001.py status
.venv/bin/python scripts/agent_001.py classify --model qwen
.venv/bin/python scripts/agent_001.py classify --model ministral
.venv/bin/python scripts/agent_001.py index
.venv/bin/python scripts/agent_001.py evaluate-search
.venv/bin/python scripts/agent_001.py export
.venv/bin/streamlit run scripts/review_experiments.py --server.address 127.0.0.1
```

Opciones disponibles: `--corpus`, `--output`, `--limit`, `--dry-run` y `--retry-errors` donde aplica. Se puede pasar `--top-k` a `evaluate-search`. El corpus predeterminado es `corpus_exp001`; las rutas también aceptan `PUBLIC_GRANTS_CORPUS` y `AGENT001_OUTPUT`.

`classify` usa el proveedor Ollama existente con `qwen3.5:9b` o `ministral-3:8b`. No inicia el servidor ni descarga modelos. Antes de inferir, Ollama exige identidad del modelo cargado, 100% de ejecución GPU y contexto efectivo de 8192; si no confirma GPU, no envía la solicitud. Para embeddings, `index`, `evaluate-search` y la búsqueda interactiva reutilizan el perfil de `rag/embeddings.sqlite3` bajo el corpus configurado, cargan el modelo local exclusivamente en CUDA y rechazan la operación antes de inferir si CUDA no está disponible. `--dry-run` no carga proveedores.

La inicialización de cada bloque reutiliza la precarga de EXP-002/EXP-001 y recarga el modelo si GPU o contexto no son compatibles. Para reintentar un caso fallido por modelo, use primero `classify --model qwen --limit 1 --retry-errors` y después `classify --model ministral --limit 1 --retry-errors`. Para reintentar el piloto completo y encadenar las etapas dependientes solo si cada etapa finaliza correctamente:

```bash
.venv/bin/python scripts/agent_001.py classify --model qwen --retry-errors && \
.venv/bin/python scripts/agent_001.py classify --model ministral --retry-errors && \
.venv/bin/python scripts/agent_001.py index && \
.venv/bin/python scripts/agent_001.py evaluate-search && \
.venv/bin/python scripts/agent_001.py export
```

El índice enriquecido y las exportaciones del piloto solo usan filas que coinciden con la convocatoria, modelo, versión y fingerprint del contexto registrado en `pilot.json`. Los intentos fallidos previos permanecen en la base de datos y en `logs/`.

La reanudación omite clasificaciones completadas para el mismo modelo, versión y contexto. Los errores se omiten hasta que se solicite `--retry-errors`. `index` construye perfiles enriched solo si las 20 caracterizaciones del modelo están completadas, para mantener los mismos IDs entre rankings.

## Visor y exportaciones

El Streamlit se limita a tres pantallas: explorador de convocatorias, comparación de los dos clasificadores y evaluación comparativa de los tres índices. Las búsquedas interactivas solo se ejecutan al pulsar el botón; no clasifican convocatorias. Las valoraciones humanas son generales por caracterización y por pareja consulta-convocatoria.

`export` genera `classifications.csv`, `classifications.jsonl`, `search_results.csv`, `REPORT.md` y `AGENT-001-review.zip`. El ZIP contiene los contextos compactos, consultas y configuración; los logs completos permanecen fuera del paquete. El informe no calcula precisión ni recall sin relevancias adjudicadas.

## Límites

- La caracterización permanece orientativa; no establece elegibilidad jurídica.
- Los filtros objetivos solo excluyen por fuente, programa, estado y fecha de cierre conocida. Las dimensiones inferidas nunca son filtros de exclusión.
- El baseline usa título y descripción oficial; el índice enriched añade resumen, temáticas, sectores y actividades inferidos.
- La muestra actual es pequeña y está contenida en el corpus local existente. Las consultas no tienen todavía una referencia de relevancia.
- Los datos de clasificación se añaden al índice del corpus al ejecutar la CLI; el visor puede abrirse en modo lectura antes de crear esas tablas.
- No se ha ejecutado inferencia ni el piloto de 40 ejecuciones durante el desarrollo.
