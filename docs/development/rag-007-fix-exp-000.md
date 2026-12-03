# RAG-007-FIX y EXP-000

RAG-007-FIX separa revalidación, incidencias operativas, fundamentación y elegibilidad de un candidato. Las verificaciones semánticas se enlazan mediante una huella calculada del candidato y EvidenceBundle; los artefactos históricos sin dicha huella quedan sin enlace verificable. La consolidación exige valores estructuralmente válidos y verificación positiva del candidato exacto, y conserva candidatos discrepantes no evaluados.

La comparación de valores es conservadora y específica por campo. No convierte monedas ni resuelve cuestiones jurídicas. La modalidad `assertion` evalúa valores positivos; `extraction_state` evalúa coherencia de estados negativos o inciertos. El juicio `supported` de un estado no promueve un valor positivo.

Extractor y verificador usan el mismo preflight aproximado sobre mensajes efectivos; el esquema se registra aparte y el margen se reserva explícitamente. Ninguna evidencia se recorta para forzar una llamada. Cada llamada de alternativa se persiste al completar y se contabiliza por separado.

EXP-000 encontró que Qwen3.5 9B Q4_K_M es ejecutable en GPU íntegra con contextos 4096 y 8192 en la RTX 3060 probada. Un límite de generación 512 truncó un caso SEDIA; 1024 evitó ese truncamiento, aunque la respuesta violó el tipo del importe. El caso BDNS mostró que la evidencia presupuestaria aparece en rank 10 híbrido y queda fuera de una selección de ocho elementos. No se cambiaron defaults basándose en esta muestra pequeña.

Los informes y comandos reproducibles están en [`reports/rag-007-fix/REPORT.md`](../../reports/rag-007-fix/REPORT.md) y [`reports/exp-000/REPORT.md`](../../reports/exp-000/REPORT.md).
