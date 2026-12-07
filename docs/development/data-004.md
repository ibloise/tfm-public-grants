# DATA-004 — Interfaz operativa unificada

## Resultado

La aplicación presenta el catálogo operativo completo, prepara conversaciones persistentes, consulta el estado de preparación documental y ofrece actividad y exportación de revisión. La interfaz usa `ApplicationService`, `KnowledgeService`, `OperationalPipeline`, `SQLConversationStore`, `run_turn()` y los servicios operativos de elegibilidad y modelos. Las vistas no implementan SQL de negocio ni mantienen una copia persistente del catálogo.

El punto de entrada experimental `scripts/review_experiments.py` redirige a la interfaz única. La aplicación no lee `reports/`, `corpus_exp001`, pilotos, ni bases de datos históricas.

## Puesta en marcha

Instalar el proyecto y arrancar Streamlit desde la raíz:

```bash
python -m pip install -e ".[test]"
streamlit run src/public_grants/streamlit_app.py
```

El primer arranque inicializa el esquema vacío y los directorios configurados. No adquiere datos, no procesa documentos y no carga modelos. Para ejecutar búsquedas vectoriales interactivas hay que instalar el extra `embeddings` y disponer localmente del modelo fijado; la búsqueda falla explícitamente si el dispositivo efectivo no cumple `application.yaml`.

La configuración operativa es `config/application.yaml`. La selección de adquisición se declara en `config/corpus.yaml`; cada fuente puede activarse y usar `selection.mode: explicit` con una lista de identificadores. Cambiar el manifiesto restringe las adquisiciones futuras, pero no oculta ni elimina convocatorias ya incorporadas. La recuperación no consulta el manifiesto.

Las operaciones de la sección **Gestión del corpus** requieren confirmación. `Adquirir ahora` consulta únicamente los identificadores del manifiesto. `Sincronizar corpus local` ejecuta etapas locales sin llamadas a las APIs. `Comprobar integridad y cobertura` inspecciona el estado operativo. Los servicios mantienen un bloqueo común para impedir operaciones concurrentes del pipeline.

Para operar desde CLI, los comandos disponibles son:

```bash
public-grants init
public-grants acquire
public-grants sync
public-grants status
public-grants check
```

La reconstrucción posterior del corpus real debe hacerse de forma explícita: revisar `config/corpus.yaml`, ejecutar `public-grants acquire`, después `public-grants sync`, y comprobar el resultado con `public-grants status` y `public-grants check`. DATA-004 no ha descargado ni incorporado el corpus real.

## Interfaz

- **Asistente:** crea y recupera conversaciones, muestra mensajes, perfiles versionados, progreso, referencias, recomendaciones, investigaciones y evaluaciones. Permite reintentar un intento fallido o interrumpido manteniendo el mensaje original. Cada reintento queda como intento separado del mismo turno lógico y el bloqueo por conversación evita ejecuciones simultáneas.
- **Convocatorias:** explora y pagina el catálogo, filtra por fuente, programa y temporalidad, busca por texto o mediante el servicio híbrido, y permite acceso directo por identificador incluso para registros históricos. Las fichas muestran metadatos, caracterización compatible o fallback oficial, cobertura, documentos, capturas, representaciones, fragmentos e investigaciones.
- **Gestión del corpus:** expone cobertura por fuente y convocatoria, errores registrados, manifiesto, previsualización, adquisición confirmada, sincronización local y controles de integridad.
- **Actividad y evaluación:** consulta turnos, acciones, inferencias, estados, errores, latencias y métricas agregadas por turno e investigación vinculada a la conversación.
- **Configuración:** muestra rutas efectivas, perfil de embeddings, modelos por función y límites de inferencia. Los nombres de modelo se actualizan en el YAML central.

Las evidencias y documentos se consultan desde la base unificada y el almacén local; visualizar una evidencia no vuelve a consultar su fuente externa. La exportación ZIP deriva su contenido de SQLite y del almacén documental e incluye el informe, mensajes, perfil, búsquedas, recomendaciones, requisitos, verificaciones, elegibilidad, evidencias, acciones, métricas, configuración y snapshot de identidad documental.

## Correctivos de integración

- Los turnos admiten intentos y reanudación sin duplicar el mensaje de usuario. Un turno parcial no se marca como completado.
- La huella documental se calcula por convocatoria a partir de captura y cobertura relevantes, referencias, hashes, representaciones utilizadas y configuración de procesamiento/fragmentación; no incorpora generaciones globales del índice ni timestamps aislados.
- La reutilización de inventarios comprueba alcance, modelo efectivo, prompt/contrato, configuración, estado y suficiencia. La verificación documental reutilizable continúa separada de la evaluación del perfil.
- El adaptador de conversación conserva los filtros temporales explícitos y registra los solicitados y efectivos; el comportamiento predeterminado solo se añade cuando el usuario no indicó filtros.
- El servicio de modelos y el controlador comparten los límites de contexto y salida, registran preflight fallido y evitan inferencias reales en las pruebas.
- El contexto compacto de convocatorias usa el resumen de caracterización compatible y conserva fallback a la descripción oficial.
- Las ejecuciones de elegibilidad evitan duplicar registros de inferencia cuando el proveedor operativo ya registra la traza.

## Pruebas

La prueba integral sintética construye el corpus usando adaptadores y proveedores simulados, ejecuta conversación, reintento, investigación, evaluación y exportación sobre la base unificada. La suite no requiere APIs, modelos ni documentos reales:

```bash
PYTHONPATH=src python -m pytest -q --ignore=tests/integration
```

Los tests sintéticos usan bases temporales. Las pruebas opcionales bajo `tests/integration` quedan excluidas porque pueden acceder a servicios externos; no se ejecutaron. La suite informó además tres pruebas omitidas en `tests/test_rag_chunking.py` y `tests/test_rag_retrieval.py` porque `docling_core` no está instalado en este entorno. No se cargaron modelos ni se realizó inferencia real.

## Limitaciones

- El corpus real no se ha adquirido. La preparación visible refleja únicamente los datos presentes en la base operativa.
- La UI muestra las etapas y acciones persistidas; la telemetría solo puede desglosarse hasta donde las herramientas registran una inferencia o acción individual.
- El modelo de embeddings no se descarga automáticamente. Su uso requiere el artefacto local compatible con la revisión configurada y el dispositivo indicado.
- La sincronización puede ser costosa y se ejecuta en el proceso de Streamlit tras confirmación; no hay workers externos, de acuerdo con la arquitectura local.

DATA-004 termina aquí. La reconstrucción del corpus real y el trabajo posterior pertenecen a DATA-005.
