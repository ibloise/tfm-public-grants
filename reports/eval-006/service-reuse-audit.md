# Auditoría de reutilización

| Operación experimental | Punto de entrada operativo | Persistencia/artefacto |
|---|---|---|
| Buscar convocatorias | `KnowledgeService.search_grants()` / `CorpusRetrieval.search_grants()` | `SearchRun`; rankings híbridos y posiciones lexical/vector |
| Recuperar evidencias | `investigate()` → controlador y herramientas de investigación existentes | `Investigation`, evidencias y hallazgos |
| Verificar requisitos | `EligibilityService._verify_requirement()` mediante `EligibilityService.assess()` | `Verification` |
| Evaluar cumplimiento | `EligibilityService._assess_one()` mediante `EligibilityService.assess()` | `EligibilityEvaluation`, `RequirementAssessment` |
| Consolidar decisión | `eligibility.decision.consolidate()` invocado por el servicio | resultado de `EligibilityEvaluation` |
| Perfil | contrato existente del servicio de elegibilidad (`facts`, `certainty`) | `ApplicantProfile` y `ProfileFact` |
| Conversación | `ApplicationService.create_conversation()` y `run_assistant_turn()` | `Conversation`, `Turn`, mensajes y trazas |
| Exportar conversación | `ApplicationService.export_conversation()` | ZIP de exportación existente |
| Proveedores/trazas | `ModelRuntime.role_provider()` | `ModelInference` con proveedor, modelo, tokens y latencia |

El ejecutor solo resuelve la convocatoria experimental predefinida y proyecta los hechos ya presentes en E01–E08 al contrato estructurado de perfil. No proporciona requisitos o evidencias de referencia a los servicios. Los inventarios E se comparten solo entre los dos perfiles del mismo par, dentro de la misma configuración y convocatoria; A y C nunca comparten inventarios.
