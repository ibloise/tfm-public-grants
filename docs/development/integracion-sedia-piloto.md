# Integración SEDIA para piloto multifuente

## Diferencias frente a BDNS

- SEDIA utiliza `EUClient.search_topic_by_identifier()` (búsqueda POST del
  portal). El contrato implementado no ofrece un endpoint de detalle separado.
  Se conserva como original el sobre completo devuelto por la búsqueda, incluidas
  todas las entradas `results`; una respuesta con varias variantes no se reduce
  a la primera.
- `identifier`, `reference`, `metadata.callIdentifier` e idioma son identidades
  distintas. Se guardan por variante en el manifiesto y en los metadatos de cada
  observación documental.
- `get_document_references()` extrae URL, relación y ruta JSON de procedencia.
  Las referencias externas y los enlaces HTML no permitidos se registran, pero
  no se resuelven ni se siguen.
- El downloader existente solo admite documentos directos de los hosts
  configurados por `EUClient` y aplica sus límites, validación HTTP y redirección.
  Se admiten PDF y DOCX identificados por MIME, nombre declarado o extensión de
  URL; otros formatos quedan como `skipped`. Los objetos se guardan en el mismo
  `ObjectStore` de `corpus/objects` y se indexan en `index.sqlite3`.
- La adquisición guarda la captura y el manifiesto, no invoca Docling. El
  comando `process --source sedia` normaliza HTML dentro del JSON derivado y
  convierte PDF/DOCX. La caché Docling por SHA-256 es compartida entre topics.
- No se implementa selección `latest`, paginación de campaña ni adquisición
  masiva para SEDIA.

## Ejecución controlada

```sh
public-grants discover --source sedia \
  --id HORIZON-CL6-2027-02-FARM2FORK-03 \
  --id HORIZON-CL6-2027-02-FARM2FORK-09 \
  --id HORIZON-NATURE-2027-03-01 --plan-out sedia-pilot.json

public-grants acquire --source sedia --plan sedia-pilot.json --directory corpus

public-grants process --source sedia \
  --id HORIZON-CL6-2027-02-FARM2FORK-03 \
  --id HORIZON-CL6-2027-02-FARM2FORK-09 \
  --id HORIZON-NATURE-2027-03-01 --directory corpus
```

El plan de descubrimiento conserva las respuestas de búsqueda obtenidas. La
adquisición en modo `refresh` vuelve a consultar una vez cada identificador y
guarda ese nuevo sobre como captura; `resume` reutiliza el sobre del plan si
necesita reconstruir una operación interrumpida.

La cobertura técnica describe recursos devueltos y descargables por SEDIA. No
implica cobertura normativa completa: bases reguladoras, anuncios, páginas HTML
y otras referencias que no pasen la política documental permanecen pendientes.
Que no se recupere un enlace no demuestra que no exista documentación adicional.

Comprobación acotada de disponibilidad mediante tres búsquedas exactas (29 de
noviembre de 2026; no se descargaron documentos): SEDIA devolvió 10 variantes
para cada identificador. Las variantes observadas incluyeron `en` y otras
lenguas; por ejemplo, las referencias inglesas fueron `50146584TOPICSen`,
`50145692TOPICSen` y `52676497TOPICSen`, respectivamente. La respuesta viva no
incluía `identifier` en la raíz de cada variante, por lo que se conserva y lee
desde `metadata.identifier` cuando está presente. El resultado solo acredita
disponibilidad en el momento de esa consulta, no garantiza permanencia ni
disponibilidad documental futura.
