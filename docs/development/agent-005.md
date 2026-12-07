# AGENT-005 · Interfaz conversacional y evaluación reproducible

## Iniciar la aplicación

Instala el extra opcional de Streamlit si aún no está instalado:

```bash
pip install -e '.[review]'
```

Desde la raíz del repositorio:

```bash
streamlit run scripts/review_experiments.py
```

El asistente es la pantalla inicial. El explorador, las evaluaciones documentales, la elegibilidad y las vistas experimentales siguen accesibles desde la navegación lateral. La aplicación no carga modelos al abrirse: el proveedor se inicializa al enviar un mensaje. Las conversaciones se guardan bajo `reports/agent-004/conversations/` y se excluyen del control de versiones.

Opcionalmente, configura los directorios locales antes de iniciar:

```bash
export PUBLIC_GRANTS_CORPUS="$PWD/corpus_exp001"
export AGENT001_OUTPUT="$PWD/reports/agent-001"
export AGENT002_OUTPUT="$PWD/reports/agent-002"
export AGENT003_OUTPUT="$PWD/reports/agent-003"
```

## Ejecutar un escenario reproducible

Lista los escenarios disponibles sin iniciar proveedores:

```bash
python scripts/agent_005_scenarios.py --list
```

Ejecuta un escenario cuando se autorice la evaluación experimental. Los escenarios documentales necesitan un identificador de convocatoria:

```bash
python scripts/agent_005_scenarios.py --scenario iterative-eligibility --source sedia --call-id CALL_ID
```

El runner acepta `--orchestrator`, `--evaluator`, `--verifier`, `--assessor`, `--search-profile`, `--max-iterations` y `--corpus`. Guarda cada turno en `reports/agent-005/runs/`; para reanudar, usa el identificador que muestra el comando:

```bash
python scripts/agent_005_scenarios.py --resume RUN_ID
```

Un paquete legible de la conversación se crea al terminar. También se puede preparar desde el asistente y descargar como ZIP. Contiene `REPORT.md`, mensajes y referencias, perfil y versiones, resultados de búsqueda, requisitos, verificaciones, elegibilidad, evidencias citadas, métricas y configuración efectiva. Los logs técnicos completos permanecen fuera del paquete de revisión.

## Modelo de ejecución

Configuración inicial: Qwen para orquestación, extracción documental y cumplimiento; Luna para verificación; índice enriquecido Qwen para búsqueda. Si no está disponible el índice enriquecido, la aplicación selecciona baseline e informa del fallback. La pantalla muestra las opciones configuradas; cada turno registra además la identidad efectiva devuelta por el proveedor.

El estado de cada turno persiste como `pending`, `running`, `completed`, `partial`, `interrupted` o `failed`. Los turnos fallidos se pueden reintentar sin añadir de nuevo el mensaje de usuario. Los resultados se asocian al turno que los produjo y las acciones quedan en un log separado del registro de inferencia.

## Verificación de desarrollo

Las pruebas de AGENT-005 utilizan proveedores y servicios simulados. No se ejecutan escenarios piloto durante el desarrollo. Las inferencias reales requieren lanzar explícitamente la aplicación y enviar mensajes, o ejecutar el runner.
