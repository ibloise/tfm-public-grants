# Cliente EU Funding & Tenders

Revisión: 10 de noviembre de 2026. Fuente oficial de soporte:
https://ec.europa.eu/info/funding-tenders/opportunities/portal/screen/support/apis

Se contrastó también el JavaScript público del portal oficial. Los fragmentos,
URL y hash están en [portal-evidence.json](portal-evidence.json); no se incorpora
el bundle completo. Son evidencia de implementación oficial, no un OpenAPI ni
una promesa de estabilidad. Las pruebas reales controladas están en
[verification.json](verification.json) y [client-verification.json](client-verification.json).

## Búsqueda y filtros

POST `https://api.tech.ec.europa.eu/search-api/prod/rest/search`, con
`apiKey=SEDIA` y `text`. `query` es JSON multipart de tipo `application/json`.
El sobre JSON devuelto se conserva completo, incluidos campos desconocidos.

`search_topics()` combina siempre `terms.type=["1","2","8"]` y
`terms.DATASOURCE=["SEDIA"]`. Los tipos proceden del ejemplo oficial de ayudas.
**El tipo por sí solo no basta**: una prueba con tipo 1 devolvió FAQs con
`DATASOURCE=SEDIA_FAQ`. Con fuente SEDIA, la prueba devolvió topics con identifier.
Esto acota las ayudas del índice; no constituye una enumeración exhaustiva de
los tipos documentales futuros. Un `query` explícito se añade como otra condición
`must`; ya no sustituye las restricciones de fuente y tipos. Es un cambio
intencionado para que el método no amplíe accidentalmente la búsqueda a FAQs.

| Argumento Python | Contrato enviado | Evidencia |
|---|---|---|
| `language="en"` | multipart `languages=["en"]`; se conserva también el parámetro histórico `language` | Portal y prueba real: 1 documento inglés para el identificador probado |
| `statuses=[...]` | `terms.status` | Códigos oficiales: 31094501 forthcoming, 31094502 open, 31094503 closed |
| `programmes=[...]` | `terms.frameworkProgramme` | Portal y prueba con 31045243 |
| `start_date={"gte": ..., "lte": ...}` | `range.startDate` | Milisegundos Unix, portal y prueba real |
| `deadline_date={...}` | `range.deadlineDate` | Mismo formato; plazo, distinto de apertura |
| `page=1`, `page_size=2` | URL `pageNumber=1&pageSize=2` | Dos páginas distintas de dos registros, verificadas |
| `display_fields=["identifier","title"]` | multipart `displayFields` como lista JSON | Redujo metadata; el servidor conservó algunos campos técnicos |

La nota oficial sobre `language` es ambigua: el parámetro URL por sí solo no
restringió los idiomas en las validaciones previas. Se usa el multipart del
portal, verificado por separado. No se filtran resultados localmente ni se
corrigen los totales. Sin idioma se permiten documentos en distintos idiomas.

Las fechas requieren límites enteros explícitos; el cliente no interpreta días
ni añade zonas horarias. `startDate` es la fecha de apertura/publicación que usa
el buscador del portal, no una garantía de fecha de modificación documental.
No se expone un filtro de última actualización sin verificar. Los códigos no
se traducen ni se inventan; pueden consultarse en el portal y su servicio facet.

La página inicial es 1. No se ha verificado el tamaño máximo, el límite de
recorrido ni la estabilidad del orden ante actualizaciones. El cliente valida
enteros positivos, sin inventar máximos, y realiza una única petición. Una
proyección solicitada deja de recuperar todos los metadatos; omitir
`display_fields` permite obtener la respuesta original completa.

## Identificadores y detalle

- `metadata.identifier`: identificador oficial del topic, p. ej. ICT-26-2018-2020.
- `reference`: identificador interno del documento indexado; no es el topic.
- `language` / `metadata.language`: idioma de esa variante documental.
- `metadata.callIdentifier`: convocatoria a la que pertenece el topic.

`search_topic_by_identifier()` combina búsqueda entre comillas y un filtro
`term.identifier`, además de fuente y tipos. En la prueba con inglés hubo un
resultado, con reference `31088389ResearchandInnovationaction1509408000000` y
callIdentifier `H2020-ICT-2018-20`. Sin idioma hubo múltiples documentos.
El cliente **no promete unicidad**, ni elige el primero: devuelve el sobre.
`get_topic()` mantiene su firma como alias compatible, ahora con ese filtro.
No se verificó un endpoint oficial de detalle de topic independiente. El
endpoint documentado para organizaciones con PIC no se extrapola a topics.
El enlace de detalle observado anteriormente devolvió 404; no se reutiliza.

## Referencias documentales

`client.get_document_references(topic)` recibe un registro de `results`, no el
sobre. Devuelve diccionarios con `url`, `source` (ruta precisa del JSON),
`relation` y únicamente los metadatos declarados disponibles: `title`, `name`,
`document_id`, `format`, `language`, `size`, `crc32`, `checksum`.

