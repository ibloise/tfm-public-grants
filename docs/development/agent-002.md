# AGENT-002 — Evaluador documental iterativo

## Diseño

- `EvaluationController` decide una acción LLM por iteración, valida su contrato en Python y ejecuta únicamente las seis herramientas documentales permitidas.
- `EvaluationTools` fija el ámbito RAG a la fuente e identificador de convocatoria. Reutiliza el recuperador híbrido existente, el `CallContext`, `EvidenceSelector` y chunks vecinos del mismo documento para ampliar contexto.
- `EvaluationStore` persiste `evaluation.json`, `memory.json`, `evidence.jsonl`, `actions.jsonl`, `result.json` y un log por inferencia. Las escrituras de JSON funcional son atómicas; memoria, evidencias y acciones se guardan incrementalmente.
- El contexto se reconstruye en cada iteración con objetivo, convocatoria, memoria y resultado de herramienta reciente; no se reenvía la conversación completa. El preflight de generación detiene la evaluación en estado parcial si el contexto no cabe.
- Los hallazgos mantienen `verification_status=unverified`. AGENT-002 no emite una conclusión de elegibilidad definitiva.
- El RAG y SQLite de embeddings se abren en modo de solo lectura durante recuperación. El proveedor de embeddings local exige CUDA; Ollama se inicializa mediante la protección compartida de EXP-002 y verifica identidad/digest, GPU íntegra y contexto 8192.
- La pantalla «Evaluaciones documentales» del visor únicamente lee resultados guardados; la evaluación se lanza desde la CLI.

## Casos del piloto

Los tres identificadores especificados están presentes en `corpus_exp001`. Para comprobar resolución sin inicializar modelos:

```bash
.venv/bin/python scripts/agent_002.py evaluate --source sedia \
  --call-id HORIZON-CL5-2027-01-D1-13 \
  --objective "Investigar requisitos específicos y composición del consorcio" \
  --model qwen --max-iterations 12 --dry-run
```

Ejecución del piloto, detenerse si cualquiera de las evaluaciones queda parcial o falla:

```bash
.venv/bin/python scripts/agent_002.py evaluate --source sedia \
  --call-id HORIZON-CL5-2027-01-D1-13 \
  --objective "Investigar requisitos específicos y composición del consorcio" \
  --model qwen --max-iterations 12 && \
.venv/bin/python scripts/agent_002.py evaluate --source sedia \
  --call-id HORIZON-HLTH-2027-03-TOOL-08 \
  --objective "Determinar las condiciones de participación" \
  --model qwen --max-iterations 12 && \
.venv/bin/python scripts/agent_002.py evaluate --source sedia \
  --call-id DIGITAL-ECCC-2024-DEPLOY-NCC-06-MS-COORDINATION \
  --objective "Investigar las restricciones relativas a los destinatarios" \
  --model qwen --max-iterations 12
```

Consultar, reanudar y exportar:

```bash
.venv/bin/python scripts/agent_002.py status
.venv/bin/python scripts/agent_002.py resume --evaluation-id <evaluation_id>
.venv/bin/python scripts/agent_002.py export --evaluation-id <evaluation_id>
.venv/bin/python scripts/agent_002.py export
```

Iniciar el visor local:

```bash
.venv/bin/streamlit run scripts/review_experiments.py --server.address 127.0.0.1
```

## Limitaciones

- La memoria de trabajo es deliberadamente compacta; no representa un catálogo exhaustivo de requisitos.
- La expansión actual consulta hasta dos chunks vecinos a cada lado dentro del mismo documento y ámbito de convocatoria. No reconstruye tablas completas ni sigue automáticamente referencias a documentos externos.
- Los resultados dependen de la cobertura y vigencia del índice RAG local. Cambios documentales al reanudar quedan señalados y las evidencias antiguas se conservan como snapshots.
- La inferencia y la búsqueda vectorial requieren Ollama/modelos disponibles localmente y el perfil de embeddings CUDA ya preparado.
- No se ha ejecutado inferencia real ni el piloto AGENT-002 durante la implementación.
