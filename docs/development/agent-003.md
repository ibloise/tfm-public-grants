# AGENT-003: verificación documental y elegibilidad

AGENT-003 reutiliza evaluaciones y evidencias de AGENT-002. La investigación, la verificación documental y el contraste de perfiles son etapas separadas. El verificador no recibe el perfil del solicitante. Solo requisitos con verificación `supported` se usan para evaluar cumplimiento. La consolidación Python aplica una política conservadora y nunca convierte falta de datos o cobertura en elegibilidad.

## Piloto sintético

Las convocatorias de AGENT-002 están disponibles en `corpus_exp001` (fuente `sedia`). Los tres perfiles de `docs/development/agent-003-pilot-profiles.json` son sintéticos. El tercer perfil es una persona física fuera del ámbito institucional de la convocatoria DIGITAL; interpretar un incumplimiento únicamente si la investigación identifica y verifica una restricción pertinente.

## Ejecución

Instalar el extra local si aún no está instalado: `.venv/bin/pip install -e '.[review,embeddings]'`.

1. Investigación documental con Qwen, para cada caso, ajustando el objetivo:

```bash
.venv/bin/python scripts/agent_002.py evaluate --source sedia --call-id HORIZON-CL5-2027-01-D1-13 --objective 'Investigar los requisitos generales y específicos de elegibilidad, incluida la composición del consorcio' --model qwen --max-iterations 12 --scope eligibility
.venv/bin/python scripts/agent_002.py evaluate --source sedia --call-id HORIZON-HLTH-2027-03-TOOL-08 --objective 'Investigar los requisitos generales y específicos de elegibilidad y las condiciones de participación' --model qwen --max-iterations 12 --scope eligibility
.venv/bin/python scripts/agent_002.py evaluate --source sedia --call-id DIGITAL-ECCC-2024-DEPLOY-NCC-06-MS-COORDINATION --objective 'Investigar los requisitos generales y específicos de elegibilidad y las restricciones relativas a destinatarios' --model qwen --max-iterations 12 --scope eligibility
```

2. Verificar los hallazgos con Luna (Codex CLI), por ID mostrado por `scripts/agent_002.py status`:

```bash
.venv/bin/python scripts/agent_003.py verify --evaluation-id <EVALUATION_ID> --model luna
```

3. Contrastar el perfil cuyo `call_id` coincida con la investigación:

```bash
.venv/bin/python scripts/agent_003.py assess --evaluation-id <EVALUATION_ID> --call-id HORIZON-CL5-2027-01-D1-13 --profile docs/development/agent-003-pilot-profiles.json --model qwen --verifier-model luna
```

El fichero de ejemplo contiene un perfil por convocatoria y la CLI selecciona el correspondiente a `--call-id`. Ejecución integral opcional, con fallo propagado entre etapas:

```bash
.venv/bin/python scripts/agent_003.py workflow --source sedia --call-id HORIZON-CL5-2027-01-D1-13 --objective 'Investigar requisitos de participación y composición del consorcio' --profile docs/development/agent-003-pilot-profiles.json --evaluator-model qwen --verifier-model luna --assessment-model qwen --max-iterations 12
.venv/bin/python scripts/agent_003.py workflow --source sedia --call-id HORIZON-HLTH-2027-03-TOOL-08 --objective 'Investigar condiciones de participación' --profile docs/development/agent-003-pilot-profiles.json --evaluator-model qwen --verifier-model luna --assessment-model qwen --max-iterations 12
.venv/bin/python scripts/agent_003.py workflow --source sedia --call-id DIGITAL-ECCC-2024-DEPLOY-NCC-06-MS-COORDINATION --objective 'Investigar restricciones relativas a los destinatarios' --profile docs/development/agent-003-pilot-profiles.json --evaluator-model qwen --verifier-model luna --assessment-model qwen --max-iterations 12
```

La investigación invoca el inicializador local existente, que exige confirmar GPU íntegra y contexto efectivo; AGENT-003 no reduce esa protección. Luna se ejecuta mediante Codex CLI. Las etapas `verify` y `assess` son reanudables por clave de requisito/perfil y conservan sus resultados en `reports/agent-003`. Para consultar estado y exportar:

```bash
.venv/bin/python scripts/agent_003.py status
.venv/bin/python scripts/agent_003.py export --assessment-id <ASSESSMENT_ID>
```

Si una verificación devuelve una pregunta de ampliación documental, se permite una sola ronda focalizada por evaluación; el resultado queda separado y se verifica por su propio ID:

```bash
.venv/bin/python scripts/agent_003.py followup --evaluation-id <EVALUATION_ID> --question 'Aclarar la condición que permanece pendiente' --model qwen --max-iterations 12
.venv/bin/python scripts/agent_003.py verify --evaluation-id <FOLLOWUP_EVALUATION_ID> --model luna
```

El visor Streamlit solo lee los resultados guardados. Arranque local:

```bash
.venv/bin/streamlit run scripts/review_experiments.py --server.address 127.0.0.1
```

## Limitaciones

- La ronda focalizada se conserva como evaluación AGENT-002 separada; la conciliación y reverificación de un requisito original con los nuevos hallazgos queda explícita para revisión humana, sin mezclar evidencias ni IDs históricos.
- La evaluación por requisito consume una llamada; se persiste incrementalmente y no duplica una combinación compatible de requisito, evidencia, documento, modelo y contrato.
- La conclusión solo cubre los requisitos investigados y no equivale a una resolución administrativa ni valora la competitividad temática.
