# EXP-002-LITE — guía de ejecución diagnóstica

La CLI `scripts/exp_002_lite.py` mantiene sus manifiestos, ejecuciones y respuestas
bajo `reports/exp-002-lite/`, ignorado por Git porque incluye contenido derivado
de EvidenceBundles. No escribe en `reports/exp-001-lite/`. V0 referencia y
verifica por hash los artefactos originales; nunca lanza inferencias baseline.

## Preparación y control

```bash
python scripts/exp_002_lite.py prepare
python scripts/exp_002_lite.py status
```

La selección usa semilla `20261206`, toma dos pares primarios por cada campo y
conserva un fingerprint compartido de veinte casos. Si ya existe el manifiesto,
`prepare` no lo reescribe: los metadatos de Luna se guardan en la extensión
versionada `manifest-luna-baseline-v1.json`, sin cambiar la identidad de muestra.
V0 puede quedar como `baseline_pending` y completarse al regenerar el informe.

## Ejecución

Antes de cada llamada el runner suma estimación de mensajes, esquema, margen de
seguridad y salida reservada; si supera 8192 registra una incidencia sin
recortar el bundle. `OllamaProvider` comprueba GPU íntegra y contexto cargado
8192 antes de enviar `/api/chat`. Si no puede confirmarlos, no inicia inferencia.
Los errores previos a inferencia se pueden reanudar con `--retry-errors`; las
respuestas ya generadas se conservan y no se repiten.

```bash
python scripts/exp_002_lite.py run --variant v1 --model qwen --retry-errors
python scripts/exp_002_lite.py run --variant v1 --model ministral --retry-errors
python scripts/exp_002_lite.py run --variant v2 --model qwen --retry-errors
python scripts/exp_002_lite.py run --variant v2 --model ministral --retry-errors
python scripts/exp_002_lite.py run --variant v2 --model luna --retry-errors
```

V1 se limita a Ollama; Luna solo ejecuta V2 mediante `CodexCLIProvider`, con
`reasoning_effort=medium`, sandbox read-only, configuración de usuario ignorada,
sesión efímera y herramientas externas deshabilitadas. Luna no recibe límites
locales de contexto, salida ni GPU. V1 con Luna se rechaza antes de cargar el
manifiesto. La precarga y confirmación de GPU/contexto 8192 se aplica solo a
Qwen y Ministral; reutiliza la precarga de EXP-001 cuando el modelo aún no está
cargado.

`--limit N` ejecuta hasta N casos pendientes, no los primeros N casos fijos.
`--retry-errors` reintenta errores operativos recuperables con un límite por
caso; una respuesta terminal inválida no se regenera. El runner mantiene un
bloqueo de escritor único. `status` es de solo lectura y `report` actualiza las
métricas sin volver a inferir.

## Informe

```bash
python scripts/exp_002_lite.py status
python scripts/exp_002_lite.py report
```

El informe genera métricas por contrato, una tabla pareada y una cola de
adjudicación en el directorio ignorado. La revisión de pérdida de información y
aplicabilidad queda para adjudicación humana/semántica. V2 combina el contrato
compacto y las instrucciones de aplicabilidad, por lo que este diseño no aísla
el efecto de cada cambio ni permite atribuir exactitud a una mayor abstención o
a conformidad de esquema.

Las comparaciones incluyen V0–V1, V1–V2 y V0–V2 para modelos locales, y V0–V2
para Luna. Un estado no parseable no se considera abstención. La fundamentación
semántica permanece `not_evaluable` hasta una adjudicación independiente.

## Reconciliar verificaciones de EXP-001

Cuando haya terminado el proceso de extracción de Luna de EXP-001, completa las
verificaciones congeladas y regenera sus comparaciones e informe:

```bash
python scripts/exp_001_lite/run_lite.py verification --all --retry-errors
python scripts/exp_001_lite/run_lite.py compare
python scripts/exp_001_lite/run_lite.py report
```

`verification` reutiliza las extracciones terminales y no vuelve a ejecutarlas.
Los rechazos de esquema del proveedor que no generaron respuesta no se tratan
como respuestas terminales; las respuestas generadas, incluso inválidas, se
conservan. No ejecutes estos comandos mientras otro runner esté escribiendo en
EXP-001-LITE.
