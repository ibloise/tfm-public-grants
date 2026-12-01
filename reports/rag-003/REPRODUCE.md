# Reproducción de RAG-003

Ejecutar desde la raíz del repositorio. Requiere Python 3.13, dependencias del proyecto y extras documentales para los documentos Docling. El entorno de esta ejecución tenía Docling 2.154 y pytest 8.4.2 (pytest se tomó del entorno de usuario porque no estaba instalado en `.venv`). SQLite debe incluir FTS5.

## Preparación segura

Trabajar sobre una copia de corpus; no apuntar scripts de rebuild a la fuente original:

```sh
cp -a corpus /tmp/tfm-rag003-corpus
```

En este proyecto se usó `/tmp/tfm-rag003-corpus`. Si la copia contiene previamente un catálogo RAG, el servicio sincroniza sus derivados; no cambia objetos originales.

## Reconstrucción

```sh
PYTHONPATH=src .venv/bin/python -m public_grants.cli rag build --directory /tmp/tfm-rag003-corpus
PYTHONPATH=src .venv/bin/python -m public_grants.cli rag chunk --directory /tmp/tfm-rag003-corpus
PYTHONPATH=src .venv/bin/python -m public_grants.cli rag index-lexical --directory /tmp/tfm-rag003-corpus
PYTHONPATH=src .venv/bin/python -m public_grants.cli rag status --directory /tmp/tfm-rag003-corpus
```

Solo FTS puede reconstruirse con `rag index-lexical --rebuild`; no regenerar chunking salvo que cambie el fingerprint del chunker.

## Consultas

```sh
PYTHONPATH=src .venv/bin/python -m public_grants.cli rag search \
  --directory /tmp/tfm-rag003-corpus --source bdns --id 945390 \
  --query 'beneficiarios importe máximo subvención' --top-k 10
PYTHONPATH=src .venv/bin/python -m public_grants.cli rag search \
  --directory /tmp/tfm-rag003-corpus --source sedia \
  --id HORIZON-CL6-2027-02-FARM2FORK-03 \
  --query 'eligible applicants funding conditions' --top-k 10
```

## Pruebas

```sh
PYTHONPATH=src .venv/bin/python -m pytest -q tests/test_rag_catalog.py tests/test_rag_chunking.py tests/test_rag_retrieval.py
```

Para reproducir el comando completo de suite y su entorno, véase `test-results.md`.

## Artefactos cuantitativos

```sh
PYTHONPATH=src .venv/bin/python reports/rag-003/scripts/metrics.py /tmp/tfm-rag003-corpus > reports/rag-003/metrics.json
PYTHONPATH=src .venv/bin/python reports/rag-003/scripts/search_corpus.py /tmp/tfm-rag003-corpus > reports/rag-003/search-examples.json
```

Ejecutar secuencialmente: ambos scripts consultan/reconstruyen la misma base, y no deben solaparse. El primer script repite chunking, reconstruye FTS, mide sincronización repetida, latencias y planes. La primera llamada por caso se reporta aparte y las siete siguientes se resumen por mediana/máximo. Resultados dependen del hardware, caché del SO y versión SQLite.
