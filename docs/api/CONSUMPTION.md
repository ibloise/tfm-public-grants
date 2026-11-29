# Políticas de consumo

## Recomendaciones oficiales BDNS verificadas

Se descargó el [PDF oficial](https://www.infosubvenciones.es/bdnstrans/estaticos/ayuda/Buenas%20pr%C3%A1cticas%20API%20SNPSAP.pdf),
conservado sin modificar en [bdns/buenas-practicas.pdf](bdns/buenas-practicas.pdf).
Consulta: 6 de noviembre de 2026; versión indicada: 1.0, 23/03/2026.

El §2.1 indica 10 GET por IP y segundo y hasta 10 000 registros por página.
Recomienda espaciar peticiones, paginar, evitar concurrencia y llamadas redundantes,
comprobar errores y consultar Swagger. La guía declara carácter informativo y
posibilidad de actualización sin aviso. No se ha comprobado experimentalmente el
umbral de bloqueo ni el máximo de página. Se mantiene el tamaño inicial de 50.
Las recomendaciones de sincronización incremental quedan fuera de esta fase.

## Configuración propia por proveedor

BDNS usa 2 peticiones por segundo (intervalo 0,5 s, sin ráfagas): elección
conservadora propia, no límite oficial. Todas las instancias comparten un único
limitador dentro del proceso, incluso con bases configuradas distintas.
`BDNSClient(requests_per_second=1)` reduce la frecuencia compartida; prevalece
la configuración más conservadora solicitada durante la vida del proceso.
Valores superiores a 2 no elevan el techo inicial. `None` conserva la configuración
compartida, no la desactiva. No se admite sustituir rate_limiter en BDNS.
Esto no coordina otros procesos ni otros consumidores que compartan IP.
No se añade soporte de ejecución concurrente.

EU y HTTPClient no tienen limitador por defecto. Puede configurarse uno local
con requests_per_second o compartirse explícitamente una instancia RateLimiter.
EU no hereda la política BDNS. Su búsqueda POST no se reintenta automáticamente.

Ambos clientes permiten user_agent (por defecto public-grants/0.1.0), headers,
timeout y follow_redirects=False. Una cabecera User-Agent explícita prevalece
sobre user_agent. Se recomienda identificar la aplicación y añadir contacto real.
No se registran cookies, tokens ni cabeceras; NetworkError usa un mensaje genérico
con la excepción original encadenada para diagnóstico privado.

## Reintentos

Política propia común: max_retries=2 (tres intentos), retry_delay=1 segundo,
max_retry_wait=30 segundos. Se reintentan GET/HEAD/OPTIONS; otros métodos requieren
idempotent=True en request/post_json. No se presupone que POST sea idempotente.
Se admiten cuerpos reproducibles; no se reintentan archivos ni iteradores.

Solo se reintentan timeouts, errores de red/protocolo remoto y HTTP
429/502/503/504. No 400/401/403/404/500 ni JSON inválido. Cada intento y cada
salto de redirección pasan por el limitador usando hooks de httpx.
Esperas exponenciales acotadas; Retry-After admite segundos enteros o fecha HTTP.
Si supera max_retry_wait, se devuelve HTTPError sin reintentar anticipadamente.
Cabeceras inválidas usan la espera local; fechas pasadas no añaden espera.
Agotar los intentos conserva HTTPError.response o encadena el error de red.

## Streaming

get_bytes y las descargas BDNS existentes conservan su retorno bytes, pero leen
mediante streaming con límite inicial de 50 MiB (`max_download_bytes` configurable).
`iter_bytes(path, params=..., max_bytes=...)` permite consumir fragmentos sin
acumular toda la descarga. No se añaden métodos específicos de almacenamiento.

El límite cuenta bytes decodificados sin confiar en Content-Length y lanza
DownloadTooLarge. Se cierra la respuesta al completar o fallar. Si se abandona
el iterador antes de agotarlo, cerrarlo explícitamente (por ejemplo con
contextlib.closing). Un fallo tras las cabeceras no reinicia la descarga; el
consumidor debe descartar los fragmentos parciales. El límite no se aplica a
respuestas JSON ni al método request genérico.

```python
from contextlib import closing
from public_grants import BDNSClient

with BDNSClient(user_agent='mi-aplicacion/1.0 (contacto real)',
                max_retries=1, max_download_bytes=10 * 1024 * 1024) as client:
    with closing(client.iter_bytes('convocatorias/documentos',
                                  params={'idDocumento': 741115})) as chunks:
        for chunk in chunks:
            pass  # Procesar el fragmento sin crear un corpus.
```

## Evidencia

## Descarga de documentos PDF de topics UE

El consumidor debe seleccionar un registro de `search_topic_by_identifier` y comprobar que la respuesta contiene exactamente una coincidencia antes de descargar. `EUDocumentDownloader` no busca ni administra la sesión. Los estados `downloaded` y `reused` incluyen ruta, SHA-256 y tamaño; `skipped` indica `not_pdf` o `relative_url`; `failed` informa un código estable en `reason` y diagnóstico opcional en `detail`. La caché verifica los bytes locales y no consulta frescura al servidor: para una captura independiente, elija otro directorio.

La implementación inicial y sus pruebas cubren descarga, reutilización básica, agrupación de referencias, clasificación y mapeo principal de errores. Aún no se consideran verificados todos los escenarios de la especificación de desarrollo: en particular, reparación ante corrupción, fallo de escritura del índice, concurrencia, el límite durante la lectura de caché y todos los conflictos de metadatos. Consulte [descarga-documental-ue.md](../development/descarga-documental-ue.md) para el contrato y los criterios completos pendientes.

```python
from pathlib import Path
from public_grants import EUClient, EUDocumentDownloader

with EUClient() as client:
    response = client.search_topic_by_identifier("HORIZON-EXAMPLE")
    records = response.get("results", [])
    if len(records) != 1:
        raise ValueError(f"Se esperaba un topic único; encontrados: {len(records)}")
    downloader = EUDocumentDownloader(client, directory=Path("documentos"))
    for result in downloader.download_pdfs(records[0]):
        print(result.status, result.url, result.path, result.reason)
```

Las políticas se verifican con reloj y respuestas simuladas, sin consultas reales
adicionales ni prueba de saturación. Las comprobaciones reales anteriores están
en INTEGRATION.md y no acreditan estas nuevas políticas frente al servidor.
No se han verificado recomendaciones posteriores a la versión descargada.
