# Informe de implementación RAG-003

## 1. Resumen ejecutivo

Se implementó recuperación léxica SQLite FTS5 con BM25 en el índice RAG, el contrato común de recuperación, filtrado relacional previo al límite y recuperación por lotes de procedencia. Se corrigieron los tres hallazgos P1 de la auditoría RAG-002: exclusiones BDNS demasiado genéricas, confusión entre idioma/página de variante SEDIA y documento, y heurística que promovía la primera fila de tablas sin cabecera explícita. También se conservan notas al pie y se registran limitaciones de estructura tabular y chunks sobre el objetivo de tamaño.

La suite completa finalizó con 246 pruebas superadas y 7 omitidas (pruebas de integración separadas). La copia aislada del corpus contiene 33 documentos indexados, 11.107 chunks, 500.409 ocurrencias y una entrada FTS por chunk. El catálogo y el índice léxico pasan integridad y están sincronizados. Las consultas exploratorias funcionan sobre BDNS y SEDIA; no constituyen una medición formal de relevancia.

**Recomendación: CONDITIONAL GO para RAG-004.** No se detectó bloqueo de arquitectura o integridad para iniciar el siguiente prototipo vectorial. Antes de comparar recuperadores experimentalmente deben fijarse manifiestos reproducibles y un conjunto de consultas/evidencias anotadas. La procedencia relacional tiene coste material de almacenamiento, y las consultas globales aún se han medido solo sobre este corpus pequeño.

## 2. Estado inicial y metodología

Se auditó el checkout que partía de `4e432883d969e8cb13d3ccf6fc1ec0d06711d1d2`. Las operaciones reales se ejecutaron sobre `/tmp/tfm-rag003-corpus`, copia del corpus disponible; la carpeta original `corpus/` no se usó para reconstrucción ni indexación. Se revisó el código, se añadieron pruebas unitarias y de regresión, se ejecutó pytest con las dependencias de `.venv` y pytest del usuario, y se hicieron consultas y benchmarks repetibles. No se hicieron adquisiciones, llamadas a LLM, ni pruebas de integración de red.

Los detalles estructurados se encuentran en `metrics.json`, `search-examples.json`, `test-results.md` y `REPRODUCE.md`. Las consultas son exploratorias; no hay gold standard suficiente para estimar recall, precisión, MRR o nDCG.

## 3. Correcciones de auditoría

1. **RAG-AUD-001 (BDNS):** el lector conserva claves de dominio ambiguas como `reference`, `identifier`, `language` y `original`; la exclusión técnica depende de fuente y ruta. Se mantiene la exclusión de campos de ejecución/manifiestos técnicos en ubicaciones explícitas. Se incrementó `CHUNKER_VERSION` a `structural-v2`.
2. **RAG-AUD-002 (SEDIA):** `document_language` queda desconocido salvo evidencia documental fiable. Idioma de variante, página y posición de resultado API se preservan como `variant_language`, `result_page`, `result_position`. El localizador Docling y sus páginas siguen siendo datos del documento. No se migró la BD de adquisición.
3. **RAG-AUD-003 (tablas):** solo banderas estructurales explícitas de Docling definen cabeceras. Sin ellas se conservan todas las filas, incluida la primera, y se registra `table_header_structure_unknown`. Se exponen filas, página y limitaciones disponibles; no se infiere estructura de celdas fusionadas.
4. **RAG-AUD-006:** el chunker registra `chunk_exceeds_max_tokens` con chunk, tamaño estimado, máximo y motivo cuando excede el objetivo. La unidad tabular indivisible no se divide de manera destructiva.
5. **Notas al pie:** se conservan como bloques `footnote` trazables.

No se implementaron snapshots experimentales complejos (RAG-AUD-004). RAG-AUD-005 no requería cambios.

## 4. Decisiones arquitectónicas

`RetrievalScope`, `RetrievalQuery`, `RetrievalHit`, `RetrievalResult` y `Retriever` viven en `public_grants.rag.retrieval`. El contrato permite filtros por fuente, pares fuente/convocatoria, captura, documento de catálogo o corpus, representación, bloque, idioma documental e idioma de variante. Valores alternativos dentro de un filtro se combinan con OR; filtros entre dimensiones, con AND. Los predicados relacionales se verifican sobre una sola ocurrencia correlacionada.

