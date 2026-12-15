# Método de evaluación

EVAL-007 consolida resultados ya persistidos: no ejecuta modelos candidatos, recuperaciones, investigaciones, clasificación ni embeddings. Se utilizaron 15 llamadas ciegas de GPT-6 Luna como juez (12 escenarios documentales y 3 pares de elegibilidad); 3 intentos fallidos/de contrato se conservan en el historial. No se llamó a Astra.

La recuperación se puntúa sobre 6 listas híbridas efectivas de top-10 y 120 anotaciones congeladas. La política principal considera relevantes los grados 1–2; los null no son negativos conocidos y se presenta sensibilidad optimista. El control negativo se informa por separado. Los rankings léxico/semántico son parciales, pues solo se conservaron posiciones de los resultados fusionados; no se reconstruyen rankings completos.

La investigación compara la conclusión y los hallazgos por separado, con categorías ordinales. La referencia provisional es una ayuda, no un patrón infalible. La elegibilidad usa el requisito material preguntado como unidad y verifica por etapas la equivalencia, soporte, verificación, cumplimiento y decisión global. E05/E06 no son evaluables frente a sus referencias porque la pregunta nombra EIBT pero la referencia corresponde a CEEI (BDNS 929253); se conservan como incidencia del benchmark.

EVAL-006 es evaluación condicionada por componente y convocatoria identificada. Las cuatro conversaciones M son una muestra integrada exploratoria, no una comparación A/C.
