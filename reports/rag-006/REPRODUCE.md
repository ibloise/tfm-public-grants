# RAG-006 — reproducción y reanudación

## Ambiente

- Suite local: `.venv/bin/python -m pytest -q -rs`.
- Ollama local disponible; en esta exploración no se descargó ningún modelo.
- Modelo: `qwen3.5:9b`, Q4_K_M, 9B, digest
  `56671c2ab9385f9cfcb404638e32cd62d88e3501d44822208363c010179a3c90`.
- Las nueve ejecuciones históricas fueron CPU; la continuación ejecutó cuatro
  tareas (cinco llamadas al proveedor) en GPU. `ollama ps` confirmó `100% GPU`,
  contexto efectivo 4.096.
- No se debe asumir utilizable el contexto anunciado de 262.144. El adaptador
  ahora exige que el modelo ya esté activo en GPU antes de inferir.

## Corpus

La base RAG del checkout estaba vacía de chunks/embeddings. El smoke preparó una
copia no persistente de trabajo en `/tmp/rag006-corpus`; no se tocó `corpus/`.
Al cerrar, se obtuvo FTS vigente para 11.107 chunks. No se generaron embeddings.

## Comandos representativos

Preparación aislada y dry-run SEDIA:

```sh
cp -a corpus /tmp/rag006-corpus
.venv/bin/python -m public_grants.cli rag build --directory /tmp/rag006-corpus
.venv/bin/python -m public_grants.cli rag chunk --directory /tmp/rag006-corpus
.venv/bin/python -m public_grants.cli rag index-lexical --directory /tmp/rag006-corpus
.venv/bin/python -m public_grants.cli extract run \
  --directory /tmp/rag006-corpus --source sedia \
  --id HORIZON-CL6-2027-02-FARM2FORK-03 \
  --field total_budget --field max_grant --strategy grouped \
  --retriever lexical --dry-run --model qwen3.5:9b \
  --evidence-token-budget 1600 --max-evidence 6
```

Preparar y verificar el modelo en GPU. La inferencia del CLI aborta si `/api/ps`
no confirma que el modelo está cargado en GPU:

```sh
ollama run qwen3.5:9b 'Responde únicamente: GPU_OK'
ollama ps
```

Para repetir inferencia sobre el mismo contexto (comparación de estrategias):

```sh
.venv/bin/python -m public_grants.cli extract from-evidence \
  --input reports/rag-006/runs/run-969e7e27b523440fb22fb53385ec6f80/evidence-bundle-01.json \
  --field total_budget --field max_grant --strategy grouped \
  --provider ollama --model qwen3.5:9b \
  --context-window 4096 --max-tokens 768 \
  --output-directory reports/rag-006/runs

.venv/bin/python -m public_grants.cli extract from-evidence \
  --input reports/rag-006/runs/run-969e7e27b523440fb22fb53385ec6f80/evidence-bundle-01.json \
  --field total_budget --field max_grant --strategy fieldwise \
  --provider ollama --model qwen3.5:9b \
  --context-window 4096 --max-tokens 768 \
  --output-directory reports/rag-006/runs
```

No reejecutar automáticamente: cada ejecución añade artefactos inmutables y
puede producir una respuesta diferente. Los bundles históricos fijan evidencia
pero no se declaran vigentes por el hecho de ser cargados.

## Artefactos observados

Las ejecuciones completas están en `runs/<run_id>/`. Un ejemplo válido es
`run-969e7e27b523440fb22fb53385ec6f80`: extracción de `total_budget` BDNS con
Decimal textual `1817944.00`, moneda EUR y cita `E003`. Ejemplos con incidencias:
`run-aadd4627dfdb41a2be1f150f0ee48ec3` (truncamiento) y
`run-4ada33d2249248f98cba6872bb503361` (citas/estados inconsistentes).
