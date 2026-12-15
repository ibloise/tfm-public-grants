# Limitaciones

- Corpus experimental de solo 20 convocatorias y tareas de muestra pequeña.
- Referencias documentales asistidas por LLM y todavía provisionales; no hubo anotación externa independiente.
- La referencia de E05/E06 no concuerda con la pregunta.
- La evaluación semántica de caracterización del clasificador sigue siendo solo un piloto de 24 pares; no se extrapola a 960.
- Luna juzga respuestas de una configuración que también usa Luna; persiste sesgo potencial aunque se oculten etiquetas.
- Proveedores y contadores de tokens no son directamente comparables; Ollama y Codex CLI contabilizan contexto de forma distinta.
- Observaciones agrupadas por escenario, perfil pareado e inventario; no son independientes.
- EVAL-006 es condicional a convocatoria identificada y no representa el descubrimiento y orquestación completos.
- EVAL-006 se ejecutó sobre código con modificaciones locales posteriores a su commit base; el diff recuperado se conserva y se fingerprinta.
- El fallo de enrutamiento de Codex CLI produjo interrupciones en E05/E06 y en pilotos anteriores.
- Las referencias humanas pendientes no se han cumplimentado; el XLSX es una plantilla de revisión.
