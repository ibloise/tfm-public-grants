# Implementación de la descarga documental de un topic de la UE

**Estado:** especificación de desarrollo. Las interfaces del apartado siguiente son nuevas. El objetivo es que cualquier consumidor de `public_grants` pueda guardar los PDF directos de un registro ya seleccionado, recuperar sus procedencias y reutilizar los archivos entre ejecuciones.

## Contrato público que se debe implementar

```python
from pathlib import Path
from public_grants import EUClient, EUDocumentDownloader

with EUClient() as client:
    downloader = EUDocumentDownloader(client, directory=Path("documentos"))
    results = downloader.download_pdfs(topic_record)
    for result in results:
        print(result.status, result.url, result.path, result.reason)
```

Crear `src/public_grants/eu_document_downloader.py`. Exportar desde el módulo y desde `public_grants.__init__` las clases `EUDocumentDownloader` y `EUDocumentResult`, preservando las exportaciones existentes. Usar estas firmas:

```python
EUDocumentDownloader(client: EUClient, *, directory: str | Path)
download_pdfs(self, topic: dict) -> list[EUDocumentResult]
```

El constructor conserva el cliente y la ruta. La llamada no busca el topic, ni abre o cierra la sesión. El consumidor selecciona un registro de `search_topic_by_identifier(...)`, cuya respuesta admite varias coincidencias. Documentar esta precondición en el método y mostrar un ejemplo en la guía de consumo donde se compruebe la unicidad antes de seleccionar el registro.

Definir el resultado como una dataclass con estos campos:

| Campo | Contrato |
|---|---|
| `url: str` | Valor original de la URL devuelta por el extractor. |
| `references: list[dict]` | Todas las menciones de esa URL, en orden de aparición, con todos sus campos originales. |
| `status` | Literal entre `downloaded`, `reused`, `skipped` y `failed`. |
| `path: Path \| None` | Ruta absoluta al objeto local para los dos estados de éxito. |
| `sha256: str \| None`, `size_bytes: int \| None` | Digest hexadecimal en minúsculas y número de bytes para los estados de éxito. |
| `reason: str \| None` | Código estable según la tabla de errores. Vale `None` en éxito. |
| `detail: str \| None` | Explicación para diagnóstico. Los consumidores toman decisiones mediante `status` y `reason`. |

Devolver una entrada por URL en orden de primera aparición. Sin referencias, devolver una lista vacía. En `skipped` o `failed`, ruta, digest y tamaño valen `None`. Un resultado `downloaded` significa que se obtuvieron bytes del cliente durante esta llamada, incluso si otro documento ya había producido el mismo objeto.

## Secuencia de implementación

1. **Extraer y agrupar.** Invocar una vez `client.get_document_references(topic)` antes de escribir archivos. Agrupar por igualdad exacta de la cadena URL. Conservar fragmentos, consultas, referencias repetidas, el campo `source` y la relación. Mantener intacto el registro recibido. Ante `DocumentReferenceError`, propagar la excepción con su ubicación original.
2. **Clasificar.** Considerar candidato un grupo si el path de la URL termina en `.pdf` sin distinguir mayúsculas, o si alguna referencia declara `format` igual a `application/pdf` (ignorar parámetros MIME, espacios exteriores y mayúsculas). Para el resto devolver `skipped / not_pdf`. Una URL relativa candidata devuelve `skipped / relative_url`: el registro no aporta una base fiable. Ante una URL mal formada que impida analizar el path, devolver `failed / invalid_document`. Delegar las reglas de hosts, DNS, HTTPS y redirecciones al cliente existente. Los enlaces HTTP históricos deben llegar al cliente sin reescritura en el auxiliar.
3. **Preparar las expectativas.** Para `size` y `crc32`, ignorar valores ausentes o nulos. Admitir enteros y cadenas decimales ASCII tras quitar espacios. Rechazar booleanos, negativos, tamaños fraccionarios y CRC fuera de 0…4294967295. Todos los valores presentes de cada campo deben coincidir tras la conversión. Un dato inválido o contradictorio produce `failed / invalid_metadata` antes de consultar la caché o la red. Conservar los demás campos de metadatos en las referencias. El SHA-256 local identifica el contenido guardado.
4. **Consultar la caché.** Aplicar el protocolo de persistencia del apartado siguiente. Una coincidencia válida produce `reused`. Una entrada ausente, un archivo ausente o una comprobación de contenido fallida llevan a la descarga normal. Aplicar el límite actual de `client.max_download_bytes` también al reutilizar archivos. Un tamaño declarado por encima del límite produce `failed / too_large` antes de leer el objeto.
5. **Obtener y guardar.** Invocar `client.download_document(url, expected_content_type="application/pdf", ...)` pasando `expected_size` y `expected_crc32` cuando estén disponibles. El cliente ya aplica el límite durante la transferencia. Comprobar que los bytes empiezan por `b"%PDF-"`, calcular SHA-256, publicar el objeto y después su entrada de caché. Una firma incorrecta produce `failed / invalid_pdf`. No añadir reintentos alrededor de esta operación.
6. **Entregar el resultado.** Procesar la siguiente URL tras un fallo documental. Propagar errores de almacenamiento y errores de programación. Actualizar la guía de consumo con el significado de cada estado y la política de frescura.

## Persistencia, reanudación y concurrencia

Usar dos rutas derivadas de hashes generados localmente:

```text
<directory>/objects/<dos primeros caracteres del digest>/<sha256 del contenido>.pdf
<directory>/urls/<dos primeros caracteres de la clave>/<clave>.json
```

