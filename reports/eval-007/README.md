# EVAL-007

Consolidación reproducible de EVAL-002-FINAL, EVAL-003, EVAL-004A/FIX, EVAL-005B y EVAL-006. No se ejecutaron candidatos, clasificadores, investigadores, embeddings ni Astra. El juez semántico fue Luna por Codex CLI: 15 llamadas efectivas dentro del presupuesto de 24; se preservan 18 intentos, incluidos errores de conectividad del sandbox y un contrato de salida corregido.

El informe listo para memoria está en `results-for-thesis.md`, `discussion-for-thesis.md` y `limitations.md`. Las tablas de salida son CSV y `figures/` contiene PNG/SVG y datos reproducibles en el script. `human-review.xlsx` tiene 12 unidades y celdas vacías; la correspondencia ciega está en `human-review-manifest.json`.

Reproducir métricas sin inferencias: `.venv/bin/python scripts/evaluate_eval007.py --deterministic`. Tras revisión humana, incorporar valoraciones con `.venv/bin/python scripts/evaluate_eval007.py --import-human reports/eval-007/human-review.xlsx`; este comando no vuelve a llamar jueces ni candidatos.

EVAL-006 es una evaluación condicionada por componente; no equivale a una comparación end-to-end. E05/E06 se excluyen del juicio de elegibilidad por referencia incongruente. El piloto de EVAL-004 no se extrapola a los 960 pares. No se selecciona ganador.
