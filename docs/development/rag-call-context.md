# Contexto semántico de convocatoria en RAG

## Alcance

La versión `call-context-v1` identifica por separado fuente, identificador solicitado, topic, call superior, título, programa y aliases disponibles. Los valores ausentes permanecen vacíos; la identidad no se usa como evidencia de un campo. `call-applicability-v1` clasifica candidatos como específicos del topic, de otra convocatoria, generales o desconocidos. La identidad exacta documental complementa la búsqueda léxica, vectorial e híbrida. Los candidatos inequívocamente pertenecientes a otro topic se excluyen del bundle directo; los desconocidos y el contenido general se conservan con menor prioridad.

En tablas multi-topic se puede aislar la fila u objeto literal del topic objetivo sin cambiar el chunk almacenado. Se conservan el ID del chunk padre y la traza de clasificación. La selección registra ámbito, fundamento y decisión. El extractor y el verificador reciben el mismo contexto identificativo, separado de las evidencias documentales.

Las versiones nuevas de contexto, aplicabilidad y prompt distinguen estos bundles/resultados de los históricos. No se modificaron chunks, Docling, embeddings ni índices. Los bundles y extracciones nuevos deben guardarse en rutas nuevas bajo `reports/rag-call-context/`; no sobrescribir EXP-001 ni EXP-002.

## Smoke test de recuperación

Informe: [`SMOKE_REPORT.md`](../../reports/rag-call-context/SMOKE_REPORT.md). Se probaron cinco pares mediante FTS5/BM25; no se generaron embeddings ni se llamaron modelos. En `HORIZON-HLTH-2027-03-TOOL-08 / expected_grants`, la identidad encontró candidatos adicionales y la selección incluyó el extracto literal de la fila del topic objetivo. El smoke es funcional y acotado: no estima rendimiento agregado ni valida semánticamente todos los fragmentos. La clasificación conservadora dejó candidatos sin ámbito resuelto.

## Generar un bundle nuevo y extraer posteriormente

Desde la raíz del repositorio, crear primero el bundle en una ruta nueva:

```bash
.venv/bin/public-grants rag evidence \
  --directory corpus_exp001 \
  --source sedia --id HORIZON-HLTH-2027-03-TOOL-08 \
  --query 'expected number of grants projects expected to be funded número esperado de proyectos se prevé financiar' \
  --retriever lexical \
  --output reports/rag-call-context/bundles/HORIZON-HLTH-2027-03-TOOL-08-expected_grants.json
```

Después de comprobar la GPU efectiva conforme a la configuración local, ejecutar la extracción usando ese mismo bundle y una ruta de salida nueva:

```bash
.venv/bin/public-grants extract from-evidence \
  --input reports/rag-call-context/bundles/HORIZON-HLTH-2027-03-TOOL-08-expected_grants.json \
  --field expected_grants --provider ollama --model qwen3.5:9b \
  --output-directory reports/rag-call-context/extractions/expected_grants-qwen
```

La CLI permite también `--provider codex-cli` y los recuperadores `vector`/`hybrid` según sus opciones vigentes; las variantes vectoriales requieren el perfil disponible. Estos comandos de extracción son instrucciones de uso futuro y no se ejecutaron en esta tarea.
