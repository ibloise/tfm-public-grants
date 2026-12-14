# Diseño experimental

EVAL-006 cambia el punto de entrada: invoca `KnowledgeService`, `investigate`, `EligibilityService` y, solo para M01–M04, `ApplicationService.run_assistant_turn()`. Es una evaluación condicionada por componente y no equivale a resultados end-to-end de EVAL-005B-FIX2.

D ejecuta seis consultas originales con recuperación híbrida y filtros temporales operativos, una sola vez. R ejecuta R01–R12 con A y C. E ejecuta E01–E08 con A y C; cada inventario se investiga una vez por convocatoria/configuración y se aplica a los dos perfiles del par, sin compartirlo entre modelos. M ejecuta cuatro conversaciones con A y tres turnos cada una, como bloque exploratorio.

Los escenarios, perfiles, referencias, corpus, 20 caracterizaciones y parámetros de recuperación no se modifican. Las referencias solo determinan la convocatoria y el perfil de entrada; el investigador recibe la pregunta y documentación accesible por las herramientas operativas, no respuestas ni evidencia de referencia. Los resultados parciales y errores se conservan. No se puntúa calidad semántica en este hito.