Relaciones: `topic` para additionalDossiers/infoPackDossiers,
`work_programme` para wp_document en workProgrammepart,
`regulatory_or_complementary` para enlaces de topicConditions y
`complementary` para links y wp_website. Esta clasificación expresa procedencia,
no una interpretación jurídica de cada enlace. Se conservan URLs relativas y
externas; extraerlas no autoriza descargarlas. No se deduplican referencias.

Se deserializa el JSON embebido con límite de profundidad y se usa HTMLParser
para los enlaces HTML. Una estructura inválida o desconocida produce
`DocumentReferenceError` (ValueError), con `source` y `value` originales. No se
suprimen errores ni se presenta una colección parcial como completa. No se
infiere idioma de la URL ni MIME de una extensión. No se siguen enlaces.

## Descarga

`download_document(url, max_bytes=..., expected_size=...,
expected_content_type=..., expected_crc32=...)` devuelve bytes, sin escribir
archivos. Reutiliza `_send`, reintentos GET, timeout y limitador HTTP compartidos.
El límite predeterminado es `max_download_bytes` del cliente (50 MiB). La lectura
se hace en bloques de 64 KiB; se comprueban cabeceras y bytes recibidos, incluso
sin Content-Length. Como devuelve bytes, el resultado ocupa memoria hasta ese
límite; no es una operación de persistencia.

Se admiten los hosts exactos ec.europa.eu y eur-lex.europa.eu. Se rechazan
credenciales en URL, puertos no permitidos, otros hosts y esquemas ajenos a
HTTP/HTTPS. Las referencias históricas HTTP se solicitan por HTTPS desde el
inicio; nunca se envía tráfico claro. No se amplía la lista a todos los
subdominios europeos. Cada salto se valida antes de solicitarlo, con un máximo
de cinco redirecciones, incluso si el cliente tiene follow_redirects=True.

Se exige resolución exclusivamente a IP públicas y se fija una IP para la
conexión conservando Host y SNI para verificar el certificado del dominio.
Así no existe una segunda resolución DNS entre validación y conexión. La
resolución usa el resolver del sistema. Los transportes personalizados son
responsabilidad del consumidor y deben respetar el destino y SNI indicados.

Se pide contenido sin compresión y se rechazan codificaciones inesperadas para
no transformar el archivo. Tamaño y CRC32 opcionales son enteros (CRC32 unsigned
32 bits); MIME se compara sin parámetros y sin distinguir mayúsculas.
Desajustes o destinos inválidos producen ValueError; exceso, DownloadTooLarge;
fallos de red, NetworkError; errores HTTP, HTTPError. No se reintenta una lectura
fallida tras recibir cabeceras. El stream se cierra también en caso de error.

Validación real del cliente: búsqueda con estado, programa, ambos intervalos de
fecha e idioma; un PDF de ec.europa.eu con **328901 bytes y CRC32 604832990**,
verificados junto al MIME y firma PDF. No se conservaron binarios. No se afirma
validación real exhaustiva de hosts, redirecciones ni todos los códigos.

## Adquisición compartida del corpus

`public-grants discover --source sedia --id IDENTIFIER` y
`public-grants acquire --source sedia --plan PLAN` conectan esta búsqueda con
el `ObjectStore` y `CorpusIndex` comunes. La adquisición conserva el sobre
completo y todas sus variantes; no existe un endpoint de detalle topic
independiente. `public-grants process --source sedia --id IDENTIFIER` normaliza
la copia derivada del JSON y procesa documentos descargados con el servicio
Docling existente. La conversión no forma parte de la adquisición.

El auxiliar conserva el método histórico `download_pdfs()`; `download_documents()`
acepta además DOCX con MIME/nombre/extensión declarados. SEDIA publica los bytes
descargados mediante el mismo `ObjectStore` del corpus. Los enlaces fuera de la
allow-list se registran como fallidos por política del cliente; HTML y otros
formatos no admitidos quedan registrados como omitidos. No se hace crawling.
Véase [el procedimiento del piloto](../../development/integracion-sedia-piloto.md).

## Fixture y reproducción

No había `results.json` disponible dentro del repositorio. La única respuesta
completa incorporada es [search.json](../../../tests/fixtures/eu/search.json),
obtenida con consulta exacta e inglés (un topic); las pruebas la leen directamente
sin duplicarla. Los informes guardan resúmenes, no copias del corpus.

- Sin red: `.venv/bin/pytest -q`.
- Comprobación explícita con red: `PYTHONPATH=src .venv/bin/python tools/validate_eu_improvements.py`.
- Exploración reproducible de transporte: `.venv/bin/python tools/inspect_eu_contract.py`.

Estos scripts hacen peticiones pequeñas sin recorrido automático ni reintentos;
solo los scripts de validación guardan fixtures/informes. La biblioteca no
implementa persistencia, deduplicación global, descubrimiento ni sincronización.
