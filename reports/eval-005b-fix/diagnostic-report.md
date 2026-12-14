# Diagnóstico a partir de trazas persistidas

## Método y alcance

Se inspeccionaron los artefactos de `reports/eval-005b/`, la salida fallida previa de `reports/eval-005b-final/`, el piloto corregido `reports/eval-005b-fix/pilot-final/` y los registros de inferencia/acciones. Los agregados de la ejecución original muestran 130 acciones `investigation:list_documents` frente a 144 acciones del investigador en total, coherente con el recuento reportado. Los registros históricos no conservan siempre el esquema JSON efectivo ni la respuesta wire del proveedor; donde no existe, se identifica esa limitación y se usa inspección del adaptador/código, sin inventar una respuesta raw.

## 1. Objetos abiertos y argumentos vacíos de Luna

- **Observado:** el orquestador y el investigador llegaron a seleccionar acciones reconocidas, pero Luna devolvía `{}` como argumentos en la ejecución original; muchas terminaban como `invalid_action`. La configuración C original no llegó a ninguna conversación válida y solo persistió acciones inválidas.
- **Entrada/esquema efectivos:** los contratos funcionales declaran `arguments` como objeto abierto (`type: object`). El adaptador Codex CLI materializaba `additionalProperties` ausente como `false`, cerrando el objeto sin propiedades. Las trazas originales no conservaron el JSON Schema wire exacto para cada llamada.
- **Respuesta/acción/validación:** el resultado visible fue una acción con argumentos vacíos; la validación del contrato rechazó acciones que necesitaban propiedades. El smoke posterior al cambio conserva esquema adaptado, respuesta de transporte y payload restaurado en `smoke-test-results.json`; las cuatro combinaciones Qwen/Luna × orquestación/investigación emitieron argumentos no vacíos y válidos.
- **Causa y cambio:** pérdida de semántica JSON Schema en el adaptador, no prueba de incapacidad del modelo. Ahora los objetos abiertos se transportan como JSON serializado y se restauran antes de la validación funcional; los objetos cerrados conservan su validación estricta.

## 2. Filtros opcionales vacíos de Qwen

- **Observado:** trazas originales contienen `search_calls` con `filters.identifier` vacío o compuesto por espacios; el validador trataba el valor como identificador exacto y terminaba la acción como inválida.
- **Entrada/modelo/acción:** Qwen emitió búsqueda temática con filtro opcional vacío.
- **Validación/estado:** fallo de contrato de la acción; en algunas conversaciones terminó la interacción sin recuperación útil.
- **Causa y cambio:** el contrato no normalizaba “sin filtro”. Cadenas vacías o whitespace de filtros opcionales ahora se omiten, sin inventar valores. Los identificadores oficiales no vacíos continúan siendo búsquedas exactas; errores de identificador no degradan a búsqueda semántica.

## 3. Inventario repetitivo del investigador

- **Observado:** ejecución original: `list_documents` ocupó 130/144 acciones de investigador; no hubo `search_evidence`, `read_document`, `read_evidence`, `expand_evidence` ni `update_memory`.
- **Entrada/contexto:** el controlador proyectaba información de inventario insuficiente para distinguir documentos ya examinados de los pendientes, y la descripción de navegación favorecía continuar el listado. La traza guarda resultados de herramientas, pero el contexto resumido no hacía visibles todos los IDs/resultados de forma útil.
- **Respuesta/acción/validación:** llamadas repetidas a `list_documents` eran formalmente válidas, sin progreso material hacia lectura o evidencia; por tanto, no eran errores de proveedor sino un bucle funcional del investigador/controlador.
- **Causa y cambio:** se añadió al contexto el inventario efectivo con IDs, estado y alternativas; tras dos repeticiones exactas sin progreso se bloquea esa combinación y se informa al LLM de opciones restantes, sin ampliar el presupuesto.
- **Resultado corregido:** M01 usa `search_evidence`, `read_evidence`, `update_memory` y otras acciones de contenido en A/B/C. Hay fallos residuales de lectura (`read_document` con clave que no pertenece a la convocatoria/captura) y conclusiones de investigación parciales.

## 4. Ausencia de `assess_call` y de verificación/compliance

- **Observado:** ejecución original: cero acciones `assess_call`, cero llamadas a roles de verificación/compliance.
- **Entrada/modelo:** el orquestador recibía solicitudes de elegibilidad, pero el prompt no resaltaba la delegación cuando se preguntaba por requisitos individuales o faltaban datos. Problemas de búsqueda y selección de convocatoria también impedían llegar al servicio.
- **Respuesta/acción/validación:** en el piloto corregido, A llama `assess_call`, pero el inventario queda `partial/unknown`; B primero intenta evaluar antes de seleccionar (error recuperable), luego el inventario queda parcial. C no invoca `assess_call` en E01. Ninguna configuración registra inferencias de verificación y compliance ni una evaluación material completa.
- **Causa y cambio:** se aclaró en instrucciones que una petición de comprobar un requisito individual también usa `assess_call`, previa selección explícita. No se añadió clasificador de intenciones ni requisitos sintéticos.
- **Estado:** bloqueante para aceptar el piloto. La ejecución adicional E03 no envió mensajes: la inicialización de GPU falló antes de invocar el agente.

## Estado conversacional y observabilidad

El piloto corregido registra 12/12 conversaciones y 18/18 turnos como completados a nivel de conversación/turno; ello no convierte automáticamente en completas las investigaciones internas. Las trazas muestran explícitamente resultados `partial`, inventarios incompletos, errores por acción y los roles realmente llamados. No es un mero error de exportación: la ausencia de acciones de verificación/compliance también se confirma en inferencias y artefactos persistidos.
