# AGENT-006-FIX — Estabilización conversacional

## Cambios de contrato

- El registro de cada conversación mantiene un `reference_registry` persistente. `C001` identifica una convocatoria por `(fuente, identificador oficial)` durante toda la conversación; las búsquedas posteriores enlazan sus nuevos resultados a la misma referencia. `E001` identifica evidencia por `(evaluation_id, evidence_id)`, por lo que IDs documentales locales iguales de evaluaciones distintas no colisionan. Los artefactos conservan sus identificadores y procedencia técnica originales.
- Las acciones nuevas usan `call_ref` y `references: ["C001", "E001"]`. Python resuelve las referencias y valida que pertenezcan a la conversación y al resultado/evaluación correctos. Las referencias históricas en formato objeto `result_id/source/call_id/evaluation_id/evidence_ids` continúan aceptándose. No se reescriben conversaciones ni resultados históricos.
- Una respuesta con referencias parcialmente inválidas conserva las válidas, registra el error y recibe un intento acotado de reparación con referencias válidas. Si falla de nuevo, el turno queda `partial` con un aviso visible; las referencias correctas no se descartan.
- La compactación de búsquedas reduce resúmenes y temáticas antes de omitir candidatos. Conserva IDs conversacionales, identificadores oficiales, títulos, fuente, fechas y estado temporal; declara `omitted_candidates`. `get_call` y `read_previous_result` permiten recuperar información focalizada.
- Las búsquedas ya no generan recomendaciones. El orquestador declara `recommended_refs` en `respond`; solo esas convocatorias se registran como recomendadas. Las recomendaciones heredadas del top automático se muestran/exportan como histórico, sin tratarlas como selección explícita.
- El perfil distingue `explicit`, `inferred`, `unknown` y `hypothetical`. Los evaluadores reciben solo datos `explicit`. El prompt requiere guardar primero declaraciones explícitas sobre país, entidad y actividad, sin inferir otros requisitos.

## Búsqueda híbrida y temporal

La consulta vectorial conserva el texto exacto del usuario. La consulta léxica elimina palabras vacías frecuentes en español e inglés, manteniendo acrónimos y tokens con dígitos. `CallSearchService` permite ajustar `lexical_weight`, `semantic_weight` y `rrf_k`; la configuración de referencia sigue siendo 1, 1 y 60. Cada candidato registra consulta, puntuaciones y posiciones por recuperador y score RRF.

Los filtros temporales se aplican antes de asignar posiciones léxicas y semánticas. `temporal` admite `active`, `open`, `upcoming`, `unknown`, `closed`, `cancelled` y `any` (`historical` también es alias). La búsqueda ordinaria usa `active`: incluye estados `open`, `upcoming` y `unknown`, y excluye `closed` y cancelaciones oficiales. Para consultas históricas o de una convocatoria concreta, solicitar `temporal: "any"`. El orquestador recibe la fecha local actual como referencia.

Se conservan los campos BDNS `fechaInicioSolicitud`, `fechaFinSolicitud`, `textInicio`, `textFin` y `abierto`; `abierto` queda como indicador de plazo indefinido y por sí solo no acredita vigencia actual. SEDIA usa apertura, cierre y estado oficial disponibles. Las fechas relativas se conservan como texto, sin convertirlas en fechas inventadas. La normalización distingue `opening_date`, `closing_date`, textos de plazo, estado oficial, procedencia e incertidumbre.

La ampliación del índice SQLite de convocatorias es no destructiva: `ensure_schema()` añade columnas temporales si no existen. Los perfiles de búsqueda históricos y el índice RAG documental no se reconstruyen. Las puntuaciones y posiciones actuales son diagnósticas; no demuestran una mejora de calidad frente a la ponderación de referencia.

## Observabilidad y exportación

Las acciones persisten argumentos, resultados compactos, estado, errores y latencia. Las métricas separan errores reparados, errores terminales y turnos parciales/fallidos/interrumpidos; también recogen omisiones de candidatos y motivo de finalización. `actions.jsonl` se incluye en el ZIP de conversación para reconstruir las acciones sin los logs completos. Los logs de inferencia existentes mantienen tokens e identidad del proveedor.

## Verificación sin inferencias reales

Desde la raíz del repositorio:

```bash
.venv/bin/python -m pytest -q tests/test_agent001.py tests/test_agent004.py tests/test_agent005.py
```

Las pruebas usan proveedores/embeddings simulados; no cargan ni descargan modelos. Para una repetición conversacional manual posterior, arranca la interfaz con:

```bash
.venv/bin/streamlit run scripts/review_experiments.py --server.address 127.0.0.1
```

En la interfaz, crea una conversación nueva, busca convocatorias, continúa citando las referencias `C...` mostradas por el asistente y, si hay una investigación documental, cita `E...`. Comprueba en la exportación `actions.jsonl`, `metrics.json`, `search_results.csv` y `evidence.jsonl`. Una validación semántica real requiere ejecutar consultas con los modelos y no forma parte de estas pruebas.

## Sincronización incremental del corpus

Para revisar cobertura y detectar altas pendientes, conservando el índice RAG y las convocatorias previas:

```bash
.venv/bin/python scripts/agent_001.py status --corpus corpus_exp001 --coverage
.venv/bin/python scripts/agent_001.py sync --corpus corpus_exp001 --dry-run
```

Después de adquirir nuevas convocatorias BDNS con el flujo de adquisición habitual del repositorio, sincronizar los índices:

```bash
.venv/bin/python scripts/agent_001.py sync --corpus corpus_exp001
.venv/bin/python scripts/agent_001.py status --corpus corpus_exp001 --coverage
```

La operación es idempotente y vuelve a generar embeddings solo para representaciones nuevas o modificadas. El runtime debe confirmar CUDA antes de inferir embeddings. No se necesita clasificar con LLM para que una convocatoria quede indexada: el perfil enriquecido usa los datos originales como fallback. Para inspeccionar qué clasificaciones necesitarían generación, sin iniciar proveedor ni inferir:

```bash
.venv/bin/python scripts/agent_001.py classify-corpus --corpus corpus_exp001 --model qwen --dry-run
```

Si se decide actualizar clasificaciones con el modelo, ejecutar `classify-corpus` sin `--dry-run`; admite `--source bdns`, `--id ID` repetible y `--limit N`. No se repite el piloto. La sincronización del índice baseline y los perfiles operativos no modifica los perfiles experimentales históricos.
