# Validación funcional real (6 de noviembre de 2026)

Evidencia de transporte y estructura en [integration-results.json](integration-results.json).
No se guardaron documentos binarios ni respuestas completas como corpus.
El sandbox falló inicialmente con resolución DNS; las comprobaciones posteriores
con acceso de red autorizado sí llegaron a ambos servicios. Se ejecutaron dos
pasadas limitadas: la segunda añadió el enlace de detalle europeo.

## BDNS

Base: https://www.infosubvenciones.es/bdnstrans/api/

| GET | Parámetros | HTTP | Resultado |
|---|---|---|---|
| convocatorias/busqueda | page=0, pageSize=1, numeroConvocatoria=406718 | 200 | JSON con content, pageable, totalElements, totalPages y advertencia |
| convocatorias | numConv=406718 | 200 | JSON con codigoBDNS, organo, documentos y resto del detalle |
| convocatorias/documentos | idDocumento=741115 | 200 | application/octet-stream, 32376 bytes, firma %PDF-1.7 |
| convocatorias/zip | id=406718, vpd=GE | 200 | application/octet-stream, ZIP legible con dos PDF y CRC correcto |

El ID del documento se obtuvo del detalle. Su extensión .pdf, longitud declarada
y firma coinciden. Esto verifica formato PDF por firma, no renderizado ni todas
las estructuras internas. ZIP validado con zipfile, listado y testzip; no se
extrajo al disco. Últimas, PDF de convocatoria, exportaciones y organismos no
se probaron. No hubo redirecciones en las peticiones observadas.

## EU

POST https://api.tech.ec.europa.eu/search-api/prod/rest/search
con apiKey=SEDIA, text="HORIZON-CL3-2022-BM-01-01", language=en y archivo
multipart query con bool/must/terms/type=["1","2","8"]. HTTP 200, JSON con
results, totalResults, pageNumber, pageSize y metadatos adicionales registrados.

Se inspeccionaron las identidades e idiomas de los diez resultados (véase registro).
La presencia de varios idiomas demuestra que language=en no restringió esta
petición a inglés. No se cambia su contrato a partir de esta única observación.

La respuesta incluye un enlace de detalle; se siguió literalmente, sin construir
un endpoint nuevo:
GET https://ec.europa.eu/info/funding-tenders/opportunities/data/topicDetails/HORIZON-CL3-2022-BM-01-01.json
respondió HTTP 404. No se ensayaron variantes adivinadas de esa ruta.
La búsqueda por identificador funciona como transporte, pero la recuperación
inequívoca de un objeto de detalle continúa pendiente. get_topic conserva el
sobre completo y no elige una coincidencia arbitraria.

Se revisó la página oficial de soporte de APIs. Los ejemplos accesibles describen
búsqueda y detalle por text entre comillas, pero no permitieron confirmar el
contrato de entrada de paginación. No se prueban parámetros inventados ni se
infieren de pageNumber/pageSize en la respuesta. Paginación pendiente.

## Cambios y reproducción

HTTPClient acepta follow_redirects=False, configurable también desde ambos
clientes mediante sus argumentos existentes. Conserva el comportamiento previo
por defecto; True activa el seguimiento de httpx. Los 3xx sin seguimiento siguen
produciendo HTTPError con response disponible. Comprobado con simulación 302:
no se afirma haber observado una redirección real en las APIs.

`python tools/validate_live.py` realiza consultas reales y sobrescribe el registro
resumido. Usar solo cuando se desee repetir esta validación puntual. No reintenta
ni pagina; mantiene binarios en memoria. El script devuelve errores registrados,
no es un sustituto del resultado de pytest.

## Descubrimiento BDNS (6 de noviembre de 2026)

Evidencia: [bdns/discovery-results.json](bdns/discovery-results.json).
Las consultas reales, sin reintentos, respetaron el limitador compartido de
2 peticiones/s. No se descargaron documentos. Inicialmente el sandbox impidió
resolver DNS; se repitió con acceso autorizado y se obtuvieron respuestas reales.

- GET convocatorias?numConv=406718: HTTP 200, codigoBDNS=406718, id=608268.
- GET organos?idAdmon=C&vpd=GE: HTTP 200, árbol lista; CDTI id=1768.
- GET organos?idAdmon=A&vpd=GE: HTTP 200, árbol lista; Agencia Vasca de Desarrollo
  Empresarial (SPRI) id=6709.
- GET convocatorias/busqueda: page=0 y 1, pageSize=1, vpd=GE,
  order=numeroConvocatoria, direccion=asc, tipoAdministracion=C/organos=1768:
  HTTP 200 en ambas; códigos 300676 y 301366, totalElements=138 observado.
- Mismos parámetros con tipoAdministracion=A/organos=6709: HTTP 200 en ambas;
  códigos 768976 y 768979, totalElements=88 observado.

Las búsquedas devolvieron content, pageable, number, size, last, totalPages,
totalElements y advertencia. Se verificó que nivel3 coincide con el nombre
seleccionado. Los totales son observaciones puntuales, no constantes del cliente.
Las siglas CDTI/SPRI no aparecían como texto de los órganos: hubo consultas de
exploración adicionales y selección posterior por nombre completo. Una búsqueda
local genérica de «promoción» produjo varios candidatos; no se eligió ninguno
arbitrariamente. La evidencia final corresponde a los nombres seleccionados.

Se comprueba el paso de id del árbol a organos; no su equivalencia con
codigoAdmin, codigo o agrupaciones. No se validaron filtros de fechas en vivo.
El iterador tiene además pruebas opcionales reales en
`tests/integration/test_bdns_discovery_live.py`: convocatoria conocida y dos páginas
máximo de un registro para cada organismo. Ejecutar con TFM_INTEGRATION=1.

Resultado de esta iteración: suite sin red 66 superadas y 5 integraciones omitidas;
las tres pruebas de test_bdns_discovery_live.py se ejecutaron con red y pasaron.
Se verificó también el iterador real, no solo las peticiones de página aisladas.

## Mejoras EU (10 de noviembre de 2026)

Esta revisión sustituye las limitaciones históricas de paginación e idioma
indicadas arriba. Evidencia: [consultas controladas](eu/verification.json),
[cliente y PDF](eu/client-verification.json) y
[fragmentos del portal oficial](eu/portal-evidence.json).

Se verificaron pageNumber desde 1 y pageSize=2 en dos páginas distintas;
DATASOURCE=SEDIA excluyó las FAQs observadas con type=1; languages multipart
restringió al inglés y displayFields redujo metadata. Se conserva el sobre
original. El filtro term.identifier con idioma devolvió un registro, sin elevar
esa observación a garantía de unicidad ni inventar un endpoint de detalle.

El cliente final realizó una búsqueda con estado cerrado, programa y rangos de
startDate/deadlineDate: un resultado. Descargó un PDF oficial de 328901 bytes,
con MIME application/pdf y CRC32 604832990 coincidentes con el registro, usando
streaming acotado y conexión a IP pública fijada con Host/SNI originales.
No hubo persistencia de binarios ni consultas masivas. Las pruebas simuladas
cubren redirecciones, IP privadas, límites sin Content-Length y cierre del stream.

Suite final sin red: **108 superadas, 7 integraciones omitidas**. Las dos nuevas
integraciones son opcionales; se validó el comportamiento real mediante el
script acotado `tools/validate_eu_improvements.py`.
