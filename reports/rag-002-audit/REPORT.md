# Auditoría técnica de RAG-001 y RAG-002

## 1. Resumen ejecutivo

**Recomendación: CONDITIONAL GO.** La arquitectura separa correctamente el índice RAG del corpus de adquisición, conserva originales fuera de SQLite, usa hashes y claves foráneas, y la suite existente pasa (234 aprobadas; 9 integraciones omitidas). En una copia íntegra del corpus se reconstruyeron 33 documentos, 10.684 chunks y 462.128 ocurrencias con `integrity_check=ok` y sin violaciones FK.

Antes de habilitar filtros/citas léxicas, hay tres problemas que deben resolverse: (1) el lector BDNS excluye campos de negocio por nombres genéricos; (2) las ocurrencias Docling SEDIA pueden etiquetar un mismo PDF con idiomas y páginas de resultados de variantes distintas; (3) la primera fila siempre se fuerza como encabezado aunque Docling no marque celdas header. Estos defectos afectan cobertura y facetas de procedencia, por lo que bloquean la exposición de filtros de idioma y citas exactas en RAG-003. La búsqueda léxica básica sobre contenido textual puede empezar en paralelo después de corregirlos o evitando temporalmente esas facetas.

El corpus disponible es pequeño en convocatorias (3 BDNS y 3 SEDIA) y amplio en ocurrencias SEDIA (1.776 relaciones regulatorias/complementarias). No representa todavía una validación de cobertura normativa ni de calidad de recuperación. El catálogo RAG real estaba sin chunks; la generación empírica se hizo en `/tmp/tfm-rag-audit-corpus`.

## 2. Alcance y metodología

- Revisión estática de `rag/corpus.py`, `rag/index.py`, `rag/chunking.py`, modelos, CLI, documentación RAG-001/002 y pruebas asociadas.
- SQL en modo solo lectura sobre `corpus/index.sqlite3` y `corpus/rag/rag.sqlite3`; `integrity_check`, `foreign_key_check`, conteos, claves y relaciones.
- Copia completa del corpus a `/tmp/tfm-rag-audit-corpus`; reconstrucción de catálogo y chunks sobre la copia con configuración predeterminada. Se repitió chunking para observar el ciclo de vida; las bases de datos reales no se modificaron.
- Ejecución de suite unitaria completa mediante `python3 -m pytest -q`; integraciones reales excluidas por el marcador/convención del proyecto.
- Inspección real de tablas y trazas sobre la copia. Métricas exactas y denominadores están en `metrics.json`; ejemplos en `samples.md`.

La cobertura de texto se evaluó por resolución de referencias de bloques/tabla, hashes de artefacto y consultas de filas conservadas. No se afirma cobertura normativa exhaustiva: Docling puede perder información antes del chunker, y no existe anotación jurídica de referencia.

## 3. Entorno y versión auditada

- Commit: `554a94f349fb89d5cbb5126c17dd5bf5c1f42707` (`Add structural RAG chunking`).
- Working tree: tres archivos untracked preexistentes (`.zip`, `bdns-pilot.json`, `corpus.zip`, `sedia-pilot.json`); sin cambios tracked al inicio. Los entregables de esta auditoría son nuevos.
- Python: 3.13.5. SQLite de Python: 3.50.2. Docling: 2.154.0 en `.venv`; `docling_core` disponible allí. El Python del sistema tiene pytest 8.4.2, pero no Docling. El virtualenv no tiene pytest.
- Dependencias declaradas: `httpx>=0.28,<1`; extras `pytest>=8` y `docling>=2,<3`.
- Corpus: `./corpus` (102 MiB), `index.sqlite3` (12 MiB), `rag/rag.sqlite3` (1,7 MiB), objetos, 12 capturas y derivados. Fuentes BDNS y SEDIA/EU Funding & Tenders. La base RAG estaba en versión 3 y no contenía chunks.
- `corpus.zip` y `.zip` no se extrajeron ni se usaron como fuente de verdad.

