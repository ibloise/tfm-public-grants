# Contrato BDNS

## Fuentes

[openapi.json](openapi.json) es el original oficial recibido en el repositorio,
conservado byte a byte. Véase [procedencia y huella](PROVENANCE.md).
[operations.yaml](operations.yaml) es documentación derivada, no una especificación
oficial ni una configuración del cliente. Usa sintaxis JSON válida en YAML 1.2
para validarse con la biblioteca estándar, sin dependencia YAML.

El catálogo cubre todas las operaciones de convocatorias y organismos de este
OpenAPI. Las demás áreas de la especificación quedan fuera del alcance.
Los nombres lógicos sin método Python conservan el operationId para facilitar
su búsqueda en el original. `unit` significa comprobación simulada;
`specification_only` significa solo documentada; las operaciones implementadas BDNS se verificaron contra el servicio real
el 6 de noviembre de 2026 (véase ../INTEGRATION.md).

## Búsqueda y organismos

`search_calls` corresponde a `getConvocatoriaPortalBusqueda`. Todos los parámetros
son opcionales. `page` y `pageSize` son enteros sin límites declarados; los ejemplos
son 0 y 50. El cliente adopta esos valores y exige page >= 0 y page_size > 0:
son decisiones propias, no restricciones añadidas al original.

Los nombres oficiales de filtros se conservan en SEARCH_FILTERS. Fechas:
dd/mm/aaaa; descripcionTipoBusqueda: 0 frase exacta, 1 todas las palabras,
2 alguna palabra. `order` y `direccion` tienen enumeraciones en el original.
El cliente valida nombres y paginación, pero delega los valores al servidor.

`tipoAdministracion`: C Estado, A comunidad autónoma, L entidad local, O otros.
`organos` es una lista de identificadores de órganos (cadenas), no sus nombres
ni códigos INVENTE. Los campos nivel1/2/3 de las respuestas no se interpretan
como identificadores. Para descubrir organismos están documentadas `/organos` (implementado con get_organs) y
`/organos/agrupacion` (sin método Python) (idAdmon obligatorio, vpd opcional),
y `/organos/codigo` y `/organos/codigoAdmin` con sus respectivos códigos obligatorios.
No se infiere equivalencia entre esos códigos ni con numeroConvocatoria.

Arrays: httpx envía claves repetidas, según el valor por defecto form/explode de
OpenAPI; ciertas descripciones mencionan valores separados por comas. Se mantiene
esta ambigüedad pendiente de verificación real.

La respuesta de búsqueda conserva content, pageable, totalPages, totalElements,
number, size, first, last, empty y advertencia, además de cualquier otro campo.
No hay recorrido automático ni eliminación de avisos legales.

En la adquisición del detalle, `codigoBDNS` es la identidad pública; `id` es
interno y nunca se usa como sustituto. La respuesta se conserva íntegra en la
captura y en `source_metadata`, y se rechaza si el código no coincide con el
solicitado. `organo.nivel1/2/3` conserva la jerarquía original; el campo escalar
del catálogo usa el nivel más específico disponible. `abierto` queda en el
payload y en el detalle temporal, pero no se transforma por sí solo en una
fecha límite indefinida.

Los adjuntos se identifican únicamente mediante `documentos[].id` (entero) y
se descargan mediante `download_document`. Nombre, descripción, tamaño y fechas
declaradas se conservan como metadatos de procedencia. Una discrepancia de
tamaño o formato deja el adjunto sin publicar como objeto validado y marca la
cobertura como parcial. Los extractos de `anuncios[].texto` y `textoLeng` se
conservan separadamente con el registro del anuncio y se convierten a texto
indexable mediante el saneador HTML existente. Las referencias a bases
reguladoras se registran explícitamente. Las URL BDNS externas fuera de la
política de descarga vigente se conservan como referencias, sin descargarlas;
las URL admitidas se descargan mediante el descargador seguro existente y solo
se conservan como documentos indexables los formatos permitidos. Las referencias
no recuperadas dejan la cobertura normativa parcial. La descripción de la API es
metadato oficial auxiliar y no acredita que se haya recuperado el texto íntegro
de la convocatoria.

Para reparar explícitamente los tres identificadores internos históricos,
ejecutar `public-grants repair-bdns-identifiers`. La operación valida el
`source_metadata.codigoBDNS`, comprueba colisiones y modifica los identificadores
en una transacción, sin recrear convocatorias ni alterar capturas o relaciones.
Repetir el comando es seguro.

## Detalle y documentos

`get_call`: numConv obligatorio (cadena), vpd opcional; devuelve ConvocatoriaDetalle.
`get_documents` es una proyección local del campo documentos de ese detalle;
no es una operación HTTP independiente. Para la respuesta íntegra usar get_call.
`download_document`: idDocumento entero obligatorio; devuelve bytes.
`download_documents`: id cadena (número de convocatoria según la descripción)
y vpd obligatorios; devuelve bytes ZIP. No confundir con el id interno del detalle.
`download_call_pdf`: `/convocatorias/pdf`, con id entero y vpd obligatorios;
devuelve bytes `application/pdf`. El `id` es el identificador interno del
detalle (`ConvocatoriaDetalle.id`), no `numeroConvocatoria` ni `idDocumento`.
El OpenAPI lo especifica, pero no consta verificación real de ese endpoint.

El ZIP y la ficha se solicitan explícitamente y se indexan como recursos
distintos (`convocatoria_zip` y `convocatoria_ficha_pdf`). El ZIP conserva su
objeto íntegro y registra hashes SHA-256 de sus entradas. Solo declara una
coincidencia con un adjunto si el hash de bytes coincide exactamente; no usa
nombres para inferirla. No se extraen sus miembros como documentos separados.
La ficha PDF puede procesarse después con Docling; compartir su hash con otro
PDF permite reutilizar la caché por contenido.

