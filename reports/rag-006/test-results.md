# RAG-006 — resultados de pruebas y ejecución GPU

## Suite completa

Comando: `.venv/bin/python -m pytest -q -rs`.

Resultado final tras añadir la comprobación previa de GPU: **317 passed, 7
skipped, 0 failed en 14,10 s**. Los siete skips pertenecen a integraciones
HTTP opcionales que requieren `TFM_INTEGRATION=1`; no se ejecutaron llamadas
externas.

Incluye la prueba de que el adaptador Ollama rechaza inferencia antes de llamar
`/api/chat` cuando `/api/ps` no confirma GPU. El resto de pruebas sigue siendo
offline y no requiere Ollama, GPU ni internet.

## Smoke del corpus

Se trabajó sobre una copia aislada:

```sh
cp -a corpus /tmp/rag006-corpus
.venv/bin/python -m public_grants.cli rag build --directory /tmp/rag006-corpus
.venv/bin/python -m public_grants.cli rag chunk --directory /tmp/rag006-corpus
.venv/bin/python -m public_grants.cli rag index-lexical --directory /tmp/rag006-corpus
.venv/bin/python -m public_grants.cli rag status --directory /tmp/rag006-corpus
```

Estado final de la copia: 33 documentos, 1.790 relaciones, 11.107 chunks,
500.409 ocurrencias y FTS5 sincronizado. Se verificó `extract run --dry-run`
para SEDIA FARM2FORK-03 con 30 candidatos, seis evidencias y presupuesto de
1.600 tokens estimados. El checkout original no fue modificado; no había perfil
vectorial RAG vigente para las corridas realizadas.

## Inferencia local en GPU

Modelo `qwen3.5:9b`, Ollama 0.40.17, digest
`56671c2ab9385f9cfcb404638e32cd62d88e3501d44822208363c010179a3c90`, Q4_K_M.
`ollama ps` confirmó `100% GPU` y contexto efectivo 4.096; `nvidia-smi`
reportó 6.912 MiB usados después de las extracciones. Se realizaron tres
extracciones nuevas sobre bundles históricos: agrupada de elegibilidad SEDIA,
y agrupada/fieldwise de dos campos económicos BDNS. Las métricas completas y
artefactos están en `metrics.json` y `runs/`. Una cuarta ejecución fieldwise de
`project_duration` se hizo al validar la nueva protección GPU.

Las nueve llamadas históricas de la sección anterior del informe usaron CPU
forzada. Se conservan como evidencia histórica, pero no se repitieron. La
llamada grouped de elegibilidad que quedó interrumpida entonces se reemplazó
por una nueva ejecución GPU con dos campos; no se reutilizó ni sobrescribió un
artefacto anterior.

Las respuestas inválidas anteriores siguen conservadas. En la continuación,
grouped BDNS produjo un estado `ambiguous` sin alternativas y falló validación;
fieldwise validó ambos formatos, extrajo `total_budget=1817944.00 EUR` con E003
y declaró `max_grant` como `not_found`. La validación confirma estructura y
existencia formal de citas, no suficiencia semántica. En SEDIA, la justificación
de entidades menciona E005 sin incluirlo entre las citas, pendiente de revisión.
