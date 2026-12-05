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

La selección actual usa semilla `20261206`, toma dos pares primarios por cada
campo del catálogo y comparte los veinte casos entre Qwen y Ministral. Su
fingerprint está en `reports/exp-002-lite/manifest.json`.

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
```

`--limit N` restringe cada invocación a N pares de la muestra; `--retry-errors`
reanuda únicamente incidentes de GPU/contexto que ocurrieron antes de una
respuesta. Cada modelo debe estar cargado con GPU íntegra y contexto 8192 según
el contrato operativo existente.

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
