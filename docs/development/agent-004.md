# AGENT-004: orquestador conversacional

AGENT-004 ofrece un chat de terminal persistente para descubrir convocatorias, consultar datos oficiales, delegar preguntas documentales a AGENT-002 y solicitar evaluaciones de elegibilidad a AGENT-003. El orquestador solo selecciona herramientas y redacta la respuesta; la búsqueda, la investigación y la evaluación siguen siendo servicios especializados.

## Instalación y configuración

Desde la raíz del repositorio, instalar los extras que habilitan la búsqueda vectorial y los modelos locales:

```bash
.venv/bin/pip install -e '.[review,embeddings]'
```

El cliente lee el corpus `corpus_exp001` y guarda conversaciones en `reports/agent-004` por defecto. Se pueden cambiar con `--corpus`, `--output`, `--agent002-output` y `--agent003-output`, o mediante `PUBLIC_GRANTS_CORPUS`, `AGENT004_OUTPUT`, `AGENT002_OUTPUT` y `AGENT003_OUTPUT`. Los modelos especializados se configuran independientemente en el servicio Python (`evaluator_model`, `verifier_model`, `assessment_model`).

## Chat y gestión de conversaciones

```bash
.venv/bin/python scripts/agent_004.py chat --model qwen
.venv/bin/python scripts/agent_004.py chat --model qwen --conversation-id <CONVERSATION_ID>
.venv/bin/python scripts/agent_004.py list
.venv/bin/python scripts/agent_004.py profile --conversation-id <CONVERSATION_ID>
.venv/bin/python scripts/agent_004.py export --conversation-id <CONVERSATION_ID>
```

`Ctrl+C` termina el bucle de terminal; los mensajes y resultados de cada turno ya están persistidos. El servicio Python equivalente es `public_grants.agent004.service.chat(...)`. El número de acciones del turno se limita con `max_iterations` (10 por defecto, máximo 50). Las búsquedas admiten hasta 10 resultados y cada turno admite como máximo tres investigaciones documentales y tres evaluaciones profundas.

Qwen y Ministral usan Ollama. Antes de cada inferencia se reutiliza el inicializador operativo existente, que comprueba identidad, GPU y contexto; el servicio descarga otros modelos para evitar mantener modelos incompatibles en VRAM. Luna utiliza Codex CLI. Si no se puede confirmar la configuración local exigida, el turno se interrumpe con un estado de inicialización y conserva su historial.

## Ejemplos de conversación sintética

Los escenarios versionados, no ejecutados, están en `agent-004-scenarios.json`:

1. Descubrir convocatorias para una PYME tecnológica.
2. Investigar una condición documental concreta y responder con la evidencia citada.
3. Evaluar un perfil, preguntar por un dato desconocido y reevaluar tras una corrección/aportación del usuario.

Una búsqueda temática no demuestra elegibilidad. AGENT-002 conserva el alcance `focused` de las consultas puntuales; AGENT-003 solo usa una investigación con alcance `eligibility` para una conclusión global. Al cambiar el perfil, las evaluaciones previas quedan guardadas con su versión y se indican como incompatibles en el contexto conversacional.

## Persistencia y eventos

Cada conversación tiene un manifiesto JSON con mensajes, versiones del perfil, llamadas seleccionadas y referencias a resultados. Los artefactos de resultados y logs se guardan por separado. Los eventos JSONL exponen progreso de herramientas sin infraestructura asíncrona y la exportación compacta contiene `REPORT.md` y `conversation.json`, no logs técnicos masivos.

## Pruebas y límites

Prueba acotada: `.venv/bin/python -m pytest -q tests/test_agent002.py tests/test_agent003.py tests/test_agent004.py`. Las pruebas usan proveedores simulados; no cargan modelos ni consultan servicios externos.

El agente no presenta elegibilidad como garantía de concesión. La respuesta depende de la cobertura y de la documentación disponible. El perfil se actualiza mediante herramientas seleccionadas por el modelo: los hechos deben atribuirse a un mensaje de usuario; las inferencias deben marcarse y pueden corregirse. La interfaz conversacional gráfica queda para AGENT-005.
