# AGENTS.md — public-grants

## 1. Objetivo del proyecto

`public-grants` es una aplicación de adquisición, procesamiento y recuperación de información sobre convocatorias públicas de financiación.

La aplicación proporciona un asistente conversacional basado en LLM y RAG capaz de:

- Recomendar oportunidades de financiación.
- Responder preguntas abiertas sobre convocatorias.
- Investigar documentación oficial.
- Identificar requisitos, condiciones y excepciones.
- Verificar documentalmente los requisitos.
- Evaluar la elegibilidad de un solicitante.
- Fundamentar sus respuestas mediante evidencias trazables.

El proyecto tiene carácter académico. Se priorizan la corrección funcional, simplicidad arquitectónica, reproducibilidad y capacidad de evaluación.

Las fuentes iniciales son:

- BDNS / SNPSAP.
- EU Funding & Tenders Portal / SEDIA.

## 2. Principios generales de desarrollo

- Código Python sencillo, legible y mantenible.
- Diseñar antes de implementar cambios estructurales.
- Evitar sobreingeniería y abstracciones innecesarias.
- Reutilizar componentes existentes.
- Mantener responsabilidades claras.
- Evitar duplicidades funcionales.
- No introducir dependencias sin justificación.
- Preferir soluciones deterministas cuando el problema no requiera un LLM.
- No introducir servicios externos o infraestructura distribuida sin autorización.
- Documentar en español.
- Comunicar explícitamente las limitaciones y decisiones no especificadas.

## 3. Organización por dominios

La arquitectura del paquete debe organizarse por dominios funcionales y responsabilidades, nunca por hitos de desarrollo.

Los identificadores de planificación, tales como AGENT-001, RAG-003, DATA-004 o EXP-001, pertenecen exclusivamente a la documentación y planificación del proyecto.

Está prohibido utilizarlos como base para nombrar u organizar:

- Paquetes Python.
- Módulos.
- Clases.
- Funciones.
- Servicios.
- Tablas.
- Bases de datos.
- Directorios operativos.
- Archivos de configuración.
- Perfiles de recuperación.
- Almacenes de información.

Los hitos no constituyen componentes arquitectónicos.

Antes de implementar una funcionalidad, identificar el dominio al que pertenece y revisar si existe una implementación reutilizable.

Cuando un hito modifica una funcionalidad existente, debe modificar o sustituir el componente correspondiente. No crear una implementación paralela identificada por el nuevo hito.

Los nombres deben expresar responsabilidades funcionales.

El árbol del paquete debe ser comprensible sin conocer el historial de desarrollo.

## 4. Dominios funcionales

La aplicación contempla los siguientes dominios:

- Adquisición.
- Catálogo de convocatorias.
- Procesamiento documental.
- Recuperación de información.
- Caracterización de convocatorias.
- Investigación documental.
- Verificación y elegibilidad.
- Asistente conversacional.
- Gestión de modelos.
- Persistencia.
- Interfaces de usuario.

La correspondencia entre dominios y paquetes puede adaptarse a las necesidades del código.

No crear un paquete, clase o capa únicamente porque aparezca en una descripción arquitectónica.

Las responsabilidades y dependencias efectivas deben prevalecer sobre la simetría formal de la estructura del proyecto.

## 5. Persistencia y fuente única de verdad

La aplicación dispone de una única base de datos SQLite operativa.

La ubicación predeterminada es:

```text
data/public_grants.sqlite3
```

Los documentos originales y las representaciones derivadas se almacenan en:

```text
data/storage/
```

Utilizar:

- SQLAlchemy 2.
- Alembic.
- Claves foráneas.
- Transacciones.
- SQLite FTS5.
- Embeddings almacenados como BLOB en la misma base de datos.

La base de datos es la fuente de verdad del estado de la aplicación.

No introducir bases de datos adicionales por agente, dominio, funcionalidad, experimento o hito.

No utilizar JSON, JSONL, CSV ni ZIP como mecanismos paralelos de persistencia operativa.

Se permite almacenar documentos originales y representaciones documentales en formatos apropiados dentro del almacén documental, siempre que estén registrados y referenciados desde la base de datos.

Los formatos JSON también pueden utilizarse dentro de columnas de la base de datos cuando exista una justificación funcional.

`reports/` contiene exclusivamente informes y exportaciones derivadas. Ningún componente operativo debe depender de sus archivos.

## 6. Acceso común al conocimiento

Streamlit, CLI y agentes deben utilizar los mismos servicios de acceso al conocimiento.

No implementar catálogos, buscadores o normalizadores independientes para cada interfaz.

Toda convocatoria incorporada al catálogo debe ser visible para la aplicación.

Toda convocatoria correctamente indexada debe ser recuperable por los agentes.