## 4. Estado arquitectónico

RAG-001 lee `index.sqlite3` en solo lectura y crea un catálogo separado. Las identidades de `IndexedDocument` derivan del contenido/hash de origen y representación. Las relaciones contienen convocatoria/captura/documento. RAG-002 lee representaciones verificadas, crea bloques, chunks y ocurrencias; persiste todo en transacciones por llamada `sync_chunks`. Las apariciones comparten contenido por `chunk_id` y conservan procedencia en `chunk_occurrences`.

La documentación coincide en lo esencial con el código. Matices encontrados: la heurística de tabla no decide según `column_header` (ambas ramas hacen lo mismo); el estimador de tokens no garantiza el máximo en todos los bloques/tablas; el catálogo real es mutable y no conserva snapshots de ejecuciones de chunking. El README advierte que no se reconstruye el índice íntegro desde la exportación portable.

## 5. Caracterización del corpus

La base de adquisición registra 6 convocatorias, 12 capturas, 40 documentos, 30 contenidos, 79 observaciones, 136 relaciones y 3.128 ocurrencias documentales. La selección predeterminada de RAG toma 3 convocatorias BDNS y 3 SEDIA; se excluyen 6 capturas históricas en favor de la captura seleccionada por la política del catálogo. La captura SEDIA seleccionada aparece como `partial` en adquisición, aunque la paginación consolidada se considera utilizable.

La reconstrucción generó 33 `IndexedDocument` (27 Docling JSON, 3 JSON normalizado BDNS, 3 JSON consolidado SEDIA), 1.790 relaciones y 27 limitaciones de catálogo. Los chunks fueron 6.685 de documentos Docling, 100 BDNS y 3.899 SEDIA normalizados. Hubo 600 chunks tipo tabla, 2 `unknown`, 4.071 párrafo, 2.012 lista y 3.999 field. Distribuciones y percentiles completos en `metrics.json`.

Se generaron 462.128 ocurrencias: 513 BDNS y 461.615 SEDIA. El promedio fue 43,25 ocurrencias por chunk y mediana 24; el máximo 552. Este volumen refleja las 1.776 relaciones SEDIA de tipo `sedia_regulatory_or_complementary`, no duplicación física de chunks. Una búsqueda que deduplica por chunk debe conservar/filtrar esas ocurrencias explícitamente.

## 6. Evaluación de RAG-001

En ambas bases reales, `PRAGMA integrity_check` devolvió `ok` y `foreign_key_check` no devolvió filas. No se detectaron documentos/relaciones con claves foráneas rotas dentro de RAG. El índice original guarda 40 documentos/30 contenidos; RAG cataloga 33 representaciones según su selección y estado procesado. Las 27 limitaciones reflejan representaciones procesadas ausentes/no utilizables, especialmente Docling; no son evidencia de corrupción de los originales.

Las tablas de corpus y RAG son bases separadas: los IDs del corpus se conservan como referencias lógicas y no pueden garantizarse mediante FK cruzada. Se inspeccionaron rutas y hashes con el builder y el lector; no se detectó una ruta externa incorporada. La prueba de reconstrucción desde la copia produjo un catálogo coherente y verificable. La reconstrucción tiene equivalencia lógica para el ámbito seleccionado, pero los IDs de relación incluyen capture_id y las ocurrencias del estado previo se sustituyen; por ello no hay identidad de ejecución estable ni historial reproducible en la misma base mutable.

La sincronización ordinaria borra relaciones solo dentro del ámbito y elimina chunks de documentos huérfanos; `--rebuild` sí es destructivo para RAG. La revisión de código y pruebas confirman que el modo ordinario no equivale a `rebuild`. Los tests cubren preservación de fuentes no seleccionadas, actualización de relaciones y deduplicación, aunque no hay prueba de fallo forzado en cada punto de commit sobre una copia real.

