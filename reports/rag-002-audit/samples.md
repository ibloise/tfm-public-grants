# Muestras cualitativas reales

Selección reproducible: primero las 3 convocatorias de cada fuente elegidas por `rag build` (sin `--capture-id`); dentro de cada documento, selección de casos extremos por ordenación estable (`representation_type`, tipo estructural y `chunk_id`), más la primera tabla Docling de mayor complejidad estructural. No es muestra aleatoria ni representa prevalencia del corpus.

## BDNS: convocatoria 945404

- Captura seleccionada: `20261129T142151218720+0000`; representación `normalized_json` de captura.
- Documento RAG: `document_id=sha256 derivado; consultar indexed_documents por representation_type='normalized_json' y metadata/capture relation`.
- Forma observada de chunk: pares como `descripcionFinalidad: ...`, con `locator.source_refs` apuntando a ruta JSON. El chunker separa numerosos campos atómicos; mediana 7 tokens en 100 chunks BDNS.
- Evaluación: campos breves son útiles como unidad para filtros/citas; sin contexto jerárquico añadido hay que conservar el nombre de ruta para que el valor resulte interpretable. El lector omite claves coincidentes con `_SKIP_KEYS`; esto no se valida contra el esquema real por cada rama.

## SEDIA: topic FARM2FORK-03, texto de convocatoria

- Identificador: `HORIZON-CL6-2027-02-FARM2FORK-03`; captura consolidada `5c910bfe-1749-432f-8326-4dea314930a2`.
- Representación: `normalized_sedia_consolidated_capture`; chunks `field` mantienen `variant_reference`, `variant_language`, apariciones página/posición y ruta `variants[].record`.
- Evaluación: variantes quedan separadas y apariciones repetidas retienen ocurrencias. Los campos grandes se dividen en ventanas, pero el contexto de jerarquía queda vacío en JSON de API; la etiqueta del campo se integra al texto (`content: ...`).

## SEDIA: PDF de orientación compartido, idiomas y procedencia

- Documento de origen: `https://ec.europa.eu/info/funding-tenders/opportunities/docs/2021-2027/horizon/guidance/ls-funding-what-do-i-need-to-know_he_en.pdf`.
- Hash/corpus: localizar `document_occurrences.url` y resolver su `document_id`; RAG document `representation_type='docling_json'` asociado.
- Chunk de ejemplo: `5e2a52c481188ae94fa7e3075e8fc2915c5521ffffecfe2d8aa44800c8e503c2`, `#/tables/0`, contexto `Single long-duration work package`, página Docling 9.
- Una occurrence del chunk conserva `page=1` y `language=bg`; otra tiene `page=2`/`cs`; también aparecen `en`, `es` y otros. La URL del PDF termina `he_en.pdf`. `language` es idioma de la variante/topic que enlaza al PDF, no necesariamente idioma del PDF. `page` de provenance es la página/posición de resultado que lo referencia, no la página 9 Docling. Son dimensiones distintas y hoy comparten nombres que inducen a error.

## SEDIA: tabla económica/plan de trabajo

- Topic: `HORIZON-CL6-2027-02-FARM2FORK-03`; artefacto Docling del PDF de orientación compartido.
- Localizador: `#/tables/0`; página 9 del PDF convertido; `context_text=Single long-duration work package`.
- Texto del chunk comienza con columnas `WP no`, `WP name`, `YEAR 1`, `YEAR 2`, `YEAR 3`, `YEAR 4`; las filas interiores contienen periodos de reporte y secuencias numéricas hasta 48, con celdas vacías y celdas concatenadas.
- Evaluación: los valores están presentes en texto, pero el mapeo inequívoco columna→celda para duración no puede asegurarse por el Markdown aplanado. Este caso requiere cita de la tabla original antes de extracción estructurada.

## SEDIA: documento largo

- Topic FARM2FORK-03, documento Docling asociado a fuente SEDIA; locator de texto `#/texts/N`, páginas Docling disponibles cuando el elemento tiene provenance.
- En 6.685 chunks Docling, caracteres: mediana 382, p95 1.953, máximo 5.889. Tokens estimados: mediana 72 y máximo 1.754; seis chunks exceden 800. Los identificadores y métricas se pueden extraer del `rag.sqlite3` de la copia temporal con la consulta reproducible del script `metrics.py`.
- Evaluación: párrafos largos se dividen con ventanas y solapamiento, pero excedentes observados indican excepciones en tablas/rendering u otros bloques atómicos que no se reflejaron como `chunk_limitations`.

## SEDIA: limitaciones de representaciones

- Capturas seleccionadas: tres topics indicados arriba; 27 limitaciones de catálogo en total.
- Las limitaciones detallan documentos externos descargados sin Docling utilizable o representación primaria ausente. Estos casos no producen chunks de documento y deben permanecer distinguibles de “documento sin contenido relevante”.

Los datos originales están en `corpus/`; las tablas generadas y ocurrencias del análisis están en `/tmp/tfm-rag-audit-corpus/rag/rag.sqlite3`. No se duplican PDFs ni JSON de origen en este informe.
