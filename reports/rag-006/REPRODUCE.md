# RAG-006 — reproducción y reanudación

## Ambiente

- Suite local: `.venv/bin/python -m pytest -q -rs`.
- Ollama local disponible; en esta exploración no se descargó ningún modelo.
- Modelo inspeccionado: `qwen3.5:9b`, Q4_K_M, 9B, contexto anunciado 262.144.
- Las ejecuciones documentadas solicitaron contexto 8.192 y salida 512–1.024.
- La ejecución realizada fue CPU (`--num-gpu 0`); para continuar hay que
  autorizar/configurar GPU y comprobar `ollama ps` y memoria efectiva antes de
  nuevas corridas. No reutilizar el contexto teórico anunciado sin verificarlo.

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

Tras autorizar el acceso GPU en el host, ejecutar una extracción real retirando
`--dry-run` y dejando `--num-gpu` sin especificar para que Ollama seleccione el
dispositivo. Verificar dispositivo con `ollama ps`.
Durante esta exploración se forzó CPU mediante `--num-gpu 0`; esa opción no se
debe conservar para la corrida GPU.

Para repetir inferencia sobre el mismo contexto (comparación de estrategias):

```sh
.venv/bin/python -m public_grants.cli extract from-evidence \
  --input <run-dir>/evidence-bundle-01.json \
  --field max_grant --strategy fieldwise \
  --provider ollama --model qwen3.5:9b \
  --context-window 8192 --max-tokens 512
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