## 7. Evaluación cuantitativa de RAG-002

Configuración auditada: `target_tokens=400`, `max_tokens=800`, `overlap_tokens=50`, estimador `unicode-word-punctuation-v1`. El chunk mediano tiene 39 tokens estimados y 195 caracteres; media 118,5 tokens. Hay 6 chunks sobre 800, con máximo 1.754; 759 están entre 401–800. Los chunks pequeños predominan por campos SEDIA (3.074 chunks entre 1–25 en la representación consolidada), que son campos atómicos y no se consideran defecto automáticamente.

Por representación, mediana de tokens: Docling 72, BDNS 7 y SEDIA normalizada 5. La SEDIA normalizada presenta media 115,7 y percentil 90 de 712 tokens por combinación de campos grandes/longitudes variables. Detalle de mínimo, máximo, media, desviación poblacional y percentiles 5/25/50/75/90/95/99 por caracteres y tokens en `metrics.json`.

La métrica de “por fuente” asigna chunks por ocurrencias, por lo que un chunk compartido puede aparecer en ambas fuentes; el denominador de ocurrencias por fuente no es el número de chunks únicos global. No se midió idioma de chunk como idioma inferido del contenido: solo se informó idioma de ocurrencia, que puede representar la variante de topic y no el idioma del PDF (hallazgo RAG-AUD-002).

## 8. Evaluación cualitativa del chunking

El lector mantiene títulos como jerarquía y los copia en `context_text`; separa cambios de grupo, sección y tipo; divide textos largos por ventanas deterministas; mantiene listas; las tablas se procesan por filas y repiten encabezado. Estos mecanismos preservan estructura útil para extracción y la identidad incluye documento, representación real, configuración, localizador y texto.

Los puntos débiles observados son el tratamiento de primera fila (RAG-AUD-003), la ausencia de contexto jerárquico para campos API (`section_hierarchy` vacío) y el carácter exclusivamente textual del contexto añadido. El texto exacto de origen y `context_text` están separados, lo que permite evitar citar el contexto como literal. El ID de chunk incluye texto indexable —que en tablas contiene Markdown exportado— pero no una versión de Docling distinta a la capturada en fingerprint de procesamiento.

## 9. Cobertura y pérdida de información

El lector BDNS recorre hojas escalares y conserva rutas, pero una lista global de nombres omite `reference`, `identifier`, `language` y `original` sin distinguir si son datos de negocio o metadatos. URLs y localizadores suelen ser exclusión técnica razonable, pero la regla por sufijo (`...url`, `...filename`, etc.) es global. Esta es pérdida confirmada por código para claves con esos nombres y bloquea cobertura BDNS fiable (RAG-AUD-001).

SEDIA excluye referencias externas del texto consolidado porque los documentos externos tienen su propio `IndexedDocument`; también excluye metadatos de reconciliación/pesos. Es razonable si todos los documentos están catalogados, pero hay 27 limitaciones y no se acredita cobertura de todos los enlaces. Los encabezados/pies/notas etiquetados como furniture se excluyen de Docling; la omisión es razonable para repetición visual, pero una nota al pie normativa mal etiquetada como `footnote` también desaparece. El corpus no permite demostrar que todas esas notas fueran ruido.

La cobertura empírica validada fue de representación → bloques/chunks mediante referencias Docling, filas de tablas y hashes, no de PDF original → texto Docling. No se ejecutó una comparación OCR integral con extracción independiente. Por ello no se puede atribuir una ausencia a Docling frente al chunker sin inspección del PDF página por página. Recomendación: etiquetar explícitamente fuente de cada texto y mantener un muestreo de páginas para validar notas/excepciones.

## 10. Evaluación de tablas

Se encontraron 600 chunks tipo tabla. La representación contiene referencia `#/tables/N`, encabezado exportado y rango de filas. La primera fila se asigna siempre a `table_headers`, aun con todas las marcas `column_header=false`; esto puede borrar una fila de dato y repetirla como cabecera. La exportación pública de Docling sí conserva una forma Markdown, pero celdas combinadas/multinivel aparecen aplanadas y pueden hacer que valores repetidos o desplazados parezcan columnas regulares.