Una captura no materializada en el catálogo RAG produce error explícito aunque exista en la base de adquisición. El ámbito predeterminado es el estado de capturas materializado actualmente. No se altera la selección de capturas al buscar.

## 5. Persistencia e índice FTS5

FTS5 autónomo se guarda en `rag/rag.sqlite3`; `lexical_entries` enlaza de forma uno-a-uno `chunk_id`, `rowid` y fingerprint de texto/contexto. La tabla canónica `chunks` sigue siendo fuente de verdad. Solo se indexan texto y contexto estructural. No se indexan IDs administrativos, hashes, URLs ni ocurrencias.

Tokenizer: `unicode61 remove_diacritics 2`. No hay stemming inglés, stopwords, lematización ni expansión. El modo estándar escapa cada término mediante comillas y forma alternativas OR; `--raw-match` habilita expresamente la sintaxis MATCH avanzada. BM25 nativo usa pesos configurables iniciales texto=1, contexto=0,5. Valores bajos son mejores; orden ascendente y desempate por `chunk_id`. Las estadísticas BM25 son globales al FTS, incluso con filtros de convocatoria.

La configuración del índice posee fingerprint. Una generación incrementada por triggers sobre `chunks` permite detectar altas, modificaciones y eliminaciones. El cambio de ocurrencias no reindexa texto; el filtrado relacional refleja la ocurrencia actual inmediatamente. `rag status` distingue un índice vacío vigente de uno no creado y da conteos pendientes/obsoletos. La búsqueda no sincroniza implícitamente y rechaza el índice obsoleto. `--rebuild` reconstruye FTS sin regenerar catálogo, originales o chunks.

## 6. Evaluación del corpus real

Sobre la copia se regeneró catálogo y chunking con versiones `rag-catalog-v2` y `structural-v2`, y luego se construyó FTS. Resultado: 33 documentos indexados; 1.790 relaciones de catálogo; 11.107 chunks; 500.409 ocurrencias; 582 limitaciones de chunks (250 `table_complex_structure`, 332 `table_header_structure_unknown`); 11.107 entradas FTS únicas. No hubo chunks por encima de 800 tokens estimados en esta ejecución. `PRAGMA foreign_key_check` devolvió cero filas. El chequeo FTS5 específico y SQLite `integrity_check` se verificaron como correctos.

La auditoría RAG-002 reportó 10.684 chunks y 462.128 ocurrencias. El aumento de 423 chunks y 38.281 ocurrencias es legítimo: se conserva la primera fila de tablas sin cabecera explícita y contenido de notas al pie, junto con ocurrencias compactas adicionales. Las limitaciones tabulares ahora son visibles, no una afirmación de que la estructura compleja esté resuelta.

La base RAG temporal ocupa aproximadamente 410 MB al medir el archivo en esta corrida. La cifra incluye tablas de chunks, 500 mil ocurrencias e índices relacionales, además de FTS; no representa el coste exclusivo del índice léxico. El reporte de métricas contiene tamaño/páginas y planes de consulta.

## 7. Consultas y rendimiento

`search-examples.json` conserva 15 ejemplos reproducibles españoles e ingleses, globales y acotados, incluyendo BDNS 945390 y SEDIA `HORIZON-CL6-2027-02-FARM2FORK-03`. Los hits muestran BM25, texto, contexto y ocurrencias compatibles. En el caso SEDIA, la variante puede indicar `ga` mientras el documento externo carece de idioma acreditado; no se representa `ga` como idioma del PDF.

En la corrida registrada, las medianas de siete repeticiones posteriores fueron ~49 ms global, ~36 ms BDNS acotado y ~49–52 ms SEDIA acotado. `rag chunk` repetido reutilizó los 33 documentos y tomó ~13,7 s; rebuild FTS ~0,49 s y sincronización sin cambios ~0,09 s. Son mediciones locales sobre seis convocatorias, sin umbrales de aceptación ni extrapolación. `EXPLAIN QUERY PLAN` muestra FTS virtual, búsquedas por claves y uso de `idx_chunk_occurrences_chunk_scope` para `EXISTS`; el orden BM25 usa B-tree temporal.

