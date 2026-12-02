# RAG-006 — comprobaciones hasta la interrupción

## Pruebas ejecutadas

Entorno: `.venv` del proyecto (Python 3.13, HTTPX y Pydantic instalados).

```sh
.venv/bin/python -m pytest -q tests/test_extraction.py -rs
```

Resultado observado antes de detener el trabajo: **11 passed, 0 failed**.
Incluye catálogo, formas JSON Schema por campo, estados y validación de citas,
Decimal/moneda, límites, prompts con texto de inyección artificial, persistencia,
respuestas parciales, errores del proveedor, truncamiento y adapter Ollama
mockeado. No requiere Ollama, GPU ni red.

## Suite completa pendiente

No se ejecutó todavía después de los cambios RAG-006:

```sh
.venv/bin/python -m pytest -q -rs
```

Referencia previa (RAG-005, antes de estos cambios): 304 passed, 7 skipped.
Integraciones HTTP externas pueden seguir omitidas; deben anotarse sus motivos
al completar la suite.

## Smoke del corpus

Se trabajó sobre una copia aislada:

```sh
cp -a corpus /tmp/rag006-corpus
.venv/bin/python -m public_grants.cli rag build --directory /tmp/rag006-corpus
.venv/bin/python -m public_grants.cli rag chunk --directory /tmp/rag006-corpus
.venv/bin/python -m public_grants.cli rag index-lexical --directory /tmp/rag006-corpus
.venv/bin/python -m public_grants.cli rag status --directory /tmp/rag006-corpus
```

Estado final de la copia: 33 documentos, 1.790 relaciones, 11.107 chunks,
500.409 ocurrencias y FTS5 sincronizado. Se verificó `extract run --dry-run`
para SEDIA FARM2FORK-03 con 30 candidatos, seis evidencias y presupuesto de
1.600 tokens estimados. El checkout original no fue modificado; no había perfil
vectorial RAG vigente para las corridas realizadas.

## Inferencia local

Modelo local `qwen3.5:9b`, Ollama 0.40.17. Las llamadas completas usaron
`num_gpu=0`, contexto 8.192; `ollama ps` confirmó 100% CPU. Nueve ejecuciones
completaron y se persistieron; sus resultados, respuestas originales, tokens,
latencias y fallos se resumen en `metrics.json`. Una décima llamada agrupada fue
interrumpida con Ctrl-C por el usuario antes de crear artefacto final.

La respuesta truncada, errores de tipo/formato y citas ausentes se mantienen en
los artefactos históricos; no se repararon retroactivamente. La extracción
BDNS v2 que produjo `1817944.00 EUR` y cita E003 pasó validación determinista.
