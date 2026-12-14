# EVAL-006 — evaluación directa por componentes

## Alcance

EVAL-006 invoca los servicios operativos de catálogo, investigación y elegibilidad directamente. D es una medición del recuperador; R y E son resultados condicionados a una convocatoria ya identificada; M es exploratorio end-to-end con el asistente local. Por ello, estos resultados no son comparables como tasa end-to-end con EVAL-005B-FIX2. No se realizó puntuación de calidad semántica; corresponde a EVAL-007.

Se conservaron los 20 identificadores, caracterizaciones, 30 escenarios, referencias, perfiles y rúbrica. La verificación previa registró 23/23 hashes coincidentes, incluidas las entradas y la caché histórica de Astra. No se hicieron llamadas a Astra, inferencias de clasificación ni embeddings documentales nuevos. Las únicas consultas vectoriales generaron embeddings de consulta con el proveedor operativo.

## Ejecución efectiva

- **D:** 6/6 consultas procesadas; se guardaron rankings léxico, semántico e híbrido hasta top 10. Se conservan además seis intentos iniciales fallidos por no inicializar el proveedor de embeddings; al inicializarlo en el ejecutor, las seis consultas finalizaron correctamente.
- **R:** 24/24 resultados efectivos. A: 4 completos y 8 parciales. C: 4 completos, 6 parciales y 2 interrumpidos por `codex_tool_use`. El resultado parcial o interrumpido se conserva y no se reintentó por calidad. Hay 263 acciones de R persistidas (A: 138; C: 125), con argumentos, estado, progreso y bucles. Las evidencias y procedencias están exportadas por separado.
- **E:** se crearon 8 inventarios documentales (4 por configuración) y cada uno se reutilizó para el segundo perfil contrastado del mismo par: 8 reutilizaciones, nunca entre configuraciones. Hubo 14 evaluaciones de perfiles: A 8/8; C 6/8. C/E05 y C/E06 no llegaron a la evaluación porque el proveedor interrumpió sus inventarios. Los 54 requisitos que sí llegaron a evaluación fueron identificados, verificados y enviados a compliance: A 30 y C 24. Decisiones: A, 8 indeterminadas; C, 5 indeterminadas y 1 no elegible. No se fuerza elegibilidad positiva. El inventario E añade 77 acciones persistidas (A: 41; C: 36).
- **M:** 4 conversaciones locales, 12/12 turnos persistidos y exportados. Es un sondeo exploratorio; las trazas muestran errores del orquestador y no se interpreta como éxito funcional por el mero hecho de completar los turnos.

## Consumo y trazabilidad

Los tokens registrados en `ModelInference` suman aproximadamente 727 mil para A (incluye los turnos M) y 4,14 millones para C. Son métricas descriptivas del proveedor, no una comparación de calidad. La latencia de investigación acumulada por escenario fue 2,84 millones de ms para A y 2,04 millones para C; la latencia de proveedor, llamadas y estados está desglosada en `inference-usage.json`. Qwen ejecutó en Ollama 0.40.17 con el procesador informado como `100% GPU`; Codex CLI fue 0.177.4.

Dos intentos iniciales de R se solaparon accidentalmente durante la reanudación y SQLite rechazó escrituras concurrentes. Ambos intentos fallidos permanecen en el historial; la ejecución única posterior completó el conjunto. El ejecutor ahora utiliza un bloqueo exclusivo para evitar que vuelva a ocurrir.

## Artefactos principales

- `service-reuse-audit.md`: puntos de entrada operativos reutilizados.
- `experimental-design.md`: unidades, configuraciones y límites metodológicos.
- `execution-status.json`: estado por unidad y configuración.
- `discovery-results.jsonl` / `discovery-rankings.csv`: recuperación y rankings.
- `research-results.jsonl`, `research-evidence.jsonl`, `investigation-actions.jsonl`: investigaciones y trazas.
- `eligibility-inventories.jsonl`, `eligibility-results.jsonl`, `eligibility-requirements.jsonl`, `eligibility-verifications.jsonl`: elegibilidad y detalle por requisito.
- `conversation-results.jsonl`, `turn-results.jsonl`, `conversation-exports/`: bloque M.
- `technical-metrics.json`, `configuration-comparison.csv`, `tool-usage.json`, `inference-usage.json`, `error-analysis.json`: agregados descriptivos y errores.
- `frozen-input-verification.json`, `execution-manifest.json`, `reproducibility.json`, `evaluation-ready-manifest.json`: integridad y reproducción.

## Reanudar y exportar

Desde la raíz del repositorio:

```bash
systemd-inhibit --what=sleep --why="EVAL-006 benchmark" .venv/bin/python scripts/run_eval006.py --status
systemd-inhibit --what=sleep --why="EVAL-006 benchmark" .venv/bin/python scripts/run_eval006.py --block R --block E --block M --config A --config C --resume
.venv/bin/python scripts/run_eval006.py --export
```

No se ejecutó el bloque B. No se selecciona una configuración ganadora ni se inicia EVAL-007 en este hito.
