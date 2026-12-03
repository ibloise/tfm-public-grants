# Resultados de pruebas — RAG-007-FIX

- Comando: `.venv/bin/python -m pytest -q -rs`
- Estado final: **351 passed, 7 skipped, 0 failed**.
- Duración: **13,98 s**.
- Los 7 skips son integraciones HTTP externas condicionadas a `TFM_INTEGRATION=1`.
- Suite ordinaria ejecutada en `.venv`; no requiere Ollama, GPU ni Internet.
- Pruebas focalizadas finales: `.venv/bin/python -m pytest tests/test_rag007.py tests/test_extraction.py -q` — **47 passed** (incluye 27 casos de RAG-007).

No se ejecutaron pruebas de integración externa.
