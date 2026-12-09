# Resultado de la consolidación

## 1. Resumen

La implementación se registró en `4dd540f`. La intervención parte de `39b0586` en `refactor/auditoria-global`. Se separaron las operaciones de adquisición y preparación de las consultas. Los agentes tienen almacenes y herramientas propios. CLI y Streamlit ejecutan sus operaciones a través de ApplicationService. El trabajo se hizo con proveedores simulados y bases temporales, salvo el inventario de solo lectura de la base operativa.

## 2. Arquitectura resultante

| Flujo | Responsabilidades |
|---|---|
| Corpus | CorpusPipeline coordina. CorpusAcquisition conserva capturas y originales. DocumentPreparation genera representaciones y fragmentos. CorpusIndexing actualiza índices. |
| Consulta | CorpusRetrieval posee las consultas y las reglas compartidas de identidad de índices. KnowledgeService recibe el recuperador y el almacén, sin depender de un pipeline de adquisición. |
| Conversación | assistant/service.py ensambla el turno, store.py persiste, context.py proyecta la memoria dentro del presupuesto y tools.py ejecuta las acciones. |
| Investigación | investigation/service.py gestiona vigencia y reutilización, store.py persiste y tools.py registra el progreso. El controlador aplica las acciones permitidas en cada fase. |
| Elegibilidad | EligibilityService separa la verificación por requisito de la evaluación frente al perfil. decision.py consolida los resultados. |
| Presentación | ApplicationService compone el runtime y expone las operaciones. ui/chat.py contiene la presentación conversacional. Streamlit y CLI delegan en la aplicación. |

## 3. Componentes simplificados

Las dos implementaciones ToolSupport se integraron con sus herramientas. El contexto del turno vincula explícitamente el mensaje de usuario y el identificador de ejecución. Se eliminaron los fallbacks de acciones e inferencias a archivos sin consumidores operativos. Las consultas de historial de acciones de investigación filtran por identidad en SQLite antes de cargar los resultados. Las dos consultas documentales comparten la definición de captura vigente. La carga de procedencia consulta la vigencia una vez por convocatoria en cada llamada. La firma de los hashes y el formato de IDs se conservan en persistence/identity.py. El benchmark importa el corpus sintético de soporte y dejó de importar un módulo de pruebas.

## 4. Indicadores de lectura

| Indicador | Base | Resultado |
|---|---:|---:|
| Líneas de corpus/pipeline.py | 3377 | 811 |
| Líneas de assistant/controller.py | 499 | 268 |
| Líneas de assistant/service.py | 460 | 64 |
| Líneas de investigation/service.py | 401 | 172 |
| Líneas de la entrada Streamlit | 962 | 671 |
| Clases de soporte heredadas por las herramientas | 2 | 0 |
| Referencias directas de la UI a app.sessions o app.pipeline | 10 | 0 |

Las líneas describen el tamaño de los puntos de entrada. Parte del código reside ahora en módulos especializados. La reducción de acoplamiento se comprueba por la desaparición de las dependencias de lectura sobre el pipeline y de la interfaz sobre los almacenes.

## 5. Validación

| Punto de control | Resultado |
|---|---|
| Referencia inicial | 141 aprobadas, 7 omitidas, 42,28 s |
| Extracción de recuperación y cableado | 141 aprobadas, 7 omitidas, 42,72 s |
| Almacenes, herramientas, contexto y elegibilidad | 22 pruebas de servicios e interfaz aprobadas |
| Migración de consumidores | 14 pruebas de interfaz y CLI aprobadas |
| Suite de entrega | 143 aprobadas, 7 omitidas, 57,18 s |

Benchmark sintético de 31.705 fragmentos y 367.957 ocurrencias con vectores de 384 dimensiones. Todos los intentos devolvieron 10 resultados.

| Variante | Tiempo por consulta, s | Incremento inicial de RSS, MiB | Crecimiento posterior, MiB |
|---|---|---:|---|
| Base sin filtro | 6,011 / 5,976 / 7,549 | 8,5 | 0,4 / 0,1 |
| Refactor sin filtro | 5,940 / 8,252 / 6,556 | 9,4 | 0,2 / 0,1 |
| Refactor con filtro | 3,854 / 3,663 / 3,532 | 15,8 | 4,2 / 1,3 |

Comandos reproducibles desde la raíz con `.venv/bin/pytest -q` y `.venv/bin/python scripts/benchmark_document_search.py [--scoped]`. Tres repeticiones sirven como control de escala. No permiten atribuir a la refactorización una mejora de latencia.