Caso real: convocatoria `HORIZON-CL6-2027-02-FARM2FORK-03`, Docling `#/tables/0`, contexto “Single long-duration work package”, PDF pág. 9. El texto exportado presenta columnas de WP/años y filas de periodos de reporte con rangos numéricos 1–48 repartidos; aparecen celdas vacías y textos de periodos concatenados. Esto no es una cita tabular inequívoca para reconstruir duración/plan. Referencia completa en `samples.md`.

La tabla de fixture con encabezado explícito pasa; no hay una prueba real de primera fila sin header, celdas combinadas ni tabla distribuida entre páginas. El fallback Markdown agrupa filas consecutivas pero usa `split('|')`, por lo que no interpreta escapes de pipe ni alineamiento avanzado. No se encontraron evidencias de que el proyecto preserve semántica de celdas fusionadas.

## 11. Integridad y trazabilidad

El chunk puede remontar a `IndexedDocument`, representación tipo/hash, localizador estructural, páginas Docling y ocurrencia/captura. Las claves están separadas para contenido compartido y procedencia por relación. En SEDIA, las apariciones del JSON consolidado llevan `variant_reference`, idioma, página/posición del resultado y JSON path. En Docling, el locator usa `#/texts/N` o `#/tables/N`.

Hallazgo importante: para documentos externos compartidos, `CorpusCatalogBuilder` genera una relación por cada occurrence y copia su idioma, URL y `page` (posición/página del resultado SEDIA) a cada chunk Docling del binario. En la copia, una tabla de PDF inglés tiene ocurrencias en al menos 24 idiomas; una misma tabla con `page_start=9` conserva ocurrencias con `page=1` y `page=2`. El campo no tipa su semántica y facetas por idioma/página pueden ser falsas. El hash/URL permiten localizar el artefacto, pero no hacen válida la etiqueta (RAG-AUD-002).

La identidad de ocurrencias es determinista dado el estado completo, incluida procedencia, pero se multiplica por aparición. La muestra manual mostró referencias Docling resolubles por JSON pointer `self_ref`; no se ejecutó validador para todos los 6.685 chunks contra todos los documentos. Las tablas SQLite mantienen integridad interna y no hay IDs colgantes.

## 12. Idempotencia e invalidación

La suite de tests cubre repetición de chunking, deduplicación de documentos compartidos, cambio de configuración, cambio de representación primaria, fallback Markdown y preservación de otra fuente al filtrar. Se verifican FK e integridad en esos fixtures. La implementación conserva chunks al sincronizar relaciones si la representación y fingerprint no varían; al cambiar contenido/configuración reemplaza chunks de ese documento.

En auditoría empírica, repetir generación en la copia devolvió 10.684 chunks y 462.128 ocurrencias (ejecución completada; artefacto de salida en `/tmp/rag-second-run.json`, que no se incluye al repo). La suite cubre corrupción/fallback, pero faltan pruebas explícitas de nueva captura con documento compartido en corpus representativo, modificación de representación alternativa no utilizada, fallo inyectado entre borrado/inserción y proceso interrumpido. Las operaciones de persistencia usan una transacción SQLite; un fallo dentro de `sync_chunks` revierte esa llamada. Construcción de catálogo y chunking son transacciones distintas, de modo que un ciclo interrumpido entre ambas deja catálogo actualizado y chunks anteriores hasta una siguiente ejecución. El servicio revisa fingerprints y regenera al invocarse.

Para RAG-003: consumir delta por `chunk_id` más contenido/configuración de indexación; borrar entradas FTS cuando desaparezca chunk; recalcular ocurrencias/filtros aunque el chunk permanezca; no indexar un documento por cada ocurrencia. El índice debe reconstruir el estado desde tablas vigentes tras un corte.