El campo `long` de cada documento se declara como entero, sin descripción de su
semántica en el OpenAPI. La adquisición lo compara como comprobación prudencial;
si el tamaño difiere, conserva el hash observado en el manifiesto, marca el
resultado `inconsistent` y no publica esos bytes en el ObjectStore validado.

## Otras operaciones documentadas

PDF: id entero de convocatoria y vpd obligatorios; application/pdf.
Exportaciones de búsqueda y últimas: tipoDoc (pdf/xlsx/csv) y vpd obligatorios.
El catálogo enlaza parámetros y respuestas al OpenAPI sin reproducir esquemas.

`search_latest_calls` implementa `/convocatorias/ultimas`; solicita orden
`fechaRecepcion desc`. `_iter_latest_calls` valida fecha ISO, orden descendente,
duplicados y metadatos de paginación, con límites explícitos. No se emite una
selección si hay menos elementos que los solicitados o una respuesta incoherente.
La API no promete snapshot entre páginas ni un desempate secundario. La operación
está probada con transporte simulado, no verificada en vivo.

La URL base predeterminada del cliente es una decisión de implementación:
el original no incluye servers. Se puede configurar y se verificó en las consultas de integración.

Validación funcional más reciente: [informe](../INTEGRATION.md). Sus resultados reales prevalecen sobre las limitaciones históricas descritas arriba.

## Descubrimiento de convocatorias

`get_organs(administration, vpd=None)` consulta exclusivamente `/organos`;
administration se traduce a idAdmon y admite C/A/L/O. Conserva el árbol original.
Un 204 devuelve None; no se inventa un árbol vacío. El OpenAPI declara object
pero su ejemplo y las respuestas reales son listas, también en children.
No se añade resolución automática ni coincidencia aproximada de nombres: el
consumidor recorre el árbol y selecciona explícitamente un órgano.

Comprobación real: CDTI aparece como CENTRO PARA EL DESARROLLO TECNOLÓGICO Y LA
INNOVACIÓN E.P.E, id 1768 (C); SPRI como AGENCIA VASCA DE DESARROLLO EMPRESARIAL,
id 6709 (A). Estos IDs se probaron en `organos` de búsqueda, convertidos a cadena
como exige el esquema del filtro. No se presupone que los IDs de agrupaciones o
los códigos administrativos sean intercambiables. /organos/codigo,
/organos/codigoAdmin y /organos/agrupacion siguen sin implementar ni verificar.

```python
with BDNSClient() as client:
    tree = client.get_organs('C', vpd='GE')
    for call in client.iter_calls(
        tipoAdministracion='C', organos=['1768'], vpd='GE',
        page_size=10, max_pages=2, max_records=15,
        order='numeroConvocatoria', direccion='asc',
    ):
        print(call['numeroConvocatoria'])
```

### Filtros revisados

- Periodo: fechaDesde/fechaHasta, cadenas dd/mm/aaaa. La descripción del OpenAPI
  solo dice inicio/fin del periodo: no confirma fecha de registro o publicación.
  No hay filtros fechaRegistro/fechaPublicacion ni se añaden alias inventados.
- Administración: tipoAdministracion C/A/L/O, organos lista de cadenas.
- Texto del título: descripcion y descripcionTipoBusqueda (0 exacta, 1 todas,
  2 alguna palabra). No es búsqueda semántica ni sobre documentos.
- Código BDNS: numeroConvocatoria; detalle mediante numConv.
- Página: page y pageSize; la interfaz mantiene page/page_size.
- Restantes filtros: order, direccion, vpd, mrr, contribucion, regiones,
  tiposBeneficiario, instrumentos, finalidad y ayudaEstado.

Los valores enum y formatos siguen documentados en el OpenAPI, sin transformar
ni eliminar campos. search_calls rechaza nombres desconocidos y paginación
negativa; el resto de validación de valores continúa delegado al servidor.
No se ha validado en vivo cada combinación de filtros ni arrays de varios órganos.

### Iteración y códigos

iter_calls es un generador: una página en memoria más un conjunto de códigos
ya emitidos. Reutiliza search_calls y todas las políticas HTTP. page inicial es
0; los límites max_records y max_pages admiten cero (sin peticiones).
max_pages vale 100 por decisión propia; para usar None se exige max_records.
No se realizan recorridos automáticos fuera de una llamada explícita.

Termina por last, totalPages, página vacía o incompleta sin metadatos que lo
contradigan, o límites locales. Comprueba número de página, tipos básicos de
metadatos, límites de tamaño y coherencia entre last/totalPages. Páginas sin
códigos nuevos o respuestas inconsistentes provocan ValueError, sin bucle
infinito; los errores HTTP se propagan. No hay snapshot: cambios remotos durante
el recorrido pueden ocasionar omisiones pese al orden estable solicitado.

numeroConvocatoria es el código BDNS requerido y descrito como tal por el
esquema; codigoBDNS es su nombre en el detalle. El PDF de buenas prácticas
lo describe como único e invariante. id es interno: la comprobación de 406718
obtuvo id=608268. No usarlo como código BDNS. Los códigos de órgano, documentos,
anuncios y concesiones pertenecen a otras entidades.

Solo se deduplica por numeroConvocatoria; se conserva íntegro el primer registro
recibido. No se agrupan convocatorias por programa, título ni organismo. Una
página entera de códigos ya emitidos se considera inconsistente, incluso si
está marcada como última, para no ocultar repeticiones del servidor.
