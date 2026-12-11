# Correctivo del flujo de investigación

## Diagnóstico

El inventario documental incrementaba el mismo contador que las acciones que recuperan evidencia. Al alcanzar dos acciones, el controlador convertía una recomendación de consolidación en una restricción de esquema que dejaba solo `update_memory` y `finish_evaluation`. Una actualización sin referencias fallaba correctamente, pero el esquema podía mantener al agente fuera de la navegación y recuperación necesarias para corregirse.

Además, el fingerprint de configuración identificaba el prompt y el contrato mediante constantes de versión, sin incluir sus contenidos efectivos. Un cambio de comportamiento podía, por tanto, reutilizar una investigación anterior.

## Cambio

El inventario ahora registra descubrimientos nuevos, pero no cuenta como recuperación de evidencia. La consolidación periódica es orientación en el contexto; no restringe el esquema de herramientas. La reserva de presupuesto conserva la última iteración para finalizar, y solo una actualización con hallazgos sustentados puede forzar el cierre antes de esa última iteración. Los errores corregibles de memoria habilitan de nuevo todas las herramientas mientras quede presupuesto.

Las equivalencias repetidas siguen registrándose. Tras repeticiones persistentes sin progreso, el agente recibe una limitación explícita y, si agota el presupuesto, la terminación deja constancia de ese motivo. La validación estricta de `evidence_ids` continúa vigente; `coverage_status=sufficient` exige al menos un hallazgo vinculado a evidencia registrada.

El fingerprint incluye el prompt efectivo, el esquema de acciones efectivo y versiones explícitas del controlador y de las herramientas. Los registros históricos se conservan; una configuración distinta genera una investigación nueva.

## Validación

Las pruebas con SQLite sintética y proveedor LLM simulado cubren inventarios repetidos, navegación consecutiva, búsquedas sin resultados, recuperación tras referencias inválidas, control de repeticiones, consolidación sustentada, agotamiento del presupuesto, cambios de fingerprint, SEDIA y lectura de una resolución presupuestaria modificativa.