## 13. Reproducibilidad experimental

Los originales, hashes, capturas y representaciones derivadas permiten reconstruir catálogo/chunks mientras se conserven sus bytes y dependencias. El `chunk_id` conserva versión y parámetros efectivos. Sin embargo, cambiar configuración sustituye chunks del documento y no se conserva el set anterior; el histórico de capturas tampoco queda representado como versión de experimento en la misma base. La reconstrucción desde exportación portable no está implementada y no se debe asumir.

Para el alcance académico basta un manifiesto JSON por ejecución: commit, hash/export del corpus o IDs/hashes de entradas, captures seleccionadas, hashes y fingerprints de representaciones, versión Docling/normalizador, versión del lector/chunker, parámetros, versiones Python/SQLite/dependencias y resultados de conteos. No se recomienda introducir un sistema complejo de snapshots antes de que exista una necesidad de comparar múltiples experimentos; conservar el manifiesto y exportar/copiarlos como artefactos es suficiente inicialmente.

## 14. Resultados de pruebas

`python3 -m pytest -q`: 234 pasaron, 9 omitidas, 10,67 s. Las omitidas son pruebas de integración opcionales que realizan consultas reales; no se ejecutaron. No hubo fallos ni advertencias de pytest reportadas. La primera invocación con `.venv/bin/python -m pytest` no arrancó porque pytest no está instalado en ese entorno; el sistema sí tiene pytest 8.4.2. La suite no utilizó cobertura. Véase `test-results.md` para los casos RAG cubiertos y límites.

## 15. Hallazgos priorizados

| ID | Severidad | Estado | Resumen | Bloquea RAG-003 |
|---|---|---|---|---|
| RAG-AUD-001 | P1 | Confirmado por código | Campos BDNS con nombres genéricos se excluyen globalmente | Sí, cobertura BDNS |
| RAG-AUD-002 | P1 | Confirmado en corpus | Idioma/página de ocurrencia SEDIA se hereda en chunks Docling compartidos | Sí, facetas/citas |
| RAG-AUD-003 | P1 | Confirmado por código y caso real | Primera fila se fuerza a cabecera; tablas complejas aplanan celdas | Sí, tablas/citas |
| RAG-AUD-004 | P2 | Confirmado por diseño | La base mutable no conserva snapshot experimental anterior | No |
| RAG-AUD-005 | P2 | Confirmado en corpus | Catálogo local no tenía chunks; RAG-002 debe regenerarse | No |
| RAG-AUD-006 | P2 | Confirmado en corpus | 6 chunks superan max_tokens, sin limitación correlativa observada | No para FTS básico; sí vigilar coste |

Detalles con evidencias, reproducción, impacto y recomendación en `findings.json`.

## 16. Preparación para RAG-003

SQLite 3.50.2 soporta FTS5 (creación de virtual table confirmada). Los chunks tienen ID estable por contenido/configuración y texto indexable separado de `context_text`; las ocurrencias ofrecen filtros de fuente/convocatoria/captura/documento/referencia. Debe definirse si contexto jerárquico se concatena al campo de búsqueda y mantenerlo diferenciado para snippets/citas. Los chunks se almacenan una vez; una fila FTS por chunk es adecuada, con la tabla de ocurrencias como filtro de alcance.

El contrato de recuperación debe distinguir el chunk de sus ocurrencias: última captura seleccionada (la política de RAG-001 solo materializa selección vigente), captura explícita (requiere catálogo de esa captura), todo historial (requiere retener y versionar relaciones/chunks, hoy no garantizado), varias convocatorias y corpus completo. RAG-001 reemplaza relaciones dentro de scope; por tanto no puede ofrecer historial completo después de sincronizar sin una base o manifiesto de snapshots separado.