## 6. Invariantes

- Los tests de persistencia, preparación incremental y procesamiento comprueban integridad referencial, deduplicación, reanudación, hashes y reutilización de índices.
- Los tests de corpus comprueban orden y puntuación RRF, identificación exacta, condiciones generales, tablas, ámbito desconocido, exclusión y expansión. La prueba de escala comprueba consultas y RSS tanto globalmente como para una convocatoria.
- Los tests de servicios comprueban presupuestos efectivos, fases, redundancia, hallazgos sustentados, estados parciales y reutilización. Los tests de interfaz comprueban referencias conversacionales y procedencia, perfil versionado, turnos y reintentos, carga diferida y exportación.
- Los tests de elegibilidad ejercitan verificación documental, reutilización, perfil explícito y cumplimiento desconocido. Las peticiones siguen usando los modelos, prompts y parámetros configurados.
- La inspección operativa de solo lectura encontró revisión Alembic `0009_document_format_classification`, 60 convocatorias, 127 objetos, 232 representaciones, 31.705 fragmentos, 367.957 ocurrencias y 31.705 embeddings. Se mantuvieron el esquema y el flujo de escritura incremental. El control de identidad se realizó con fixtures y recuentos, sin recalcular hashes de todos los archivos del corpus operativo.

## 7. Defectos preexistentes corregidos

Una búsqueda con candidatos vigentes que pertenecen todos a otra convocatoria intentaba insertar una lista vacía con una sentencia SQL que requiere un parámetro. La ampliación de la prueba de aplicabilidad reprodujo el ProgrammingError de SQLite. La tabla de candidatos se crea únicamente cuando hay IDs incluidos. La consulta devuelve una lista vacía y conserva las métricas de exclusión.

## 8. Limitaciones y riesgos

- La comparación de aplicabilidad entre códigos completos de distintos años que comparten familia y número sigue siendo una limitación. Resolverla cambiaría la recuperación experimental y requiere casos de corpus que fijen cuál es el ámbito inequívoco.
- Los tests cubren reintentos conversacionales e interrupción de sincronización. Falta una caracterización específica del corte entre la persistencia de una inferencia de investigación y la escritura de su acción en SQLite.
- Las pruebas live y las inferencias reales quedaron fuera de la validación. Los resultados acreditan contratos, trazabilidad y comportamiento simulado. La calidad documental con los modelos reales sigue sujeta a evaluación experimental.

## 9. Revisión final de legibilidad y contratos

- Ruff 0.13.3 uniformó el formato de `src/` y `alembic/`. Se revisaron imports, símbolos sin definir y variables sin uso. La comparación del AST de las migraciones confirmó que sus operaciones conservan la misma estructura.
- ChatController delega la validación y el cierre de una respuesta en un método con un contrato explícito. Sus contadores de intentos viven en una dataclass. InvestigationController separa las transiciones de fase del registro y la ejecución de cada acción. Los límites conservan sus valores y los esquemas de salida se mantienen.
- Las etapas de CorpusPipeline y la búsqueda documental exponen parámetros explícitos. Los filtros de convocatoria se comparten mediante TypedDict. Las herramientas de conversación e investigación declaran los argumentos principales de consulta y evidencia.
- DocumentPreparation depende de la configuración, las sesiones, el almacén y el procesador. La preparación y la recuperación comparten el cálculo de la huella de procesamiento, con los mismos datos y la misma serialización.
- Se eliminaron parámetros, contadores y un acceso al bloqueo que carecían de consumidores. Los campos que alimentan las trazas se conservan.

### Corrección documental comprobada

Las pruebas reprodujeron que un tema de 2026 con la misma familia y número que el de 2027 se marcaba como aplicable. La corrección considera el año cuando aparece en ambos identificadores Horizon. Las menciones abreviadas siguen siendo válidas cuando el año no figura en el encabezado. La prueba cubre encabezados, contexto de tabla y el caso abreviado. La versión de la política cambia para que las investigaciones previas puedan seguir consultándose y las nuevas se evalúen con el criterio corregido. El cambio no toca embeddings, fragmentos ni índices.

### Verificación

`ruff format --check src alembic` y `ruff check src --select F401,F841,F821,I` pasaron. Se verificaron también los AST de los prompts declarados como constantes. La suite final se ejecutó con `.venv/bin/pytest -q`. Resultado final de pytest: 146 aprobadas y 7 omitidas en 55,47 s.
