# AGENT-FIX-FINAL — cierre y congelación

## Cambios realizados

- Compliance recibe ahora el identificador, título, fuente y metadatos concisos disponibles de la convocatoria, separados del perfil del solicitante. Ese contexto forma parte de los fingerprints para invalidar reutilizaciones previas incompatibles.
- Las instrucciones permiten deducir consecuencias lógicas de hechos explícitos, prohíben inventar hechos, distinguen incumplimiento probado de datos insuficientes y separan solicitante directo, consorcio, beneficiario final, financiador y descripción del programa. La política conservadora de decisión global se mantiene.
- El investigador incorpora la identificación del sujeto al que se dirige cada requisito. El orquestador puede reformular una búsqueda temática infructuosa dentro del presupuesto del turno sin pedir permiso para la búsqueda de solo lectura ya solicitada.
- EVAL-006 acepta directorios de entrada/salida independientes, registra un fingerprint completo de ejecución, rechaza reanudaciones incompatibles y evita escribir sobre directorios de salida no identificados. Preflight comprueba SQLite, GPU/CUDA, Ollama/modelos instalados y Codex/credenciales. Los errores se clasifican como infraestructura, proveedor o contrato; los fallos de infraestructura suspenden la ejecución y permiten reanudarla con el mismo fingerprint. Los intentos y resultados parciales se conservan.
- EVAL-007 acepta `--eval006-input-dir` y `--output-dir`; impide que la salida se escriba dentro del directorio de entrada. No se ejecutó el evaluador.

Versiones activas: verificación `eligibility-verification-v3`, compliance `eligibility-assessment-v3`, investigador `investigation-control-flow-v4`, orquestador `chat-orchestration-v3` y ejecutor EVAL-006 `eval006-runner-v2`.

## Pruebas deterministas

```bash
.venv/bin/python -m pytest -q
git diff --check
```

Resultado: **258 aprobadas, 7 omitidas**; `git diff --check` y `py_compile` completados sin errores. Las regresiones comprueban contexto de convocatoria y preservación del perfil, decisión provisional, fingerprint/reanudación, suspensión recuperable, separación de directorios y prevención de sobrescritura.

## Minievaluación dirigida

Se reutilizaron requisitos, evidencias, verificaciones y perfiles persistidos de EVAL-006. No se hicieron investigaciones nuevas ni se regeneraron embeddings documentales, caracterizaciones, fragmentos o contexto RAG. Se invocó una vez el servicio de compliance por caso/modelo: 5 casos por Qwen 3.5 9B y los mismos 5 por GPT-6 Luna (razonamiento medium). T03 se omitió por falta de un requisito persistido que asignara claramente una obligación al financiador. Las verificaciones previas de EVAL-006 se reutilizaron; T04 y T06 conservaron la marca provisional correspondiente.

| Caso | Qwen 3.5 9B | GPT-6 Luna | Observación |
|---|---|---|---|
| T01 — solicitante individual frente a mínimo de tres | `not_met` | `not_met` | Ambos aplican el mínimo explícito al solicitante individual. |
| T02 — composición de tres solicitantes | `not_met` | `unknown` | Luna reconoce las tres entidades, pero deja abierta la evidencia de países distintos. Qwen no deduce el cumplimiento con el perfil registrado. |
| T03 — obligación del financiador | No ejecutado | No ejecutado | No había un par persistido requisito/evidencia/perfil suficientemente claro. |
| T04 — solicitante y beneficiario final | `not_met` provisional | `met` provisional | Luna conserva el hecho de que las ciudades son destinatarias de apoyo a terceros. Qwen lo convierte en incumplimiento del solicitante. |
| T05 — aplicabilidad a convocatoria identificada | `not_met` | `unknown` | El perfil no describe las actividades del proyecto; Qwen transforma esa ausencia en incumplimiento. |
| T06 — datos realmente insuficientes | `not_met` provisional | `unknown` provisional | Qwen vuelve a tratar la falta de información del proyecto como incumplimiento. Luna conserva la incertidumbre. |
| T07 — conversación D03 | Completada | — | Recuperó directamente la convocatoria BDNS 920061 sobre vivienda pública en Aragón. La primera búsqueda fue pertinente, así que no hizo falta reformularla. No se pidió permiso para buscar; preguntó separadamente si se quería evaluar elegibilidad. |

La tabla de comparación antes/después incluye únicamente entradas con requisito, evidencia (incluidos identificadores), texto de evidencia y perfil exactamente coincidentes. Hay comparación compatible con Qwen para T01/T02/T04/T05/T06; las referencias Luna disponibles usan evidencia distinta y se marcan incompatibles, sin compararlas como si fueran un baseline emparejado.

## Consumo y entorno

- Compliance: **10 inferencias directas** (límite: 12). Qwen: 3.482 tokens de entrada, 1.520 de salida y 41,7 s de latencia acumulada. Luna: 45.748 de entrada, 947 de salida y 32,1 s acumulados.
- D03: 3 llamadas de orquestación Qwen, 7.659 tokens de entrada, 330 de salida y 12,0 s de latencia acumulada; 13,2 s de tiempo de pared.
- Total: **13 llamadas**, 56.889 tokens de entrada, 2.797 de salida y 85,8 s de latencia de modelo. Las ocho llamadas locales registran ejecución `100% GPU`, Qwen 3.5 9B y digest `56671c2a…`; las llamadas de compliance usaron contexto 8192. La conversación D03 también se ejecutó con el perfil local A.
- Ollama anunció la GPU NVIDIA RTX 3060 y Qwen 3.5 9B instalado. Codex CLI fue `0.177.4`; Luna completó las cinco llamadas. Astra: 0 llamadas.

## Limitaciones y errores residuales

- La minievaluación no mide corrección factual general, y no hubo anotación humana nueva. Los resultados son pruebas dirigidas sobre cinco casos persistidos, no un benchmark.
- T02 deja abierta la prueba de que los tres solicitantes provienen de tres países diferentes; esto es incertidumbre de los datos/perfil, no una confirmación semántica del modelo.
- Qwen todavía confunde ausencia de datos del proyecto con incumplimiento en T05/T06 y atribuye a quien solicita una condición de apoyo a beneficiarios finales en T04. Son errores de razonamiento del modelo pese a las instrucciones corregidas; no se abre otra iteración de prompt.
- D03 no ejercitó una búsqueda inicialmente infructuosa: recuperó una convocatoria pertinente a la primera. Por tanto, la reformulación quedó habilitada por prompt, pero no comprobada en esta prueba.
- T03 no se ejecutó por falta de un ejemplo persistido idóneo. No se sustituyó por un caso sintético.
- No se repitieron EVAL-006 ni EVAL-007. Las salidas históricas permanecen intactas.

## Repetición posterior

Ejecutar en Fedora con el entorno local operativo. El nuevo directorio EVAL-006 separa resultados del histórico; tras una suspensión, repetir el comando añadiendo `--resume`:

```bash
.venv/bin/python scripts/run_eval006.py --block R --block E --block M --config A --config C --output-dir reports/eval-006-v2
.venv/bin/python scripts/run_eval006.py --block R --block E --block M --config A --config C --output-dir reports/eval-006-v2 --resume
```

Con EVAL-006 terminado, generar EVAL-007 en un directorio separado:

```bash
.venv/bin/python scripts/evaluate_eval007.py --judge --eval006-input-dir reports/eval-006-v2 --output-dir reports/eval-007-v2
```

No se ejecutaron esos benchmarks durante esta intervención.
