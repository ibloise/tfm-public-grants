# public-grants

Prototipo académico para descubrir convocatorias con selección explícita y
construir corpus documentales locales reproducibles. El único paquete Python
principal es `public_grants`. No incluye extracción de texto, LLM, agentes,
embeddings, backend ni interfaz gráfica.

## Instalación y pruebas

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install -e '.[test]'
.venv/bin/python -m pytest
```

## Descubrimiento BDNS disponible

El OpenAPI documenta `/convocatorias/ultimas` y el campo de orden `fechaRecepcion`.
El comando pide el orden descendente explícitamente y genera un plan; recepción
en BDNS no significa publicación, apertura ni actualización. La paginación no
ofrece una instantánea: una modificación mientras se recorren páginas puede
alterar resultados. Esta operación está documentada pero no verificada en vivo
en esta migración.

```sh
public-grants discover --source bdns --latest 30 --max-calls 30 \
  --plan-out planes/bdns-ultimas.json
public-grants acquire --source bdns --plan planes/bdns-ultimas.json \
  --directory corpus
```

También se aceptan identificadores explícitos, sin búsqueda masiva:

```sh
public-grants acquire --source bdns --id 406718 --id 406719 \
  --directory corpus --dry-run
```

El plan se imprime en `discover`; `--plan-out` lo guarda para su posterior
reutilización. `--dry-run` imprime la selección en `acquire` sin recuperar
detalles ni documentos. `--max-calls` limita el número elegido y el valor por
defecto es 100. Si se solicita `--latest N`, N debe caber en ese límite.

### Fechas y SEDIA

No se anuncian aún `--since`, `--from/--to` ni `--date-field`: BDNS documenta
`fechaDesde/fechaHasta` como periodo de búsqueda, pero no define qué fecha de la
convocatoria comparan; por tanto no sirven para afirmar selección por
publicación. El endpoint de últimas sí ordena por `fechaRecepcion`. El buscador
SEDIA tiene filtros `startDate` y `deadlineDate`, pero el orden global y la
estabilidad entre páginas no están verificados; esta CLI rechaza esa fuente para
descubrimiento. Se migraron su cliente y descargador para conservar su uso Python.

## Corpus local

El detalle BDNS original se guarda como captura inmutable en `calls/<id>/`.
Los binarios se guardan por SHA-256 bajo `objects/<prefijo>/<hash>` mediante el
adquiridor heredado, con streaming, límite HTTP y verificación antes de
reutilizar. Los manifiestos de captura conservan referencias, relaciones,
estados y errores; `index.sqlite3` añade consultas normalizadas de convocatorias,
capturas, documentos, relaciones y ejecuciones. Un mismo hash puede relacionarse
con varias convocatorias. Las bases reguladoras y equivalencias de entradas ZIP
se registran como referencias pendientes; no se recorren URLs externas
arbitrarias.

Repetir `acquire` crea otra captura y reutiliza bytes previamente verificados.
Esto permite detectar cambios; no sobrescribe capturas anteriores. Si se repite
un plan idéntico cuya ejecución terminó parcialmente, el servicio reabre esa
ejecución y vuelve a intentar sus recursos fallidos. Un plan diferente crea una
nueva ejecución.

```sh
public-grants corpus status --directory corpus --pending
public-grants corpus inspect 406718 --source bdns --directory corpus
public-grants corpus export --directory corpus --output corpus-manifest.json
```

La exportación JSON contiene capturas originales, documentos, relaciones,
hashes, tamaños, estados y ejecuciones; los paths de objeto son relativos a la
raíz del corpus. El manifiesto incluye las selecciones en `runs.plan_json` para
que el índice sea reconstruible junto con los objetos y capturas preservados.

## Clientes migrados

```python
from public_grants import BDNSClient, EUClient

with BDNSClient() as client:
    page = client.search_calls(page=0, page_size=1, numeroConvocatoria='406718')
    detail = client.get_call('406718')

with EUClient() as client:
    response = client.search_topics(text='artificial intelligence', language='en', page=1, page_size=2)
```

Los clientes HTTP, BDNS y SEDIA, políticas de consumo, contratos documentales y
pruebas originales se migraron desde `tfm-acquisition`; imports usan ahora
`public_grants`. No hay historial Git previo en esta carpeta, así que no fue
posible conservar commits anteriores.

## Estado de implementación

BDNS soporta plan por identificadores y modalidad `latest` según el contrato
OpenAPI citado. Adquisición e índice común funcionan para BDNS. La integración
SEDIA en esos servicios, selección temporal inclusiva y reconstrucción completa
del índice desde una exportación son tareas pendientes. Las fechas ausentes o inválidas del plan quedan con estado explícito;
no se sustituyen silenciosamente por otra fecha.

Referencias oficiales y evidencia: [contrato BDNS](docs/api/bdns/README.md),
[contrato SEDIA](docs/api/eu/README.md), [políticas HTTP](docs/api/CONSUMPTION.md).
