# Resultados de pruebas RAG-003

## Suite completa

Comando ejecutado desde la raíz:

```sh
PYTHONPATH=/home/ibloise/Programming/TFM/tfm-public-grants/.venv/lib/python3.13/site-packages:/home/ibloise/.local/lib/python3.13/site-packages:/home/ibloise/Programming/TFM/tfm-public-grants/src python3 -m pytest -q
```

Resultado: **246 passed, 7 skipped in 11.22s**. Las 7 omitidas son pruebas de integración externa; no se ejecutaron porque el proyecto prohíbe integración real sin encargo. No hubo fallos ni advertencias de pytest relevantes.

## Casos añadidos o ampliados

- BDNS: claves ambiguas de dominio conservadas, metadatos técnicos excluidos, listas, booleanos y números serializados.
- SEDIA: idioma de variante y página/posición del resultado separados de idioma/página documental; no hereda idioma como atributo verificado del documento.
- Tablas: fila económica inicial no promovida a encabezado sin marcas explícitas; todas las filas presentes; incertidumbre y exceso registrados.
- Docling: notas al pie se conservan con tipo estructural.
- Recuperación: consultas vacías/ inválidas, comillas y operadores, normalización de diacríticos, modo raw, top-k inválido, score BM25 y orden reproducible.
- Ámbito: filtros relacionales en una misma ocurrencia, filtrado antes de top-k, convocatoria contextualizada por fuente, captura no materializada con error, idioma de variante distinto del documento.
- Cardinalidad: un registro FTS por chunk aunque tenga 125 ocurrencias; procedencia limitada indica recuento y truncamiento.
- Ciclo de vida: sync/rebuild idempotentes, modificación y borrado marcan índice stale, cambio de ocurrencias no multiplica entrada FTS.
- CLI: indexación, salida JSON de búsqueda y validación de ámbito.

## Comprobaciones del corpus aislado

- Catálogo y chunking sobre `/tmp/tfm-rag003-corpus`, no sobre el corpus original.
- 33 documentos, 11.107 chunks, 500.409 ocurrencias; 582 limitaciones registradas.
- Entradas FTS: 11.107; pendientes, stale y mismatched: cero.
- `PRAGMA foreign_key_check`: sin violaciones.
- `INSERT INTO lexical_fts(lexical_fts) VALUES('integrity-check')`: correcto.
- `PRAGMA integrity_check`: `ok` después de terminar las operaciones de indexación concurrentes iniciales.
- Búsqueda exploratoria: 15 casos en `search-examples.json`.
- `EXPLAIN QUERY PLAN`: FTS5 virtual y `idx_chunk_occurrences_chunk_scope` para los predicados relacionales.

No se ejecutaron benchmarks concurrentemente sobre el mismo SQLite durante la medición final. Las cifras de `metrics.json` reflejan reconstrucción y benchmarks secuenciales.
