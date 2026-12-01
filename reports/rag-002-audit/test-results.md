# Resultados de pruebas

## Suite existente

- Comando: `python3 -m pytest -q`
- Resultado: **234 passed, 9 skipped**, duración **10,67 s**, 0 fallos.
- Los 9 omitidos son integración opcional; no se ejecutaron llamadas reales.
- Sin advertencias relevantes reportadas.
- ` .venv/bin/python -m pytest -q` no inicia: `No module named pytest`; el intérprete de sistema tiene pytest 8.4.2 y ejecutó la suite.
- Cobertura de líneas: no ejecutada (no se instaló tooling).

## Casos RAG funcionales cubiertos por pruebas existentes

`tests/test_rag_catalog.py` y `tests/test_rag_chunking.py` cubren catálogo de captura, relaciones por ocurrencia, filtrado/no destrucción de otro scope, reconstrucción, hashes, deduplicación, IDs deterministas, agrupación por sección, solapamiento, tablas con encabezado marcado y división, variantes e idiomas SEDIA, fallback Markdown, corrupción/malformación, repetición e invalidación por configuración/hash. La inspección también valida FK/integridad en fixtures.

Faltan pruebas dirigidas para: BDNS con claves de negocio ambiguas en `_SKIP_KEYS`; Docling compartido asociado a variantes SEDIA de idiomas distintos; tabla sin ninguna celda header marcada donde la primera fila sí sea dato; tabla con celdas combinadas/multinivel; páginas SEDIA frente a páginas Docling tipadas; commit interrumpido/fallo inyectado; cambio de Markdown no utilizado probado en el servicio completo.

## Reconstrucción e idempotencia sobre copia del corpus

Preparación: copia completa de `corpus/` a `/tmp/tfm-rag-audit-corpus`; se conservó intacto el original. Comandos:

```sh
PYTHONPATH=src python3 -m public_grants.cli rag build --directory /tmp/tfm-rag-audit-corpus
PYTHONPATH=src .venv/bin/python -m public_grants.cli rag chunk --directory /tmp/tfm-rag-audit-corpus
PYTHONPATH=src .venv/bin/python -m public_grants.cli rag chunk --directory /tmp/tfm-rag-audit-corpus
```

Primera construcción: 33 documentos, 1.790 relaciones, 27 limitaciones; 10.684 chunks, 462.128 ocurrencias, 0 limitaciones de chunk. Segunda ejecución: `generated_documents=0`, `reused_documents=33`, mismos conteos, sin limitaciones nuevas (20,3 s).

Pruebas de solo lectura sobre bases originales:

```sql
PRAGMA integrity_check;
PRAGMA foreign_key_check;
SELECT count(*) FROM chunks;
```

Resultado en ambas bases: `integrity_check=ok`, `foreign_key_check` vacío. En el RAG original `chunks=0` y `chunk_occurrences=0` antes y después.

FTS5: en SQLite 3.50.2 se creó correctamente una tabla virtual FTS5 de prueba en `:memory:` y `sqlite_compileoption_used('ENABLE_FTS5')=1`.

## Casos reproducibles de hallazgos

1. **RAG-AUD-001:** crear JSON BDNS normalizado `{ "reference": "Real Decreto 1/2024", "identifier": "ID", "descripcion": "Texto" }`; invocar `StructuredDocumentReader.read()`. La referencia e identifier no aparecen en los bloques por `_SKIP_KEYS`.
2. **RAG-AUD-002:** ejecutar métricas sobre copia y consultar `chunks`/`chunk_occurrences` para ID `5e2a52c481188ae94fa7e3075e8fc2915c5521ffffecfe2d8aa44800c8e503c2`. El mismo chunk PDF aparece en varias ocurrencias de idioma; el JSON de ocurrencia usa `page` de SEDIA, mientras `chunks.page_start` proviene de Docling.
3. **RAG-AUD-003:** llamar `_table_text` con una fila única de `TableCell(column_header=False)`. La salida asigna esa fila a headers y deja `table_rows=[]`, perdiendo el dato en la ruta estructurada. Función en `src/public_grants/rag/chunking.py`.

Pruebas sintéticas anteriores son reproducciones de código, no métricas del corpus; el hallazgo de tabla y ocurrencias incluye además muestra del corpus real en `samples.md`.