Los embeddings futuros deben asociarse a `chunk_id` y fingerprint/versionado del modelo, no a occurrence. Invalidación deberá borrar/reindexar FTS por alta/cambio/baja de `chunk_id`, y refrescar filtros cuando solo cambie occurrence. Bloquear temporalmente filtro de idioma de documentos Docling y citas tabulares exactas hasta resolver hallazgos 002/003.

## 17. Propuesta de actuaciones correctivas

1. Hacer exclusiones BDNS conscientes de ruta/esquema y probar claves `reference`, `identifier`, `language`, `original` cuando sean campos de dominio.
2. Desambiguar idioma de variante/topic frente a idioma del PDF; cambiar el nombre/modelo del `page` de referencia SEDIA y guardar separadamente página del documento desde Docling.
3. Cambiar comportamiento sin header explícito para no retirar datos; documentar incertidumbre y añadir fixture de fila de dato, header multinivel, celdas fusionadas y fallback.
4. Añadir un manifiesto sencillo de ejecución experimental antes de comparar recuperadores; no requiere snapshots complejos para empezar.
5. Hacer visibles las limitaciones cuando una tabla o bloque excede el máximo estimado.

## 18. Limitaciones de la auditoría

- Solo hay seis convocatorias en corpus, con documentos procesados incompletos; no se ejecutó Docling sobre documentos nuevos ni se llamó a LLM/HTTP.
- No se examinó visualmente cada PDF ni se comparó OCR/Docling con extractor independiente; la pérdida previa a la representación queda fuera de cobertura.
- No se ejecutó una matriz exhaustiva de fallos de proceso/kill ni cobertura de líneas. La suite existente aporta fixtures y la copia real aporta reconstrucción/idempotencia.
- No se ejecutaron integraciones reales por restricción explícita del proyecto.
- Las cifras son sobre la copia generada con el entorno disponible; el corpus real RAG permanecía sin chunks.
- La métrica de idioma es metadato de ocurrencia, no detección lingüística del texto.

## 19. Conclusiones

RAG-001/002 tienen una base técnica sólida para persistencia, reconstrucción local y chunking determinista, pero no están listos para una recuperación que prometa filtros lingüísticos o citas completas en BDNS/tablas. **CONDITIONAL GO**: comenzar RAG-003 tras cerrar los tres hallazgos P1 o limitar de forma explícita esas dimensiones y registrar las limitaciones; conservar filtro de ocurrencias separado del documento/chunk. La integridad SQLite e idempotencia básica sí quedaron verificadas.

| Criterio | Resultado | Evidencia | Bloqueante |
|---|---|---|---|
| Integridad referencial | Correcta en bases inspeccionadas | FK check vacío; integrity_check ok | No |
| Integridad de artefactos | Parcial, con limitaciones explícitas | 27 limitaciones; reconstrucción en copia | No, pero requiere métricas de disponibilidad |
| Idempotencia | Verificada en fixtures y generación repetida | 10.684 chunks/462.128 ocurrencias tras repetición | No |
| Invalidación | Verificada para fuente primaria/configuración; falta fallo inyectado | tests RAG de cambio de hash/config | No |
| Trazabilidad | Parcial; idioma/página ambiguos en SEDIA | muestra de PDF común en 24 idiomas | Sí para facetas/citas |
| Ausencia de pérdidas silenciosas | No demostrada; exclusiones genéricas confirmadas | `_SKIP_KEYS` en lector BDNS | Sí para cobertura BDNS |
| Calidad estructural | Mixta; párrafos/listas conservados, bloques pequeños aceptables | métricas y refs resolubles en muestra | No para FTS básico |
| Conservación de tablas | Parcial | primera fila siempre cabecera; tabla real multinivel aplanada | Sí para búsquedas/citas tabulares |
| Reproducibilidad | Reconstrucción posible, historial experimental no | chunks reemplazados; sin snapshot/manifiesto | No |
| Indexación léxica | FTS5 disponible; contrato chunk/occurrence viable | SQLite 3.50.2 y FTS5 virtual table creada | Conditional |
