# Diagnóstico: navegación documental del investigador

## Diagnóstico previo

La SQLite operativa está disponible y contiene la convocatoria BDNS `876727` y el documento `Resolución definitiva de creditos AES 2026.pdf`. El inventario informa de siete documentos; el documento objetivo tiene representación procesada y cinco chunks. La lectura directa de las páginas 1–2 devuelve el chunk `98afbb140619db3a196808dc8f8e070cb0db62df95fa8575333ab4ae429a658b`, en posición 2 y con localizador que abarca ambas páginas. Su texto contiene el contexto de la distribución definitiva y la cuantía `186.592.446,25` euros.

La traza histórica de la investigación mostraba que el agente había encontrado el documento, pero la búsqueda focalizada usada allí devolvió otros tres fragmentos; el chunk objetivo no figuraba en las evidencias recibidas por el investigador. Después se repitieron lecturas de las mismas evidencias. No hay un registro de evidencia para el chunk objetivo en esa investigación, así que no llegó a su registro de evidencias y no hay constancia de que se entregara al verificador o al orquestador.

No se obtuvo ranking experimental de `KnowledgeService.search_chunks`: el entorno Python global no tiene `sentence_transformers`, y aunque el entorno virtual sí lo tiene, `nvidia-smi` no puede comunicarse con el controlador. La configuración operativa solicita CUDA y las reglas del proyecto prohíben fallback silencioso a CPU. Por ello no se ejecutó búsqueda híbrida ni inferencia local; no se atribuyen posiciones de ranking ni resultados de modelo. La comprobación de navegación directa sobre SQLite fue de solo lectura y no reconstruyó el corpus.

## Herramientas añadidas

- `list_documents`: inventario paginado de documentos de la captura vigente, con identidad estable, metadatos, preparación, chunks y rango de páginas.
- `search_evidence(..., document_ids=...)`: búsqueda híbrida opcionalmente restringida a documentos de la convocatoria autorizada; el ámbito participa en la caché y en la equivalencia de acciones.
- `read_document`: lectura ordenada por posición o intervalo de páginas, con paginación, deduplicación de representaciones, presupuesto de contexto y progreso explícito de lo pendiente.

Las lecturas directas pasan por el registro de evidencias existente. Conservan procedencia y localizadores, pero no marcan por sí mismas la aplicabilidad ni verifican afirmaciones. Las lecturas que quedaron fuera del presupuesto pueden recuperarse en una llamada posterior. La restauración de acciones conserva el ámbito y los identificadores seleccionados.

## Validación

Las pruebas nuevas usan SQLite y corpus sintéticos con proveedor LLM simulado. Cubren navegación, restricciones de ámbito, paginación y omisiones, SEDIA, modificaciones documentales, trazabilidad/citas y bucles. La consulta de la convocatoria real confirmó que la lectura por páginas encuentra el fragmento indicado. No fue posible completar la prueba con modelo local debido a la indisponibilidad de CUDA descrita arriba.
