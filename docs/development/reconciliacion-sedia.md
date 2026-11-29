# Reconciliación local de capturas SEDIA

La reconciliación reconstruye la procedencia documental y una representación normalizada completa usando únicamente los manifiestos y las páginas JSON ya guardados. No consulta SEDIA, no descarga documentos y no ejecuta Docling.

```bash
public-grants corpus reconcile --source sedia --directory corpus
```

Se puede limitar a topics con `--id IDENTIFICADOR` (repetible) o a una captura con `--capture-id UUID`. La operación es idempotente: cada aparición usa una clave estable derivada de captura, página, posición, variante, URL y ubicación JSON. Repetirla no crea nuevas apariciones ni modifica respuestas API.

## Capturas paginadas

El archivo `derived/calls/sedia/<topic>/<capture-id>/normalized.json` es un artefacto derivado, no una respuesta de la API. Su campo `derived_from.pages` enumera las rutas y SHA-256 de las respuestas originales, intactas. `variants` agrupa por `reference`, pero cada grupo conserva todas las `appearances`, con página, posición y registro normalizado. Las apariciones repetidas se mantienen en `duplicate_occurrences`; su comparación es `identical`, `search_metadata_only` (diferencias solo en `weight`) o `substantive` (otros campos difieren).

El objeto `pagination` diferencia `total_results` declarado, `received_results` incluyendo repeticiones, `unique_references`, `repeated_references`, páginas consultadas/disponibles y `completion`. Solo se declara `complete` cuando existe el total, el número recibido coincide y todas las páginas enumeradas están disponibles en secuencia; discrepancias o páginas ausentes quedan como `uncertain`. `previous_manifest_assessment` conserva la evaluación de paginación previa, incluida la etiqueta `duplicate_reference`, para que el recuento corregido no borre el historial.

Ejemplo abreviado:

```json
{
  "artifact_type": "derived_sedia_consolidated_capture",
  "pagination": {
    "total_results": 24,
    "received_results": 24,
    "unique_references": 23,
    "repeated_references": 1,
    "pages_consulted": 4,
    "pages_available": 4,
    "completion": "complete"
  },
  "variants": [{
    "reference": "50146584TOPICSen",
    "appearances": [{
      "page": 1,
      "position": 1,
      "original": {"path": "calls/sedia/.../capture.page-1.json", "sha256": "…"},
      "record": {"language": "en"}
    }]
  }],
  "duplicate_occurrences": []
}
```

## Apariciones documentales

`document_occurrences` registra una fila por cada relación extraída del resultado original. Incluye fuente/topic/captura, página y posición, reference/identifier/callIdentifier/idioma, URL, relación, ruta JSON de origen y `document_id`. El SHA-256 no identifica la aparición: se consulta mediante la observación de ese documento en la captura. La vista `v_corpus_document_occurrences` une estos datos con estado, SHA y ruta del contenido cuando están disponibles.

La migración SQLite de versión 2 a 3 es aditiva. Conserva `documents`, `relations`, `document_observations`, contenidos y capturas existentes; las claves foráneas permanecen activas. Si falta una página, el JSON de un resultado no permite extraer sus referencias o no existe una respuesta original enumerada, la salida registra una limitación en vez de inferirla por nombres.

Las representaciones Docling existentes se enlazan por `document_id` en cada aparición cuando están descritas en el manifiesto de procesamiento. Reconciliar no invalida ni vuelve a generar la caché Docling.
