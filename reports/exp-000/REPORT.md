# EXP-000 — Calibración diagnóstica

## 1. Resumen ejecutivo

EXP-000 ejecutó **16 solicitudes generativas reales**: 5 sondeos breves de contexto/GPU, 6 llamadas de extracción (incluida la comparación con el prompt actual), 1 llamada con el template histórico y 4 verificaciones. Hubo además un rechazo de preflight que no llamó al proveedor y dos codificaciones E5 para búsquedas vectorial/híbrida. No se repitió ninguna llamada por su resultado.

Qwen3.5 9B Q4_K_M funcionó con contexto 4096 y 8192, digest esperado y descarga íntegra comunicada por Ollama. El límite 512 truncó una respuesta SEDIA; 1024 evitó ese truncamiento, pero produjo valores alternativos mal tipados. Pasar de 4096 a 8192 no corrigió ese error. El caso BDNS no perdió su importe en corpus ni durante Docling: el chunk apareció en el puesto 10 híbrido y quedó fuera de una selección de ocho evidencias.

## 2. Diseño y corpus

Se mantuvieron fijos modelo/digest, temperatura 0, semilla 42, `think=false`, estrategia fieldwise, bundle y esquema dentro de cada comparación. Los cambios de contexto o límite se registran por llamada. Se usaron únicamente bundles ya existentes; no se adquirieron documentos ni se regeneraron embeddings.

Estado observado de `corpus/`: 33 documentos, 11.107 chunks, 500.409 ocurrencias; FTS5 sincronizado y completo; perfil E5-small vigente con 11.107/11.107 embeddings, revisión fijada y sin errores. Capturas BDNS y SEDIA coinciden con las registradas en RAG-007.

## 3. Modelo, contexto y GPU

El tag local coincide con digest `56671c2ab9385f9cfcb404638e32cd62d88e3501d44822208363c010179a3c90`, cuantización Q4_K_M, versión Ollama 0.40.17. Las pruebas breves a 4096 y 8192 registraron el contexto efectivo solicitado. `/api/ps` comunicó `size_vram == size`; `nvidia-smi` observó aproximadamente 6,9 GiB y 7,1 GiB utilizados durante las cargas. La última lectura con el modelo aún cargado mostró 8192, digest esperado y 7.208 MiB usados. Al finalizar se descargó Qwen; `/api/ps` quedó vacío y la GPU volvió a 537 MiB usados. Esta señal verifica el estado declarado por Ollama y la memoria observada; no demuestra por sí sola el dispositivo de cada operación interna.

## 4. Truncamientos y contexto

| Caso | Contexto | Límite | Final | Tokens salida | Resultado |
|---|---:|---:|---|---:|---|
| SEDIA `max_grant` | 4096 | 512 | `length` | 512 | JSON truncado en una alternativa |
| SEDIA `max_grant` | 4096 | 1024 | `stop` | 774 | JSON parseable, alternativas violan Decimal |
| SEDIA `max_grant` | 8192 | 1024 | `stop` | 658 | JSON parseable, alternativas violan Decimal |
| SEDIA `max_grant` | 8192 | 2048 | `stop` | 658 | misma salida visible que límite 1024 |
| SEDIA `project_duration` | 4096 | 512 | `stop` | 345 | JSON válido; `insufficient_evidence` |
| SEDIA `project_duration` | 4096 | 1024 | no llamado | — | preflight rechazó `2790+558+1024>4096` |

La respuesta de `max_grant` a 512 termina a mitad de una alternativa estructurada, justo al límite solicitado. A 1024 termina normalmente, pero el modelo escribe `EUR 6000000.00` o `EUR 6.00 million` dentro de `amount`, y usa `not_found` como si fuera cantidad. No se observan etiquetas `<think>` en las respuestas visibles. El aumento de contexto no cambió la invalidez de dominio. El modelo terminó con 658 tokens tanto con reserva 1024 como 2048, por lo que aumentar más el límite no aportó salida en ese caso.

El preflight rechazó `project_duration` con 1024 aunque la petición anterior reportó 3.039 tokens de entrada reales y 1.024 reservados quedarían cerca del límite 4096. El margen conserva un enfoque prudente, pero puede generar falsos rechazos; su estimador es UTF-8/4, no un tokenizer Qwen exacto.

## 5. Prompts y esquemas

Se hizo una comparación combinada (prompt y esquema) sobre el mismo bundle BDNS histórico, Qwen/digest, contexto 8192, límite 1024, temperatura, semilla y `think` fijos. El template RAG-006 produjo 1.352 tokens de entrada y 207 de salida; el actual, 1.402 de entrada y 197 de salida. Ambos finalizaron en `stop` y ambos resultados validaron con el contrato actual.

El prompt efectivo pasó de 5.246 a 5.501 caracteres; el esquema de 2.741 a 4.704 bytes, de 25 a 43 propiedades y de 18 a 32 propiedades obligatorias. El coste real del prompt aumentó solo 50 tokens en esta llamada; el tamaño transmitido del JSON Schema no debe interpretarse como tokens literales de contexto. Esta muestra no aísla el efecto del prompt del esquema y no demuestra superioridad de ninguna versión.

