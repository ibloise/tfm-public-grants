# Interfaz Streamlit centrada en la conversación

## Funcionalidades conservadas y recuperadas

La revisión del historial (`f253492^:src/public_grants/streamlit_app.py`) confirmó que la interfaz ya ofrecía ficha de convocatoria, selección como contexto, conversación persistente, edición del perfil, reintento de turnos, resolución de referencias y una sección de Actividad y evaluación. La versión actual conserva esas operaciones y vuelve a acercarlas al flujo conversacional.

Desde la ficha o una tarjeta de resultados se puede abrir el detalle, añadir la convocatoria al contexto y pedir una investigación documental o una evaluación de elegibilidad. Las dos últimas acciones crean un turno normal para el orquestador, con la identidad fuente/identificador de la convocatoria seleccionada. No incorporan lógica de agente en Streamlit.

Las recomendaciones y las investigaciones o evaluaciones se muestran debajo de la respuesta del turno que las produjo. Las candidatas no recomendadas quedan en un desplegable. Las evidencias muestran el fragmento, localizador, páginas cuando están disponibles, documento de origen y acceso al original local o a la convocatoria oficial.

## Decisiones de presentación

- El chat ocupa el área principal; la selección de conversación y el modo debug están en la barra lateral.
- El perfil se consulta desde un popover y conserva edición de hechos, certeza e historial de versiones.
- El estado de cada turno queda asociado a la respuesta y colapsado al terminar. Los eventos técnicos se pueden desplegar y el modo debug añade acciones, herramientas, recuperaciones, candidatas, inferencias y artefactos JSON.
- Las referencias de convocatoria se resuelven desde su identidad persistida. La vista no presupone que todo artefacto use `official`: una búsqueda puede almacenar `candidates`.
- Actividad y evaluación mantiene las tablas de análisis detallado y la descarga de la exportación ZIP.

Las pruebas de interfaz usan la base temporal y proveedores sintéticos del proyecto; no ejecutan modelos reales ni consultan servicios externos.
