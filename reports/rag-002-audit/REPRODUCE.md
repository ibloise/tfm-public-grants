# Reproducir la auditoría

## Requisitos observados

- Python 3.13 (auditado con 3.13.5).
- Dependencias del proyecto (`httpx`) y extra de documentos `docling>=2,<3`; se usó Docling 2.154.0 y docling_core instalado en `.venv`.
- pytest 8.4.2 (en el Python del sistema de la sesión de auditoría).
- SQLite con FTS5 (auditado con 3.50.2).
- Espacio temporal suficiente: corpus `./corpus` ocupa 102 MiB.

No se necesitan red, adquisición, LLM ni dependencias nuevas. Los comandos no ejecutan integración externa.

## Suite

```sh
python3 -m pytest -q
```

Para correr pruebas Docling en fixtures, el entorno debe incluir extra `[documents]`. En esta auditoría se ejecutó el pytest del sistema; el venv tenía Docling pero no pytest.

## Métricas/reconstrucción

Desde la raíz del repositorio:

```sh
python3 -c "import shutil; shutil.copytree('corpus', '/tmp/tfm-rag-audit-corpus', dirs_exist_ok=True)"
PYTHONPATH=src python3 -m public_grants.cli rag build --directory /tmp/tfm-rag-audit-corpus
PYTHONPATH=src .venv/bin/python -m public_grants.cli rag chunk --directory /tmp/tfm-rag-audit-corpus
python3 reports/rag-002-audit/scripts/metrics.py /tmp/tfm-rag-audit-corpus > reports/rag-002-audit/metrics.json
```

La copia temporal se escribe de nuevo si ya existe: para una reproducción estricta, use un directorio temporal nuevo o quite de forma manual solo la copia temporal tras verificar la ruta. Nunca apunte `rag build`/`rag chunk` a `./corpus` si quiere preservar el estado local.

Para validar repetición en la copia:

```sh
PYTHONPATH=src .venv/bin/python -m public_grants.cli rag chunk --directory /tmp/tfm-rag-audit-corpus
```

## Métricas y denominadores

`scripts/metrics.py` abre ambas bases en modo SQLite `mode=ro`. Las tablas de corpus cuentan estado original; `chunks` y `occurrences` cuentan la generación completa en la copia. Percentiles usan interpolación lineal sobre observaciones ordenadas; desviación es poblacional. El estimador es el del código `unicode-word-punctuation-v1`; no representa tokens de modelo.

El número de chunks por fuente se calcula por `COUNT(DISTINCT chunk_id)` después de join con ocurrencias; un chunk compartido puede contarse para cada fuente. El número de ocurrencias es el conteo literal de filas `chunk_occurrences`. El idioma de occurrence procede de la fuente y no es detección automática del chunk.

## Inspección de procedencia

Ejemplo SQL en la copia:

```sql
SELECT c.chunk_id,c.text,c.context_text,c.page_start,c.page_end,
       c.locator_json,o.source,o.source_id,o.capture_id,o.language,o.provenance_json
FROM chunks c JOIN chunk_occurrences o USING(chunk_id)
WHERE c.chunk_id='5e2a52c481188ae94fa7e3075e8fc2915c5521ffffecfe2d8aa44800c8e503c2';
```

Encontrar tablas Docling:

```sql
SELECT c.chunk_id,d.path,c.locator_json,c.page_start,c.text
FROM chunks c JOIN indexed_documents d ON d.document_id=c.indexed_document_id
WHERE c.block_type='table' AND d.representation_type='docling_json';
```

## Estado de origen

El informe se obtuvo sobre commit `554a94f349fb89d5cbb5126c17dd5bf5c1f42707`. Los artefactos `.zip`, `corpus.zip`, pilotos JSON estaban untracked y no se alteraron. El catálogo RAG real tenía cero chunks en el momento de la inspección; todas las cantidades de chunks de este informe vienen de la copia generada.
