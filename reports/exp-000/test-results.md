# Pruebas — EXP-000

- Comando: `.venv/bin/python -m pytest -q -rs`
- Resultado final tras RAG-007-FIX: **351 passed, 7 skipped, 0 failed**.
- Duración: **13,98 s**.
- Los skips son pruebas de integración HTTP externas condicionadas a `TFM_INTEGRATION=1`.
- Suite ejecutada en `.venv`; no requiere Ollama/GPU/Internet.
- Inferencias de EXP-000: 16 solicitudes API generativas, de las cuales 5 son probes cortos de contexto/GPU. Una petición de extracción se rechazó antes de inferir por preflight. Cuatro verificaciones consumieron 4 llamadas; dos embeddings E5 sirvieron las búsquedas vectorial e híbrida.

Las llamadas de modelo quedaron guardadas con prompt/respuesta y métricas bajo `runs/`. No se reemplazaron respuestas fallidas.
