# EVAL-001-FIX y EVAL-002

## Correctivo y validación

- El fingerprint de prompt ahora se calcula con `classification_prompt(context)`, el JSON Schema y `CLASSIFIER_VERSION`. El fingerprint de configuración queda estable entre convocatorias; prompt y contexto se guardan y comparan por separado.
- `ModelRuntime.prepare_model()` centraliza la comprobación, descarga de otros modelos cargados, reserva del contexto y confirmación de GPU. La ejecución experimental usa `provider_for_model()` sin llamar a `select()` ni cambiar configuraciones activas.
- `status` y `export` filtran por experimento, modelo, fingerprint de configuración y ejecución. Las reutilizaciones mantienen el mismo `inference_id` y anotan la nueva ejecución en `reuse_events`.
- Las exportaciones estrictas informan de ausencias, errores incompletos y duplicados. Los intentos fallidos previos se conservan; no causan ambigüedad cuando existe una única caracterización completa.
- La inferencia y exportación conservan contexto, prompts, identidad efectiva, versión de Codex CLI, parámetros y esquema efectivos, tokens, latencia, advertencias y errores en campos JSON existentes. No hubo migración.
- Suite unitaria: `PYTHONPATH=src python -m pytest -q --ignore=tests/integration` → **184 passed, 2 skipped**. Se omitió `tests/integration` por contener pruebas externas.

## Ejecución de referencia

Ejecución `reference-v1`, modelo solicitado y efectivo `gpt-6-astra`, proveedor `CodexCLIProvider`, Codex CLI `0.177.3`, razonamiento `high`, contexto 8192 y salida máxima 1200 tokens. Se caracterizaron las 20 convocatorias (10 SEDIA, 4 BDNS estatales, 3 autonómicas y 3 locales) con el contexto compacto y el prompt operativos.

Control de calidad: 20/20 caracterizaciones completas, 160/160 campos presentes, 20 identificadores distintos, cero inferencias fallidas, ausencias o resultados ambiguos. La identidad efectiva fue uniforme. La distribución registrada por campo está en `quality.json`; listas vacías y `unknown` se conservan como abstenciones y no se marcan como errores.

Latencia media: 9183.9 ms; mediana: 8909.2 ms. Tokens: 189238 entrada, 3376 salida y 1144 de razonamiento.

## Revisión humana

`human-review-sample.xlsx` contiene 40 anotaciones: cinco por campo, 20 SEDIA y 20 BDNS, seleccionadas con semilla `20261212`. La muestra contiene 19 valores informados y 21 abstenciones. Solo contiene caracterizaciones de Astra. Las valoraciones empiezan en `pendiente` y tienen lista de valores permitidos.

La referencia está marcada **provisional, pendiente de revisión humana**. No se generaron resultados de otros modelos en esta ejecución ni se modificaron las caracterizaciones operativas. La configuración activa de clasificación continúa seleccionando Qwen y las configuraciones experimentales están inactivas.

## Artefactos

- `reference-v1.json`: resultados completos, contexto y trazabilidad por inferencia.
- `human-review-sample.xlsx`: muestra editable para revisión humana.
- `quality.json`: cobertura, abstenciones, errores, latencias, tokens y reproducibilidad.
- `reproducibility.json`: metadatos de selección, ejecución, fingerprints, semilla e identidad del modelo.