Todo fragmento documental correctamente preparado debe estar disponible para investigación dentro de su ámbito correspondiente.

No puede existir una discrepancia silenciosa entre el corpus disponible y el corpus accesible a los agentes.

Las limitaciones de preparación, cobertura e integridad deben identificarse explícitamente.

## 7. Adquisición controlada

La adquisición se controla mediante un manifiesto declarativo de convocatorias.

El manifiesto limita exclusivamente las adquisiciones que debe realizar el sistema.

No utilizar el manifiesto como filtro posterior del catálogo, recuperación documental, asistentes o interfaz.

Las convocatorias previamente incorporadas permanecen disponibles salvo retirada explícita.

No realizar adquisiciones masivas sin autorización.

No consultar APIs externas durante conversaciones o investigaciones documentales.

La adquisición y actualización de fuentes externas constituyen operaciones explícitas e independientes del uso conversacional.

## 8. Ciclo de vida documental

Mantener un flujo incremental y reanudable:

1. Adquisición.
2. Normalización.
3. Procesamiento documental.
4. Fragmentación.
5. Indexación léxica.
6. Generación de embeddings.
7. Caracterización de convocatorias.
8. Indexación de convocatorias.
9. Verificación de preparación e integridad.

Cada etapa debe poder determinar qué elementos están pendientes, completados, desactualizados o presentan errores.

No repetir procesamiento, embeddings o inferencias válidas innecesariamente.

Conservar originales, hashes, versiones y procedencia.

La modificación de una convocatoria no debe invalidar el conocimiento de otras convocatorias no afectadas.

Distinguir preparación técnica de cobertura documental y normativa.

No interpretar una ausencia de información como evidencia de ausencia de requisitos legales.

## 9. Recuperación de información

La recuperación debe operar sobre el corpus completo disponible, sin depender de pilotos ni muestras experimentales.

Mantener:

- Recuperación léxica mediante BM25 y FTS5.
- Recuperación vectorial mediante embeddings.
- Fusión híbrida mediante RRF.
- Procedencia documental.
- Identidad de fragmentos y representaciones.
- Filtros estructurados.
- Configuración explícita de modelos y perfiles.

La ausencia de caracterización LLM no debe excluir una convocatoria del buscador.

Utilizar los metadatos oficiales como representación alternativa.

Los filtros objetivos deben implementarse en Python o SQL y aplicarse antes de establecer los rankings.

No utilizar un LLM para resolver operaciones que puedan realizarse mediante filtros deterministas fiables.

No modificar los algoritmos de recuperación sin una necesidad identificada y justificada.

## 10. Arquitectura agéntica

Mantener responsabilidades diferenciadas entre:

- Orquestación conversacional.
- Investigación documental.
- Verificación documental.
- Evaluación de elegibilidad.

El orquestador interpreta las consultas, mantiene el contexto conversacional y utiliza herramientas especializadas.

La investigación documental debe permitir recuperación iterativa, ampliación de contexto y registro de hallazgos.

La elegibilidad debe distinguir la identificación de requisitos de su evaluación frente al perfil del solicitante.

No construir un motor determinista de elegibilidad que sustituya la interpretación documental mediante LLM.

Las herramientas deterministas deben facilitar la recuperación, validación estructural y trazabilidad.

No crear nuevos agentes cuando las capacidades puedan incorporarse a los servicios existentes.

No utilizar el LLM para reconstruir identificadores, relaciones o referencias que la aplicación pueda resolver directamente.

## 11. Evidencias y referencias

Toda afirmación documental relevante debe poder vincularse a evidencias identificables.

Conservar:

- Convocatoria.
- Captura.
- Documento.
- Representación documental.
- Fragmento.
- Localizador.
- Página y sección, cuando existan.

Utilizar referencias conversacionales breves y estables, resueltas mediante Python.

Mantener la procedencia histórica de las investigaciones y evaluaciones.

No mezclar silenciosamente evidencias de versiones documentales incompatibles.

No aceptar referencias inexistentes ni presentar afirmaciones no verificadas como hechos confirmados.

## 12. Modelos y ejecución

Centralizar la configuración de modelos en la configuración operativa de la aplicación.

No dispersar nombres de modelos, parámetros y límites de contexto entre scripts.

La selección de modelos y perfiles debe ser explícita.

No seleccionar perfiles únicamente por orden de creación.

El usuario autoriza la utilización de GPU para la ejecución de modelos locales.

Para modelos locales:

- Ejecutar en GPU.
- Verificar que el runtime confirma el uso efectivo de GPU.
- Comprobar la identidad del modelo.
- Comprobar la ventana de contexto efectiva.
- Controlar el presupuesto de generación.
- No permitir fallback silencioso a CPU.

Si no puede confirmarse una ejecución compatible, detener la operación e informar del bloqueo.

