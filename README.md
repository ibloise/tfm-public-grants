# public-grants

Aplicación local para adquirir convocatorias públicas, preparar su documentación y
consultarla mediante búsqueda y agentes. El catálogo y el estado operativo viven
en una única base SQLite; los documentos originales y derivados se conservan en
un almacén local. La adquisición es explícita y controlada por `config/corpus.yaml`.

## Arquitectura

El paquete está organizado por responsabilidad: `acquisition`, `catalog`,
`documents`, `retrieval`, `classification`, `investigation`, `eligibility`,
`assistant`, `llm`, `persistence` y `ui`. Los servicios de aplicación y los
controladores conversacionales usan los mismos servicios de conocimiento. Véase
[docs/architecture.md](docs/architecture.md).

La aplicación no migra almacenes históricos. El arranque crea el esquema
operativo vacío en `data/public_grants.sqlite3`; los archivos se almacenan bajo
`data/storage/`.

## Instalación

Requiere Python 3.13 o posterior.

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install -e '.[test]'
.venv/bin/public-grants init
```

Para procesamiento documental e embeddings, instale los extras correspondientes:

```sh
.venv/bin/python -m pip install -e '.[documents,embeddings]'
```

## Configurar y ejecutar

Edite `config/application.yaml` para rutas, modelos y límites, y `config/corpus.yaml`
para seleccionar identificadores explícitos por fuente. El manifiesto restringe
la adquisición únicamente; no filtra el catálogo ni las búsquedas.

```sh
.venv/bin/public-grants acquire
.venv/bin/public-grants sync
.venv/bin/public-grants status
.venv/bin/public-grants check
.venv/bin/python -m streamlit run src/public_grants/ui/streamlit_app.py
```

### Progreso de adquisición y preparación

`acquire`, `sync` y `check` muestran progreso operativo por `stderr`; el resultado JSON de `acquire` y `sync` permanece en `stdout` y puede redirigirse sin mezclar mensajes:

```bash
public-grants acquire --source sedia > adquisicion.json
public-grants sync --stage process --stage chunk --stage embed > sincronizacion.json
public-grants check --quiet
public-grants sync --stage embed --verbose
```

`--quiet` suprime los eventos ordinarios y `--verbose` incluye sus campos de diagnóstico. Los eventos compartidos llevan etapa, estado, instante UTC y contadores cuando corresponden; Streamlit consume el mismo callback. Una adquisición con errores o cobertura documental incompleta informa estado `partial`.

Para reclasificar localmente los originales ya guardados y después reanudar únicamente su conversión documental (sin volver a consultar SEDIA):

```bash
public-grants classify-objects
public-grants sync --stage process
```

La primera operación actualiza MIME, formato detectado y procedencia de detección. Las páginas HTML genéricas y los formatos no compatibles permanecen en el almacén, se registran como excluidos y no entran en la fragmentación.

Ejemplo de flujo en terminal:

```text
[2026-12-08 10:11:12] acquire: api_started · CONVOCATORIA-123
[2026-12-08 10:11:13] acquire: metadata_retrieved · CONVOCATORIA-123
[2026-12-08 10:11:13] acquire: document_download_started · CONVOCATORIA-123
[2026-12-08 10:11:14] acquire: document_downloaded · CONVOCATORIA-123 · size_bytes=2457600
[2026-12-08 10:11:14] acquire: progress · processed=1 · total=1 · pending=0
```

`acquire` consulta las fuentes solo para la selección explícita. `sync` procesa
localmente lo ya adquirido. No se adquiere ni procesa corpus al abrir Streamlit.

## Pruebas

```sh
.venv/bin/python -m pytest -q
```

La suite unitaria usa transportes y proveedores simulados. Las pruebas bajo
`tests/integration/` consultan servicios reales y son opcionales; no forman parte
del comando anterior salvo selección explícita.
