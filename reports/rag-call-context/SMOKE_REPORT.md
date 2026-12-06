# Smoke de ámbito de convocatoria

- Fecha de ejecución: 2026-12-05.
- Contexto: `call-context-v1`.
- Clasificación: `call-applicability-v1`.
- Recuperador: SQLite FTS5/BM25; máximo 30 candidatos por caso.
- Ejecutados: 5 pares (4 SEDIA y 1 BDNS); bundles de hasta 12 evidencias.
- LLM: no invocado. Generación de embeddings: no realizada. Índices: no reconstruidos.

| Fuente | Convocatoria | Campo | Candidatos | Seleccionadas | Resultado puntual |
|---|---|---|---:|---:|---|
| SEDIA | `HORIZON-HLTH-2027-03-TOOL-08` | `expected_grants` | 30 | 12 | El bundle incluye un extracto literal de la fila/objeto del topic; chunk padre `dd59de4780c580fc1312728aa63534d7a1769bacabe35eefa3e6e00b4d0d7287`. |
| SEDIA | `HORIZON-CL6-2027-02-FARM2FORK-01` | `topic_budget` | 30 | 12 | Contexto de topic y call superior diferenciados. |
| SEDIA | `HORIZON-MISS-2027-05-SOIL-02-two-stage` | `eligible_entity_types` | 30 | 12 | Se conservan candidatos específicos y de condiciones generales. |
| SEDIA | `HORIZON-CL2-2027-01-TRANSFO-05` | `project_duration` | 30 | 12 | Contexto de topic y call superior diferenciados. |
| BDNS | `945390` | `total_budget` | 30 | 12 | Se ejecuta sin imponer la estructura topic/call de Horizon. |

En el caso principal, la recuperación por identidad encontró 118 candidatos antes del límite final; los 30 devueltos se clasificaron como específicos del objetivo (16), condiciones generales (1), call superior/general (2) o desconocidos (11). Ninguno de esos 30 se clasificó inequívocamente como otro topic. La prueba unitaria cubre la exclusión de esa categoría cuando el ámbito estructural sí es concluyente. El fingerprint del bundle producido por el smoke fue `2f4e46857dd8b2f88b3eefed91989656d27d305d1e93d7a3de372214da55019b`.

La recuperación de identidad demuestra que el contenido del objetivo está disponible en los chunks indexados y puede llegar al bundle. No establece por sí sola que toda la información necesaria exista en el corpus ni valida la aplicabilidad semántica de cada candidato. El smoke se reproduce con:

```bash
.venv/bin/python scripts/rag_call_scope_smoke.py
```
