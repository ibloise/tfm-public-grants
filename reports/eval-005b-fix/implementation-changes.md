# Cambios de implementación

- `src/public_grants/llm/providers.py`: respeta objetos JSON Schema abiertos en Codex CLI. Para el transporte se usa JSON serializado en los slots abiertos; se restaura antes de validar contratos. Las trazas incluyen schema/transporte y argumentos restaurados.
- `src/public_grants/assistant/contracts.py`: normaliza filtros opcionales vacíos; mantiene selección exacta para identificadores oficiales y rechazo ante identificadores inválidos. Contrato `arguments` abierto explícito.
- `src/public_grants/investigation/contracts.py`: contrato de argumentos abierto explícito.
- `src/public_grants/assistant/context.py` y `controller.py`: instrucciones de delegación de elegibilidad por requisito y selección explícita; no se introdujo lógica determinista de intención.
- `src/public_grants/investigation/controller.py` y `tools.py`: contexto de inventario más útil, alternativas después de bucle exacto sin progreso, y status parcial cuando el investigador queda bloqueado; presupuesto sin ampliar.
- `src/public_grants/llm/runtime.py`: trazabilidad de parámetros/esquemas y restauración del transporte.
- `scripts/run_conversation_benchmark.py`: verificación idempotente de las representaciones congeladas sin inferir embeddings, entradas/salidas configurables, estados parciales y validación de fingerprints.
- `scripts/smoke_agent_action_providers.py` y pruebas específicas: verificación sintética de los contratos reales para Qwen/Luna.

No se cambiaron corpus, caracterizaciones, retrieval config, parámetros híbridos, preguntas ni referencias. No se hizo llamada Astra, inferencia de clasificación ni cálculo de embeddings documentales.
