# RAG-004: embeddings y recuperación vectorial

## 1. Resumen ejecutivo

RAG-004 añade embeddings documentales locales por perfil y un recuperador vectorial exacto integrado con el contrato de RAG-003. La implementación ya estaba presente al reanudar esta sesión; se revisó y validó sin rehacerla. La suite unitaria pasa: 262 pruebas y 7 integraciones omitidas.

La evaluación se hizo sobre una copia aislada del corpus piloto. El almacén RAG del checkout estaba en `rag-catalog-v1` y no tenía chunks; el corpus original no se modificó. `intfloat/multilingual-e5-small`, revisión inmutable `d2648e288f5fe1641aeab663a7fa6d1f0d1daff2`, produjo **11.107/11.107 embeddings** (384 dimensiones, CPU, cero errores). Un segundo sync reutilizó los 11.107 vectores sin inferencia documental.

**Recomendación: CONDITIONAL GO para RAG-005.** La base técnica, las pruebas y la evaluación reproducible están listas. La calidad semántica todavía no tiene un gold standard formal; el solapamiento con BM25 no mide relevancia.

## 2. Estado inicial y método

El checkout estaba en el commit `cb8e5a6bf7f8a0b0462a95a245c9d78f7625fd65`, base de RAG-003. El trabajo no confirmado contenía las correcciones transversales, `EmbeddingProvider`, Sentence Transformers, proveedor determinista, perfiles, persistencia independiente, generación incremental, CLI, `VectorRetriever`, pruebas y documentación de diseño. Se mantuvieron esos cambios y se completó el trabajo experimental/documental pendiente.

Se revisaron `reports/rag-002-audit/REPORT.md`, `findings.json`, `reports/rag-003/REPORT.md`, `metrics.json` y `test-results.md`. La reconstrucción del piloto, el índice lexical y los embeddings se hicieron en `/tmp/tfm-rag004-corpus`, copia local. No se realizaron adquisiciones ni integraciones de red contra las APIs del proyecto.

## 3. Correcciones de RAG-003

Las cinco actuaciones están incorporadas en el código existente:

1. Los hits y filtros por representación usan la representación efectiva del chunk, incluido fallback Markdown.
2. El estado de pipeline diferencia catálogo, chunking, ocurrencias e índices; los cambios relacionales no obligan a regenerar vectores.
3. La recuperación ordinaria usa comprobaciones rápidas de generación y configuración; el estado exhaustivo queda para diagnóstico.
4. `RetrievalServices` comparte ámbito, predicados relacionales, ocurrencias e hidratación sin materializar todos los IDs para FTS.
5. Se eliminó la prueba duplicada y se revisaron las pruebas del módulo.

La suite completa pasó y conservó las pruebas de comportamiento léxico. El desglose de criterios y casos está en `test-results.md` y en `tests/test_rag_retrieval.py`.

## 4. Arquitectura y perfiles

`EmbeddingProvider` diferencia `embed_documents`, `embed_queries`, `describe` y conteo real de tokens. `SentenceTransformerProvider` encapsula Sentence Transformers, fija `trust_remote_code=False`, carga localmente por defecto y solo permite red mediante opción explícita. El proveedor determinista permite resultados conocidos y fallos sin dependencias de inferencia en la suite habitual.

