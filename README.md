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

Requiere Python 3.13 o posterior, Git y acceso a las fuentes BDNS/SEDIA durante
la adquisición. Para preparar e investigar el corpus se necesitan además
Docling, Sentence Transformers, una GPU CUDA compatible y Ollama. El modelo
configurado para verificación (`gpt-6-luna`) se ejecuta mediante Codex CLI y
requiere que esa herramienta esté instalada y autenticada.

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -e '.[test]'
.venv/bin/python -m pip install -e '.[documents,embeddings]'
.venv/bin/public-grants init
```

Los extras instalan el procesador PDF/DOCX (Docling) y Sentence Transformers.
PyTorch debe disponer de soporte CUDA compatible con la GPU y el controlador
instalados; compruebe la instalación con `nvidia-smi` y con el runtime de
PyTorch (`.venv/bin/python -c "import torch; print(torch.cuda.is_available())"`).
La aplicación exige CUDA para embeddings y no cambia silenciosamente a CPU.

Instale Ollama siguiendo las instrucciones oficiales de su sistema y deje el
servicio disponible. Descargue y cargue el modelo local usado por los roles de
clasificación, orquestación, investigación y cumplimiento:

```bash
ollama pull qwen3.5:9b
ollama run qwen3.5:9b 'Responde únicamente: GPU_OK'
ollama ps
```

`ollama ps` permite comprobar que el modelo está cargado. La aplicación requiere
que Ollama confirme identidad, ejecución íntegra en GPU y el contexto solicitado
(8192 tokens en los roles principales); si no puede confirmarlo, detiene la
inferencia. Cierre o descargue otros modelos si impiden cargarlo con esos
requisitos. Para el rol de verificación, instale e inicie sesión en Codex CLI;
`gpt-6-luna` está configurado en `config/application.yaml`.

El modelo de embeddings también está fijado en `config/application.yaml` como
`intfloat/multilingual-e5-small`, en una revisión concreta. La configuración
establece `allow_download: false`: descárguela una vez a la caché local de
Hugging Face antes de indexar. Tras instalar los extras, puede hacerlo así:

```sh
.venv/bin/hf download intfloat/multilingual-e5-small \
  --revision d2648e288f5fe1641aeab663a7fa6d1f0d1daff2
```

La indexación y la búsqueda vectorial necesitan ese modelo y CUDA. Si `hf`
no está disponible en el entorno, actualice `huggingface_hub` dentro del
entorno virtual y repita la descarga.

## Preparar el entorno de investigación

El orden es: declarar el corpus, inicializar el almacén, adquirir las
convocatorias del manifiesto, preparar sus documentos e índices y comprobar que
el resultado quedó listo. `config/corpus.yaml` es la selección de adquisición:
incluye identificadores explícitos de SEDIA y BDNS. Revíselo y edítelo para
añadir o quitar convocatorias antes de adquirir. El manifiesto solo limita lo
que se adquiere; no oculta del catálogo ni de las búsquedas convocatorias que ya
estén guardadas.

`config/application.yaml` define la base SQLite y el almacén (`data/`), modelos,
límites, procesamiento, fragmentación y recuperación. Ajuste esos valores solo
si cambia el entorno o el perfil deseado. Los siguientes comandos se ejecutan
desde la raíz del repositorio y usan por defecto ambos YAML:

```sh
.venv/bin/public-grants init
.venv/bin/public-grants acquire --source sedia
.venv/bin/public-grants acquire --source bdns
.venv/bin/public-grants sync
.venv/bin/public-grants status
.venv/bin/public-grants check
.venv/bin/python -m streamlit run src/public_grants/ui/streamlit_app.py
```

`init` crea la base y el esquema vacío. `acquire` consulta la fuente y guarda
los metadatos y documentos de los identificadores seleccionados. Ejecute una
vez por fuente habilitada; puede limitar la operación con `--source` o `--id`.
La adquisición puede tardar y requiere conexión a las fuentes oficiales.

`sync` procesa localmente lo adquirido: convierte documentos, los fragmenta,
crea el índice léxico y vectorial, caracteriza convocatorias e indexa el
catálogo. Es una operación incremental y puede reanudarse; la primera ejecución
puede tardar y usar la GPU para embeddings e inferencia. `status` resume el
estado del corpus y `check` informa de problemas de preparación o integridad.
Revise sus resultados y resuelva errores antes de investigar. Después abra
Streamlit; la interfaz utiliza el mismo catálogo, índices y servicios y no
adquiere ni prepara datos por sí sola.

Para probar primero qué seleccionaría el manifiesto sin consultar las fuentes o
preparar datos, use `--dry-run`, por ejemplo:

```sh
.venv/bin/public-grants acquire --dry-run
.venv/bin/public-grants sync --dry-run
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
PYTHONPATH=scripts .venv/bin/python -m pytest -q -m 'not integration'
```

La suite ordinaria usa transportes y proveedores simulados. Para medir también
la cobertura de líneas y ramas, instala `pytest-cov` en el entorno de pruebas y
añade `--cov=src/public_grants --cov-branch`. Las pruebas de
`tests/integration/` consultan servicios reales y requieren una ejecución
explícita con `TFM_INTEGRATION=1`.
