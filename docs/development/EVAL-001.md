# EVAL-001 — infraestructura de caracterización experimental

La selección persistida está en `config/evaluation.yaml`. Contiene 10 convocatorias SEDIA y 10 BDNS (4 estatales, 3 autonómicas y 3 locales), todas presentes en la BD operativa y con fragmentos indexados. EuropeAid/187805/ID/ACT/MA se sustituyó por HORIZON-CL6-2027-01-ZEROPOLLUTION-03 porque, aunque figuraba en catálogo, no tenía fragmentos indexados. Los IDs BDNS proceden del manifiesto operativo, que no se modificó.

## Comandos

```bash
public-grants evaluation prepare
public-grants evaluation run --model qwen3.5:9b --id DIGITAL-ECCC-2024-DEPLOY-NCC-06-MS-COORDINATION --run-id pilot-qwen
public-grants evaluation run --model gpt-6-astra --reasoning-effort high --id DIGITAL-ECCC-2024-DEPLOY-NCC-06-MS-COORDINATION --run-id pilot-astra
public-grants evaluation status
public-grants evaluation export --output reports/eval-001/characterizations.json
```

La opción `--retry-failed` reintenta explícitamente una caracterización fallida. Misma convocatoria/contexto/prompt/modelo/configuración se reutiliza sin inferencia nueva; cambiar límites o esfuerzo produce otra configuración. El proveedor Codex conserva el aislamiento, esquema JSON y desactivación de herramientas ya implementados.

Los datos experimentales usan `ModelConfiguration` inactiva, `ModelInference` y `GrantClassification`; no activan ni reemplazan caracterizaciones operativas. No se añadió migración. Cada inferencia registra identidad efectiva, proveedor, fingerprints, configuración, contadores, latencia, respuesta y error en los campos ya existentes.

## Validación

`tests/test_classification_evaluation.py` ejercita coexistencia, reanudación, cambio de configuración, fallo trazable, exportación y preservación de la caracterización operativa con proveedor simulado. La inspección final encontró 20/20 IDs y 20/20 convocatorias preparadas e indexadas.

El piloto real completó `DIGITAL-ECCC-2024-DEPLOY-NCC-06-MS-COORDINATION` y BDNS `918664` con ambos modelos. Se registraron cuatro inferencias completas y cuatro `inference_id` distintos. Codex CLI aceptó `gpt-6-astra`, esfuerzo alto y el esquema JSON; la identidad efectiva persistida fue `gpt-6-astra`. Ollama confirmó qwen3.5:9b en GPU.

| Modelo efectivo | Convocatoria | Inferencia | Tokens entrada/salida | Latencia |
|---|---|---|---:|---:|
| qwen3.5:9b | DIGITAL-ECCC-2024-DEPLOY-NCC-06-MS-COORDINATION | `75e57fc9-b08a-4a8b-beaf-c7d6b8677d2b` | 364 / 188 | 4697 ms |
| qwen3.5:9b | 918664 | `32903779-df83-481c-a8d7-26c17ed810fb` | 423 / 144 | 3417 ms |
| gpt-6-astra | DIGITAL-ECCC-2024-DEPLOY-NCC-06-MS-COORDINATION | `8ac2b166-5143-433e-9bf1-70d00e4da5e4` | 9436 / 192 | 9117 ms |
| gpt-6-astra | 918664 | `2fc10826-face-4d24-8bbb-fa456cc4a2e9` | 9491 / 202 | 7929 ms |

Tras el piloto, `classification` siguió activo con `qwen3.5:9b`; ambas caracterizaciones operativas previas siguieron completas y las configuraciones experimentales permanecieron inactivas. Exportación: `reports/eval-001/pilot-characterizations.json`.