Los proveedores remotos autorizados se gestionarán conforme a sus propios contratos y configuraciones.

No descargar modelos automáticamente.

No ejecutar inferencias reales ni operaciones prolongadas durante tareas de desarrollo salvo autorización explícita para esa tarea.

Utilizar proveedores simulados para las pruebas automatizadas.

## 13. Configuración

Mantener una configuración operativa centralizada.

Los valores predeterminados deben ser coherentes entre CLI, interfaz y servicios.

No introducir configuraciones específicas por hitos o experimentos.

No cambiar modelos, prompts, algoritmos o parámetros previamente acordados sin justificación.

Registrar la configuración efectiva utilizada en las ejecuciones relevantes.

## 14. Interfaces

Streamlit y CLI son capas de presentación.

No deben implementar lógica de negocio, recuperación, persistencia o evaluación independiente.

Los servicios funcionales deben poder utilizarse sin depender de Streamlit.

Mantener un único punto de entrada operativo por interfaz.

Utilizar el estado de sesión de Streamlit exclusivamente para estado temporal de interfaz.

No mantener copias persistentes del conocimiento ni del catálogo fuera de la persistencia común.

## 15. Gestión del código histórico

El historial de Git conserva las implementaciones anteriores.

Cuando una funcionalidad sea sustituida:

- Actualizar los consumidores.
- Eliminar la implementación obsoleta cuando deje de ser necesaria.
- Eliminar imports y dependencias redundantes.
- Actualizar pruebas y documentación.

No conservar indefinidamente código legacy, aliases, wrappers o adaptadores cuya única finalidad sea mantener estructuras históricas.

Las transiciones temporales deben estar justificadas y tener un criterio explícito de retirada.

No eliminar migraciones necesarias, documentación histórica relevante ni artefactos del usuario sin autorización.

## 16. Validación y reproducibilidad

La validación se realiza sobre la aplicación integrada y su corpus operativo.

No crear infraestructuras experimentales independientes para cada evaluación.

Registrar las identidades documentales, versiones, modelos, configuraciones, prompts y parámetros utilizados.

Conservar métricas de recuperación, inferencia, latencia, errores y reutilización.

Distinguir candidatos recuperados de recomendaciones efectivas.

No atribuir costes históricos a ejecuciones actuales.

Los informes de validación son resultados derivados, no fuentes operativas de conocimiento.

## 17. Pruebas

Utilizar pytest.

Las pruebas ordinarias deben:

- Ejecutarse sin conexión externa.
- Utilizar bases de datos temporales.
- Utilizar corpus sintéticos.
- Simular APIs externas.
- Simular modelos y procesadores costosos.
- Comprobar integridad referencial.
- Comprobar coherencia entre catálogo e índices.
- Comprobar idempotencia.
- Comprobar reanudación tras errores.
- Verificar ausencia de regresiones.

Mantener las pruebas de integración real separadas y opcionales.

No ejecutar pruebas que consulten servicios reales, descarguen documentos o realicen inferencias sin autorización explícita.

No declarar una implementación validada con modelos reales únicamente porque supere pruebas simuladas.

## 18. Contratos de fuentes externas

Consultar las especificaciones oficiales y los contratos conservados en el repositorio.

BDNS:

- `docs/api/bdns/openapi.json`
- https://www.infosubvenciones.es/bdnstrans/doc/swagger

SEDIA:

- `docs/api/eu/README.md`
- https://ec.europa.eu/info/funding-tenders/opportunities/portal/screen/support/apis

Las especificaciones oficiales prevalecen sobre ejemplos de terceros.

No inventar endpoints, parámetros, campos o semánticas.

Documentar cualquier ambigüedad.

Conservar los datos originales de las fuentes.

## 19. Documentación arquitectónica

Mantener `docs/architecture.md` como descripción de la arquitectura funcional vigente.

Mantener el README actualizado con instrucciones operativas reales.

La documentación de hitos de desarrollo puede conservarse en `docs/development/`.

Distinguir claramente documentación histórica de documentación vigente.

No utilizar las decisiones temporales de un hito anterior como reglas permanentes cuando hayan sido sustituidas.

## 20. Finalización de tareas

Al finalizar una tarea de desarrollo:

- Revisar la coherencia arquitectónica de los cambios.
- Eliminar código sustituido cuando corresponda.
- Ejecutar las pruebas aplicables.
- Actualizar la documentación afectada.
- Comunicar pruebas realizadas y omitidas.
- Identificar limitaciones pendientes.
- Proporcionar comandos de ejecución cuando sean relevantes.

No avanzar automáticamente a otros hitos.

No realizar cambios fuera del repositorio sin autorización.

No introducir funcionalidades adicionales que no sean necesarias para cumplir el objetivo de la tarea.