La consulta filtra ámbito antes de aplicar `LIMIT`; no se unen todas las ocurrencias al conjunto candidato. Un hit sigue siendo un chunk único y su puntuación no depende de la cardinalidad de ocurrencias.

## 8. Pruebas

Resultado final: **246 passed, 7 skipped**. Las 7 omitidas son pruebas de integración que requieren acceso externo y no se ejecutaron de acuerdo con las instrucciones del proyecto. Las pruebas nuevas cubren campos BDNS ambiguos, tablas con/sin cabecera y primera fila económica, notas al pie, idioma y página SEDIA, límites, consulta FTS, ranking, filtros correlacionados, cardinalidad, sincronización, obsolescencia, reconstrucción y CLI. Véase `test-results.md` para comandos y limitaciones.

## 9. Archivos y migraciones

Se modificaron `chunking.py`, `corpus.py`, `index.py`, CLI y exports del paquete RAG; se añadieron `retrieval.py` y `tests/test_rag_retrieval.py`. Las tablas léxicas son derivadas y se crean en la base RAG al indexar. No se cambió el esquema de adquisición ni se añadió migración sobre esa base. Los metadatos de catálogo/chunker fuerzan una nueva sincronización antes de indexar con código actualizado.

## 10. Limitaciones y pendientes

- El corpus real es pequeño y está desequilibrado hacia relaciones SEDIA; no permite afirmar escalabilidad general.
- Hay 582 limitaciones de estructura tabular, informadas y no resueltas semánticamente.
- La recuperación exploratoria no mide calidad contra anotaciones.
- BM25 global usa estadísticas de todo el corpus.
- No se detecta idioma automáticamente; `document_language` puede ser nulo.
- Configurar o comparar experimentos formales requiere conservar un manifiesto de hashes, capturas, versiones y parámetros.
- El coste en disco de ocurrencias e índices es considerable para un prototipo local.

## 11. Preparación para RAG-004 y aceptación

Los chunks tienen identidad estable para el mismo contenido/configuración; el ámbito y contrato de resultados son reutilizables; embeddings pueden asociarse a `chunk_id` sin multiplicar por ocurrencias. RAG-004 puede iniciar en una rama de desarrollo manteniendo la separación del recuperador léxico. La comparación formal debería esperar a un manifiesto mínimo reproducible y un pequeño gold set de consultas/evidencias.

| Criterio | Resultado | Evidencia | Bloqueante |
|---|---|---|---|
| Hallazgos P1 | Corregidos | Regresiones específicas; suite verde | No |
| Integridad canónica y FTS | Correcta | FK check 0; FTS integrity-check; 1 entrada/chunk | No |
| Idempotencia | Verificada | Chunk reuse 33/33; sync léxica sin cambios | No |
| Invalidación | Verificada en fixtures | Altas/cambios/bajas stale; cambios de ocurrencias no reindexan | No |
| Procedencia y ámbito | Verificados en fixtures y ejemplos | `EXISTS` correlacionado, página e idioma diferenciados | No |
| Pérdidas silenciosas relevantes | Mitigadas | BDNS conserva claves ambiguas; footnotes y filas retenidas | No |
| Calidad estructural | Aceptable con limitaciones explícitas | 582 limitaciones tabulares visibles | No |
| Tablas | Parcial | Encabezado explícito conservado; incertidumbre sin cabecera registrada | No |
| Reproducibilidad experimental | Parcial | Versiones/fingerprints presentes; falta manifiesto de corrida | Requisito previo a comparación formal |
| Indexación léxica | Lista | FTS5 disponible; filtros antes de top-k; rendimiento medido | No |

**Decisión: CONDITIONAL GO para RAG-004.** Condición: incorporar antes de evaluación comparativa formal un manifiesto de experimento y un conjunto pequeño de consultas/evidencias anotadas. No se identifica una corrección bloqueante para comenzar el prototipo vectorial.
