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

`acquire` consulta las fuentes solo para la selección explícita. `sync` procesa
localmente lo ya adquirido. No se adquiere ni procesa corpus al abrir Streamlit.

## Pruebas

```sh
.venv/bin/python -m pytest -q
```

La suite unitaria usa transportes y proveedores simulados. Las pruebas bajo
`tests/integration/` consultan servicios reales y son opcionales; no forman parte
del comando anterior salvo selección explícita.