## 6. Pérdida del presupuesto BDNS

La extracción RAG-006 referencia el bundle `320411…87aa`; su E003 es el fragmento original `c26f6f…dd84` de la representación Docling del documento BDNS 1564955. El texto exacto dice: “La cuantía máxima prevista para la presente convocatoria es de 1.817.944,00 euros”. La captura es `20261129T142156042109+0000`, igual que la actual. El texto y el chunk están presentes en corpus.

La consulta guardada en el bundle actual es `presupuesto importe total subvención importe máximo ayuda por proyecto maximum grant amount total budget`. En búsqueda controlada sobre la misma captura, el chunk aparece en BM25 en posición 13, vectorial E5 en posición 14 e híbrida RRF en posición 10. La configuración de bundle documentada usa candidate-top-k 30, máximo 8 evidencias y presupuesto 2.400; las ocho seleccionadas corresponden a rangos anteriores y omiten el chunk. La extracción actual no pudo interpretarlo porque el pasaje no estaba en su prompt.

La causa demostrada es el corte de selección posterior a la recuperación. No se ajustó RRF ni se cambió la configuración por un único caso. La extracción histórica también sigue siendo una candidata, no gold standard: la correspondencia entre “cuantía máxima prevista” y el campo de catálogo “dotación total asignada” requiere revisión humana/documental adicional.

## 7. Verificador

Cuatro verificaciones reales consumieron 2.823 tokens de entrada, 1.271 de salida y 30,9 s de latencia acumulada:

- BDNS histórico `total_budget`: `supported`, con E003.
- Contrafactual BDNS con importe alterado: `indeterminate`; la explicación detecta cambio numérico y cuestiona la correspondencia del concepto.
- Contrafactual SEDIA `max_grant=6.000.000 EUR`: `unsupported`; el fragmento citado no fija el importe.
- `project_duration=insufficient_evidence`: juicio `supported` en modalidad `extraction_state`; explica que E001 da concepto/unidad, pero no duración numérica.

El resultado BDNS contrafactual revela inconsistencia entre etiqueta `indeterminate` y problemas que la explicación considera incumplimientos. El juicio del verificador no es gold standard ni garantía de corrección. La asociación de los cuatro resultados se audita en `runs/verification-linkage-audit.json`; los `field-*.json` originales se conservaron intactos. Ese primer artefacto experimental se generó antes de corregir la escritura de `source_run_id`/snapshot, pero el prompt archivado permite recalcular huellas y el overlay confirma las cuatro. No se usaron para consolidar.

## 8. Resultados negativos y limitaciones

- Un límite de generación mayor soluciona el truncamiento observado, no el seguimiento de esquema ni la interpretación.
- 8192 es viable, pero no mejoró la validez semántica/tipológica de `max_grant`.
- No se ejecutó 8192 sobre `project_duration`: con 512 ya produjo una respuesta JSON válida y con incertidumbre apropiada; EXP-000 detuvo allí ese caso.
- El cambio de prompt/esquema se prueba en un solo bundle; no se hizo el cruce completo bundle × prompt porque los históricos no comparten parámetros comparables.
- La verificación semántica puede detectar fallos y a la vez dar una etiqueta demasiado conservadora o inconsistente.
- El valor económico BDNS histórico no se declara correcto solo por la coincidencia literal.
- Cinco de las ocho llamadas de extracción del informe RAG-007 habían terminado `length`; en esta calibración solo una de cinco llamadas de extracción reales terminó así, con una muestra pequeña y casos distintos.
- El preflight puede rechazar peticiones válidas en términos de tokenización real; no se redujo su margen.

## 9. Recomendación para EXP-001

Usar provisionalmente contexto 8192, `num_predict=1024` para extracción fieldwise, conservar 2048 para grouped hasta medirlo, y 384 para verificación. Mantener el margen `max(512, ceil(estimación/5))`, presupuesto de evidencia 2.400, prompt/esquema actuales, bundle fijo por fingerprint y estrategia fieldwise como referencia de control. Exigir el digest exacto, contexto efectivo y GPU íntegra; marcar `length` como no promocionable. Estas son condiciones operativas iniciales, no hiperparámetros óptimos.

No cambiar defaults ni ajustar consulta/ranking con los ejemplos de EXP-001. Congelar el corpus/capturas, catálogo v2, chunker, índices, E5, bundles, templates, esquema, modelo, parámetros y política de consolidación; los errores medidos forman parte del baseline que debe evaluarse.

## 10. Decisión

**GO para diseñar y ejecutar EXP-001**, con limitaciones explícitas: la evidencia BDNS puede quedar fuera de selección; el verificador no está calibrado y produjo una inconsistencia; el límite de salida suficiente en estos casos no garantiza conformidad de tipos. La integridad técnica corregida sí permite medir y conservar estos fallos.