El perfil identifica modelo, revisión efectiva, dimensiones y configuración semántica. Dispositivo y tamaño de lote quedan como parámetros operativos y no invalidan vectores. La corrida real usa `intfloat/multilingual-e5-small`, revisión inmutable `d2648e288f5fe1641aeab663a7fa6d1f0d1daff2`, prefijos `passage: ` y `query: `, dimensión 384 y Float32 normalizado. La primera resolución usó el alias `d2648e2`, que resolvió a ese hash; la reanudación fijó el hash completo. La ficha oficial confirma dimensión 384, contexto de 512 tokens y el uso de los dos prefijos para retrieval; el perfil cargado expuso el mismo límite efectivo ([model card oficial](https://huggingface.co/intfloat/multilingual-e5-small)).

El modelo se carga una vez por proceso. El entorno de evaluación detectó CPU disponible y CUDA no disponible; no se modificaron drivers ni configuración del sistema. Las versiones de Python y dependencias se conservan en el manifiesto.

## 5. Inputs, longitud y persistencia

La política `chunk-context-v1` concatena contexto estructural solo cuando existe, salto de línea y texto canónico. No incorpora IDs, URLs ni ocurrencias. El fingerprint combina la configuración semántica, la política y el input efectivo.

El tokenizer del modelo mide prefijos, contexto y tokens especiales. `window_mean` divide sin solapamiento, conserva un vector final por chunk y promedia las ventanas antes de normalizar L2. No cambia chunks canónicos ni trunca silenciosamente. Para este modelo, el límite efectivo es 512 tokens.

`rag/embeddings.sqlite3` se mantiene separado de `rag.sqlite3`; los vectores se guardan como Float32 little-endian en BLOB. El perfil permite reanudación por lotes, reutiliza fingerprints válidos y mantiene una tabla por `(profile_id, chunk_id)`. La comprobación de recuperación valida vigencia y rechaza perfiles parciales u obsoletos por defecto.

## 6. Recuperación vectorial y CLI

`VectorRetriever` calcula coseno exacto en NumPy después de filtrar candidatos por ámbito en SQL y antes de seleccionar `top_k`. El orden es similitud descendente y `chunk_id` ascendente para desempates. Las ocurrencias se cargan después del ranking y no duplican hits ni afectan puntuaciones. La búsqueda funciona sin índice FTS actualizado; BM25 sigue siendo independiente y predeterminado.

La CLI incorpora `rag embed`, `rag profiles`, `rag embedding-status` y `rag search --retriever vector`. Las consultas no generan embeddings documentales implícitamente. El perfil, revisión, número de candidatos, cobertura y tiempos por etapa se devuelven en JSON.

## 7. Pruebas y evaluación real

La suite estándar ejecutada con dependencias Docling fue **262 passed, 7 skipped**. Los siete skips son integraciones HTTP reales que requieren `TFM_INTEGRATION=1` y no se ejecutaron. No hay tests que requieran descargar modelos.

La copia piloto reconstruyó 33 documentos, 1.790 relaciones, 11.107 chunks y 500.409 ocurrencias; FTS contiene una fila por chunk y quedó sincronizado. Se registran 582 limitaciones estructurales del chunker, principalmente tablas complejas o sin encabezado explícito. `PRAGMA integrity_check` dio `ok` en ambas bases, FK check dio cero filas y la comprobación específica FTS5 fue correcta. Los conteos coinciden con RAG-003.

La evaluación real compara **27 consultas** con ámbitos compartidos entre BM25 y vectorial. Incluye las 15 consultas exploratorias heredadas y casos de paráfrasis, español/inglés, elegibilidad, importes, duración, países, consorcios, excepciones, plazos y referencias normativas. La mediana de Jaccard top-5 entre los rankings fue **0,111** (rango observado 0–0,667); es solapamiento descriptivo y no una métrica de relevancia. Cada método aporta resultados distintos, sin gold standard que permita decir cuál acierta más. Los ejemplos completos y localizadores están en `search-examples.json`; la comparación está en `lexical-vector-comparison.json`.

## 8. Rendimiento y recursos

El segundo proceso de generación reutilizó 1.504 embeddings que había guardado un primer intento interrumpido y generó los 9.603 pendientes. El manifiesto de esa corrida mide 806,4 s desde inicio de build: 802,5 s de inferencia, 3,34 s de preparación, 0,12 s de persistencia y 5,07 s de carga; el throughput de esa porción fue 11,91 chunks/s y 2.031 tokens/s. Un primer proceso se interrumpió después de persistir 1.504 filas; la corrida reanudada terminó con cobertura completa. La duración del manifiesto no incluye el tiempo del intento interrumpido.

Longitud de inputs: mediana 61 tokens; media 147,4; p95 606,7; máximo 1.578. La longitud máxima efectiva fue 512. La política de ventanas produjo una mediana de una ventana, media 1,083, p95 de dos y máximo de cuatro; **cero inputs truncados**. Las ventanas agregadas se mantienen como un único vector por chunk.

El equipo expuso un Intel Core i7-9700F a 3,00 GHz, ocho CPU lógicas y 15 GiB de RAM; CUDA no estuvo disponible. El BLOB bruto de vectores fue 17.060.352 bytes y `embeddings.sqlite3` ocupó 25.604.096 bytes. No hubo vectores inválidos ni huérfanos. Las normas oscilaron entre 0,99999988 y 1,00000012. El RSS máximo medido en el proceso de generación fue 2.837.032 KiB (aprox. 2,71 GiB); no hubo VRAM disponible para medir. El sync repetido tardó 3,48 s de procesamiento (más 5,50 s de carga del modelo), generó cero vectores y reutilizó los 11.107.

Benchmark CPU, siete repeticiones calientes y mediana; el máximo de siete se informa como p95 empírico, no como estimación poblacional:

| Ámbito | BM25 mediana | Vector mediana | Vector máximo observado |
|---|---:|---:|---:|
| Global | 15,1 ms | 267,4 ms | 386,7 ms |
| BDNS 945390 | 2,6 ms | 81,1 ms | 112,5 ms |
| SEDIA FARM2FORK-03 | 19,9 ms | 542,7 ms | 941,6 ms |
| SEDIA con muchas relaciones | 14,3 ms | 215,6 ms | 463,5 ms |

El coste vectorial incluye inferencia de consulta y lectura/validación exacta de vectores; en las muestras de etapa, el ranking NumPy tomó 0,2–27,6 ms. En este piloto CPU, la recuperación vectorial fue más lenta que BM25 y presentó variabilidad alta. El tiempo de búsqueda no incluye cargar el modelo por proceso; el benchmark se ejecutó con el proveedor residente. No se introduce ANN ni caché global.

## 9. Reproducibilidad y limitaciones

`experiment-manifest.json` conserva commit, estado del árbol, capturas, fingerprint del set de chunks, revisión y perfil, dependencias, hardware, configuración de inputs y resultados. Esto identifica la configuración de producción, no promete igualdad numérica bit a bit entre CPU/GPU o versiones distintas.

Las consultas y su comparación no forman un gold standard; no se presentan precisión, recall, MRR ni nDCG. Los embeddings por ventana aproximan la representación de textos largos. La evaluación cubre seis convocatorias, conserva limitaciones de tabla del chunker y utiliza CPU porque CUDA no está disponible en este entorno. Las medidas de latencia fluctúan y no se deben generalizar al hardware de producción ni a corpus extensos.

## 10. Pendientes y preparación para RAG-005

- Anotar evidencias de referencia con localizadores estables para medir calidad semántica.
- Comparar varios modelos o perfiles solo si una pregunta experimental concreta lo justifica.
- Considerar recuperación híbrida en RAG-005, sin asumir que una familia de ranking sea superior.
- No se implementan fusión, reranking, EvidenceBundle ni extracción semántica en este hito.

La preparación técnica es suficiente para **CONDITIONAL GO**: los contratos separan rankings, ámbito y procedencia, pero la calidad debe evaluarse con anotaciones antes de atribuir ventajas de recuperación.