La clave de URL es el SHA-256 de la cadena original codificada en UTF-8. El conjunto de archivos en `urls/` forma el índice. Una entrada por URL permite actualizar claves distintas sin sobrescribir un manifiesto global. Guardar en cada entrada JSON los campos `version` (entero 1), `url`, `sha256` y `size_bytes`. Una URL compartida entre topics reutiliza la entrada. Las referencias pertenecen a cada resultado y se reconstruyen desde el registro que se procesa.

- Validar versión, URL exacta, digest de 64 dígitos hexadecimales minúsculos y tamaño entero no negativo antes de construir una ruta. Derivar la ruta desde el digest validado. Un JSON ilegible por sintaxis o un esquema inválido cuenta como entrada perdida. Un error de permisos se propaga.
- Verificar el archivo por bloques: firma, tamaño real, SHA-256 y CRC32 si el registro actual lo declara. Comparar con el índice y con las expectativas del grupo. Interrumpir la lectura si se supera el límite. Una entrada válida representa una copia local verificada, sin consulta de frescura al servidor. Para obtener una captura independiente, usar otro directorio.
- Publicar cada archivo mediante un temporal único en su directorio de destino y `os.replace` tras cerrar el temporal. Limpiar temporales propios en caso de error. Verificar un objeto ya existente antes de reutilizarlo o sustituirlo si está corrupto. Publicar el JSON después del objeto. Una interrupción puede dejar un objeto huérfano válido que la siguiente descarga puede reutilizar. No eliminar objetos al actualizar una entrada.
- Dos procesos pueden descargar la misma URL simultáneamente. Cada resultado debe apuntar al digest de sus propios bytes. Si la fuente cambia entre peticiones, queda vigente la última entrada publicada y ambos objetos siguen disponibles. La versión inicial admite peticiones concurrentes redundantes. Para una ejecución secuencial con caché válida, la segunda llamada debe generar cero descargas.

## Errores y límites de responsabilidad

| Origen | Comportamiento |
|---|---|
| Enlace fuera de alcance | `skipped` con `not_pdf` o `relative_url`. |
| Metadatos incompatibles, firma incorrecta | `failed` con `invalid_metadata` o `invalid_pdf`, respectivamente. |
| `DownloadTooLarge` | `failed / too_large`. Capturar antes de `ValueError`, del que hereda. |
| `HTTPError`, `NetworkError` | `failed / http_error` o `failed / network_error`, respectivamente. Conservar el diagnóstico en `detail`. |
| Otro `ValueError` de `client.download_document` | `failed / invalid_document`. Incluye rechazo de URL y discrepancias de tamaño, MIME o CRC detectadas por el transporte. |
| Error del extractor o de E/S local | Propagar. Los objetos y entradas ya publicados deben seguir siendo utilizables. |

Limitar cada captura al paso que puede producir ese error. Mantener las políticas de transporte en [eu_documents.py](../../src/public_grants/eu_documents.py) y [http.py](../../src/public_grants/http.py). Mantener selección de candidatos, cuotas de campaña, informes, exportación ZIP y Excel en el consumidor. El trabajo se realiza íntegramente en este repositorio. Los scripts hermanos `download_eu_corpus_batch.py` y `export_eu_topic.py` sirven como referencia funcional. Su migración corresponde a un cambio posterior. La caché nueva puede empezar vacía y no requiere importar manifiestos históricos.

## Pruebas y criterio de entrega

Trabajar desde la raíz de `tfm-init-api-client`, siguiendo [AGENTS.md](../../AGENTS.md). Usar Python 3.13 o superior, las dependencias de prueba del proyecto, `tmp_path` y un cliente de prueba que registre invocaciones. Reutilizar los casos de transporte de [tests/test_eu_documents.py](../../tests/test_eu_documents.py). Para las pruebas del auxiliar usar bytes PDF mínimos con firma y datos conocidos. Cubrir en `tests/test_eu_document_downloader.py`:

1. Dos referencias a la misma URL producen una descarga y conservan ambos campos de procedencia. Una segunda llamada desde otra instancia que usa el mismo directorio devuelve `reused` con cero descargas. La entrada original sigue siendo igual a una copia previa.
2. Dos URLs distintas con los mismos bytes producen dos resultados, dos entradas de índice y un archivo. Verificar el SHA-256 esperado y leer los bytes usando el `path` público.
3. Cubrir topic vacío, enlace HTML, PDF relativo, URL histórica HTTP, extensión en mayúsculas con query y URL sin extensión con MIME PDF. Comprobar orden, clasificación y argumentos entregados al cliente.
4. Cubrir tamaños y CRC concordantes, inválidos y contradictorios, incluido el caso de caché previa. Comprobar el límite actual, la firma, el mapeo de errores y la continuación con la siguiente URL.
5. Borrar o corromper por separado objeto e índice. Repetir la operación y verificar reparación. Simular fallo de escritura del índice tras publicar el objeto: debe propagarse y una repetición posterior debe completar el índice.
6. Simular escrituras solapadas de entradas distintas bajo el mismo directorio y verificar que ambas sobreviven. Para una misma URL, verificar que cada entrada publicada apunta a un objeto completo.
7. Comprobar la importación desde el paquete, que el consumidor conserva el control de la sesión y que una estructura de origen inválida sigue produciendo `DocumentReferenceError`.

Ejecutar primero la prueba focalizada y después toda la suite sin red:

```sh
python -m pytest -q tests/test_eu_document_downloader.py
python -m pytest -q -m "not integration"
```

Antes de entregar, revisar el diff, actualizar [CONSUMPTION.md](../api/CONSUMPTION.md) y comprobar el ejemplo público contra un registro de fixture. Evitar nuevas dependencias, cambios en BDNS y modificaciones de las firmas existentes. En el resumen de entrega indicar los comandos ejecutados y sus resultados.
