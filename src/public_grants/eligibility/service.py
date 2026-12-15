"""Verificación documental y cumplimiento persistidos en el almacén unificado."""

from __future__ import annotations

import hashlib
import json
import uuid

from sqlalchemy import select

from ..eligibility.decision import consolidate
from ..investigation.service import InvestigationStore
from ..persistence.models import (
    ApplicantProfile,
    Conversation,
    EligibilityEvaluation,
    Finding,
    Grant,
    Investigation,
    ModelInference,
    ProfileFact,
    RequirementAssessment,
    Verification,
)
from .contracts import (
    ASSESS_SCHEMA,
    ASSESS_VERSION,
    RATING,
    VERIFY_SCHEMA,
    VERIFY_VERSION,
)
from .contracts import (
    generate_json as _generate,
)
from .contracts import (
    global_status as _global,
)


def _fp(value):
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode()
    ).hexdigest()


def _req_fp(item):
    return _fp(
        {
            k: item.get(k)
            for k in (
                "statement",
                "kind",
                "obligation",
                "conditions",
                "exceptions",
                "evidence_ids",
            )
        }
    )


def _inventory_fp(
    investigation_id,
    document_identity,
    investigation_status,
    result,
    identified_requirements,
    requirements,
    evidence,
):
    """Identidad del inventario material evaluado, incluidos texto y cobertura."""
    evidence_ids = sorted(
        {
            evidence_id
            for requirement in requirements
            for evidence_id in requirement.get("evidence_ids", [])
        }
    )
    return _fp(
        {
            "investigation_id": investigation_id,
            "document_identity": document_identity,
            "investigation_status": investigation_status,
            "result": {
                key: result.get(key)
                for key in (
                    "scope",
                    "status",
                    "coverage_status",
                    "pending_questions",
                    "contradictions",
                    "coverage_limitations",
                )
            },
            "requirements": requirements,
            "identified_requirements": identified_requirements,
            "evidence": [
                {
                    "evidence_id": evidence_id,
                    "text": evidence[evidence_id].get("text"),
                    "context_text": evidence[evidence_id].get("context_text"),
                    "locator": evidence[evidence_id].get("locator"),
                    "section_hierarchy": evidence[evidence_id].get(
                        "section_hierarchy"
                    ),
                    "document_references": evidence[evidence_id].get(
                        "document_references"
                    ),
                }
                for evidence_id in evidence_ids
            ],
        }
    )


def _semantic_profile(value):
    facts = value.get("facts", {}) if isinstance(value, dict) else {}
    return {
        key: {
            "value": item.get("value"),
            "certainty": item.get("certainty", "explicit"),
        }
        for key, item in sorted(facts.items())
        if isinstance(item, dict) and item.get("certainty", "explicit") == "explicit"
    }


def _grant_context(grant):
    """Project only identifying and concise grant metadata into review prompts."""
    metadata = grant.source_metadata or {}
    primary = metadata.get("primary", {}) if isinstance(metadata, dict) else {}
    context = {
        "official_id": grant.official_id,
        "title": grant.title,
        "source": grant.source_id,
        "description": grant.description,
        "program": grant.program,
        "awarding_body": grant.awarding_body,
    }
    if isinstance(primary, dict):
        summary = primary.get("summary")
        if summary and summary != grant.description and summary != grant.title:
            context["source_summary"] = summary
    if isinstance(metadata, dict):
        for key in ("tiposBeneficiarios", "sectores", "finalidad", "tipoConvocatoria"):
            value = metadata.get(key)
            if value not in (None, "", [], {}):
                context[key] = value
    return {key: value for key, value in context.items() if value not in (None, "", [], {})}


def _model_name(provider, configured):
    return getattr(provider, "model", None) or configured


class EligibilityService:
    def __init__(self, knowledge, *, verifier_provider, compliance_provider):
        self.knowledge = knowledge
        self.sessions = knowledge.sessions
        self.verifier_provider = verifier_provider
        self.compliance_provider = compliance_provider

    def assess(
        self,
        investigation_id,
        applicant_profile,
        *,
        conversation_id=None,
        turn_id=None,
        on_event=None,
    ):
        if not isinstance(applicant_profile, dict):
            raise ValueError("applicant_profile debe ser un objeto JSON.")
        facts = applicant_profile.get("facts")
        if facts is None:
            facts = {
                key: {"value": value, "certainty": "explicit"}
                for key, value in applicant_profile.items()
                if key != "version"
            }
        explicit = {
            k: v
            for k, v in facts.items()
            if isinstance(v, dict) and v.get("certainty", "explicit") == "explicit"
        }
        profile = {"version": applicant_profile.get("version", 0), "facts": explicit}
        with self.sessions() as s:
            investigation = s.get(Investigation, investigation_id)
            if investigation is None:
                raise KeyError(f"No existe la investigación {investigation_id}.")
            grant = s.get(Grant, investigation.grant_id)
            manifest = (investigation.scope or {}).get("manifest", {})
            evaluation_scope = manifest.get("scope", "eligibility")
            if evaluation_scope not in {"eligibility", "focused"}:
                raise ValueError(
                    "La evaluación requiere un inventario de requisitos con scope eligibility."
                )
            memory = dict(investigation.memory or {})
            result = (investigation.scope or {}).get("result") or {}
            if investigation.status not in {"completed", "partial"} or not isinstance(
                result, dict
            ):
                raise ValueError(
                    "La investigación debe ser terminal y estar persistida; no se admiten estados fallidos o en curso."
                )
            if result.get("status") != investigation.status:
                raise ValueError(
                    "El estado persistido de la investigación no coincide con su resultado terminal."
                )
            if result.get("scope") != evaluation_scope:
                raise ValueError(
                    "La investigación no corresponde al inventario de elegibilidad."
                )
            identified_requirements = [
                x
                for x in memory.get("findings", [])
                if x.get("kind") in {"requirement", "condition"}
            ]
            finding_rows = list(
                s.scalars(
                    select(Finding).where(Finding.investigation_id == investigation_id)
                )
            )
            finding_ids = {x.attributes.get("external_id"): x.id for x in finding_rows}
            evidence_rows = InvestigationStore(self.sessions, self.knowledge).evidences(
                investigation_id
            )
            evidence = {x["evidence_id"]: x for x in evidence_rows}
            doc_fp = investigation.document_fingerprint
            terminal_findings = {
                item.get("id"): item
                for item in result.get("findings", [])
                if isinstance(item, dict) and isinstance(item.get("id"), str)
            }
            terminal_evidence_ids = set(result.get("evidence_ids", []))
            for item in identified_requirements:
                persisted = terminal_findings.get(item.get("id"))
                if (
                    persisted is None
                    or persisted.get("statement") != item.get("statement")
                    or persisted.get("kind") != item.get("kind")
                    or persisted.get("evidence_ids") != item.get("evidence_ids")
                    or not set(item.get("evidence_ids", [])).issubset(
                        terminal_evidence_ids
                    )
                ):
                    raise ValueError(
                        "La memoria de requisitos no coincide con los hallazgos terminales persistidos."
                    )
            requirements = []
            unusable_requirements = []
            for item in identified_requirements:
                evidence_ids = item.get("evidence_ids")
                if (
                    isinstance(evidence_ids, list)
                    and evidence_ids
                    and all(
                        isinstance(evidence_id, str) and evidence_id in evidence
                        for evidence_id in evidence_ids
                    )
                ):
                    requirements.append(item)
                else:
                    unusable_requirements.append(
                        {
                            "requirement_id": item.get("id"),
                            "reason": "El requisito no tiene evidencia persistida completa y trazable.",
                        }
                    )
            inventory_fingerprint = _inventory_fp(
                investigation.id,
                doc_fp,
                investigation.status,
                result,
                identified_requirements,
                requirements,
                evidence,
            )
            inventory_sufficient = (
                investigation.status == "completed"
                and result.get("status") == "completed"
                and result.get("coverage_status") == "sufficient"
            )
        model_cfg = self.knowledge.config.models
        inference = self.knowledge.config.inference
        verifier_limits = inference.per_role.get("verification", {})
        compliance_limits = inference.per_role.get("compliance", {})
        self._verification_context = verifier_limits.get(
            "context_tokens", inference.context_tokens
        )
        self._verification_output = verifier_limits.get(
            "max_output_tokens", inference.max_output_tokens
        )
        self._compliance_context = compliance_limits.get(
            "context_tokens", inference.context_tokens
        )
        self._compliance_output = compliance_limits.get(
            "max_output_tokens", inference.max_output_tokens
        )
        call_context = _grant_context(grant)
        verifier_config_fp = _fp(
            {
                "model": model_cfg.verification,
                "context_tokens": self._verification_context,
                "max_output_tokens": self._verification_output,
                "prompt": VERIFY_VERSION,
                "contract": VERIFY_VERSION,
                "call_context": call_context,
            }
        )
        compliance_config_fp = _fp(
            {
                "model": model_cfg.compliance,
                "context_tokens": self._compliance_context,
                "max_output_tokens": self._compliance_output,
                "prompt": ASSESS_VERSION,
                "contract": ASSESS_VERSION,
                "call_context": call_context,
            }
        )
        verifier_model = _model_name(self.verifier_provider, model_cfg.verification)
        compliance_model = _model_name(self.compliance_provider, model_cfg.compliance)
        verifier_identity = getattr(
            self.verifier_provider, "model_identity", {"model": verifier_model}
        )
        compliance_identity = getattr(
            self.compliance_provider, "model_identity", {"model": compliance_model}
        )
        profile_fp = _fp(_semantic_profile(profile))
        if conversation_id:
            with self.sessions() as s:
                previous = list(
                    s.scalars(
                        select(EligibilityEvaluation)
                        .where(
                            EligibilityEvaluation.conversation_id == conversation_id,
                            EligibilityEvaluation.grant_id == grant.id,
                        )
                        .order_by(EligibilityEvaluation.created_at.desc())
                    )
                )
            for old in previous:
                saved = old.result or {}
                models = saved.get("models", {})
                if (
                    saved.get("document_identity") == doc_fp
                    and saved.get("inventory_fingerprint") == inventory_fingerprint
                    and saved.get("profile_fingerprint") == profile_fp
                    and models.get("verifier") == verifier_model
                    and models.get("verifier_identity") == verifier_identity
                    and models.get("compliance") == compliance_model
                    and models.get("compliance_identity") == compliance_identity
                    and models.get("verifier_configuration") == verifier_config_fp
                    and models.get("compliance_configuration") == compliance_config_fp
                    and saved.get("contract_versions")
                    == {"verify": VERIFY_VERSION, "assess": ASSESS_VERSION}
                    and old.status == "completed"
                ):
                    return {**saved, "reused": True}
        verifications = {}
        assessment_items = []
        for requirement in requirements:
            verification = self._verify_requirement(
                requirement,
                evidence,
                manifest,
                investigation_id,
                doc_fp,
                verifier_model,
                verifier_identity,
                verifier_config_fp,
                call_context=call_context,
                conversation_id=conversation_id,
                turn_id=turn_id,
            )
            verifications[requirement["id"]] = verification
            item = self._assess_one(
                requirement,
                verification,
                profile,
                evidence,
                doc_fp,
                compliance_model,
                compliance_identity,
                call_context=call_context,
                conversation_id=conversation_id,
                turn_id=turn_id,
            )
            item["outcome"]["configuration_fingerprint"] = compliance_config_fp
            item["finding_id"] = finding_ids.get(requirement.get("id"))
            assessment_items.append(item)
        conclusion = consolidate(
            assessment_items,
            coverage_open=(
                not inventory_sufficient
                or bool(
                    result.get("pending_questions")
                    or result.get("coverage_limitations")
                )
                or bool(unusable_requirements)
            ),
            scope=evaluation_scope,
            inventory_sufficient=inventory_sufficient,
            contradictions=result.get("contradictions", []),
        )
        if unusable_requirements:
            conclusion["open_requirement_ids"] = list(
                dict.fromkeys(
                    list(conclusion.get("open_requirement_ids", []))
                    + [item["requirement_id"] for item in unusable_requirements]
                )
            )
        technical_status = (
            "not_started"
            if not assessment_items
            else "partial"
            if unusable_requirements
            or any(
                x["outcome"].get("technical_status") != "completed"
                for x in assessment_items
            )
            else "completed"
        )
        status = "completed" if technical_status == "completed" else "partial"
        evaluation_id = str(uuid.uuid4())
        output = {
            "evaluation_id": evaluation_id,
            "investigation_id": investigation_id,
            "grant_id": grant.id,
            "source": grant.source_id,
            "official_id": grant.official_id,
            "document_identity": doc_fp,
            "inventory_fingerprint": inventory_fingerprint,
            "investigation_status": investigation.status,
            "inventory_sufficient": inventory_sufficient,
            "requirements_identified": len(identified_requirements),
            "requirements_evaluated": len(assessment_items),
            "unusable_requirements": unusable_requirements,
            "profile": profile,
            "profile_fingerprint": profile_fp,
            "verifications": list(verifications.values()),
            "requirements": assessment_items,
            "conclusion": conclusion,
            "status": status,
            "technical_status": technical_status,
            "models": {
                "verifier": verifier_model,
                "verifier_identity": verifier_identity,
                "verifier_configuration": verifier_config_fp,
                "compliance": compliance_model,
                "compliance_identity": compliance_identity,
                "compliance_configuration": compliance_config_fp,
            },
            "contract_versions": {"verify": VERIFY_VERSION, "assess": ASSESS_VERSION},
        }
        with self.sessions.begin() as s:
            conversation = (
                s.get(Conversation, conversation_id) if conversation_id else None
            )
            if conversation is None:
                conversation = Conversation(
                    id=str(uuid.uuid4()), state={"origin": "eligibility-direct"}
                )
                s.add(conversation)
                s.flush()
                conversation_id = conversation.id
            profile_row = s.scalar(
                select(ApplicantProfile).where(
                    ApplicantProfile.conversation_id == conversation_id,
                    ApplicantProfile.version == profile.get("version", 0),
                )
            )
            if profile_row is None:
                profile_row = ApplicantProfile(
                    id=str(uuid.uuid4()),
                    conversation_id=conversation_id,
                    version=profile.get("version", 0),
                )
                s.add(profile_row)
                s.flush()
                for name, value in profile.get("facts", {}).items():
                    s.add(
                        ProfileFact(
                            id=str(uuid.uuid4()),
                            profile_id=profile_row.id,
                            name=name,
                            value={"value": value.get("value")},
                            certainty=value.get("certainty", "explicit"),
                        )
                    )
            eval_row = EligibilityEvaluation(
                id=evaluation_id,
                conversation_id=conversation_id,
                grant_id=grant.id,
                profile_id=profile_row.id,
                status=status,
                result=output,
            )
            s.add(eval_row)
            s.flush()
            for item in assessment_items:
                s.add(
                    RequirementAssessment(
                        id=str(uuid.uuid4()),
                        evaluation_id=evaluation_id,
                        finding_id=item.get("finding_id"),
                        status=item["outcome"]["status"],
                        detail=item,
                    )
                )
        return output

    def _verify_requirement(
        self,
        requirement,
        evidence,
        manifest,
        investigation_id,
        doc_fp,
        verifier_model,
        verifier_identity,
        verifier_config_fp,
        *,
        call_context=None,
        conversation_id=None,
        turn_id=None,
    ):
        ids = requirement.get("evidence_ids", [])
        fp = _req_fp(requirement)
        if any(eid not in evidence for eid in ids):
            raise ValueError(f"Evidencia no persistida para {requirement.get('id')}.")
        with self.sessions() as s:
            previous = [
                x
                for x in s.scalars(
                    select(Verification).where(
                        Verification.investigation_id == investigation_id,
                        Verification.finding_id.is_not(None),
                    )
                )
                if x.result.get("requirement_fingerprint") == fp
                and x.result.get("document_identity") == doc_fp
                and x.verifier_model == verifier_model
                and x.result.get("contract_version") == VERIFY_VERSION
                and x.status == "completed"
                and x.result.get("model_identity") == verifier_identity
                and x.result.get("configuration_fingerprint") == verifier_config_fp
            ]
        if previous:
            verification = previous[-1].result
        else:
            payload = {
                "call_context": call_context or manifest.get("call_context"),
                "requirement": requirement,
                "evidence": [
                    {
                        "evidence_id": eid,
                        "text": evidence[eid]["text"],
                        "context_text": evidence[eid].get("context_text"),
                        "locator": evidence[eid].get("locator"),
                        "section_hierarchy": evidence[eid].get("section_hierarchy"),
                    }
                    for eid in ids
                ],
            }
            try:
                answer, metrics = _generate(
                    self.verifier_provider,
                    verifier_model,
                    payload,
                    VERIFY_SCHEMA,
                    context_window=self._verification_context,
                    max_tokens=self._verification_output,
                    system=(
                        "Verifica el requisito frente a las evidencias y al contexto de la convocatoria identificada, sin conocimiento externo. "
                        "Distingue si es requisito del solicitante directo, del consorcio, de beneficiarios finales o de la entidad financiadora; "
                        "separa obligaciones de otros actores y características descriptivas de condiciones de elegibilidad. "
                        "No confundas ausencia de evidencia específica con prueba de inexistencia. Distingue grounding, interpretation y applicability."
                    ),
                    prompt_id=VERIFY_VERSION,
                )
                if any(
                    answer.get(k) not in RATING
                    for k in ("grounding", "interpretation", "applicability")
                ):
                    raise ValueError("Categoría de verificación inválida.")
                global_status = _global(answer)
                verification = {
                    "requirement_id": requirement["id"],
                    "requirement_fingerprint": fp,
                    "document_identity": doc_fp,
                    "evidence_ids": ids,
                    "model": verifier_model,
                    "model_identity": verifier_identity,
                    "contract_version": VERIFY_VERSION,
                    "configuration_fingerprint": verifier_config_fp,
                    "technical_status": "completed",
                    **answer,
                    "global_status": global_status,
                # partial/uncertain findings are usable for provisional checks;
                # only supported evidence can support a definitive decision.
                "policy_accepted": global_status == "supported",
                "verification_usable": global_status in {"supported", "partially_supported", "indeterminate"},
                    "metrics": metrics,
                }
                status = "completed"
                error = None
            except Exception as exc:
                verification = {
                    "requirement_id": requirement["id"],
                    "requirement_fingerprint": fp,
                    "document_identity": doc_fp,
                    "evidence_ids": ids,
                    "model": verifier_model,
                    "model_identity": verifier_identity,
                    "contract_version": VERIFY_VERSION,
                    "configuration_fingerprint": verifier_config_fp,
                    "technical_status": "error",
                    "error": {"type": type(exc).__name__, "message": str(exc)},
                }
                status = "error"
                error = str(exc)
            with self.sessions.begin() as s:
                finding = s.scalar(
                    select(Finding).where(
                        Finding.investigation_id == investigation_id,
                        Finding.attributes["external_id"].as_string()
                        == requirement["id"],
                    )
                )
                row = Verification(
                    id=str(uuid.uuid4()),
                    investigation_id=investigation_id,
                    finding_id=finding.id if finding else None,
                    verifier_model=verifier_model,
                    status=status,
                    result=verification,
                )
                s.add(row)
                if not getattr(self.verifier_provider, "model_service_traced", False):
                    s.add(
                        ModelInference(
                            id=str(uuid.uuid4()),
                            conversation_id=conversation_id,
                            turn_id=turn_id,
                            requested_model=verifier_model,
                            effective_model=verifier_model,
                            tokens_input=(verification.get("metrics") or {}).get(
                                "input_tokens"
                            ),
                            tokens_output=(verification.get("metrics") or {}).get(
                                "output_tokens"
                            ),
                            latency_ms=(verification.get("metrics") or {}).get(
                                "latency_ms"
                            ),
                            status=status,
                            error=error,
                            attempts=[
                                {
                                    "domain": "eligibility-verification",
                                    "contract_version": VERIFY_VERSION,
                                    "requirement_fingerprint": fp,
                                    "model_identity": verifier_identity,
                                    "metrics": verification.get("metrics"),
                                }
                            ],
                        )
                    )
        return verification

    def _assess_one(
        self,
        requirement,
        verification,
        profile,
        evidence,
        doc_fp,
        model,
        identity,
        *,
        call_context=None,
        conversation_id=None,
        turn_id=None,
    ):
        metrics = {}
        error = None
        usable = verification.get("verification_usable") or verification.get("policy_accepted")
        if verification.get("technical_status") != "completed":
            outcome = {
                "status": "unknown",
                "justification": "La verificación documental no se completó técnicamente.",
                "profile_facts_used": [],
                "additional_information_needed": [],
                "technical_status": "error",
            }
        elif not usable:
            outcome = {
                "status": "unknown",
                "justification": "La verificación no permite fundamentar una evaluación de cumplimiento.",
                "profile_facts_used": [],
                "additional_information_needed": ["Revisar la fundamentación documental."],
                "technical_status": "completed",
            }
        else:
            payload = {
                "call_context": call_context or {},
                "applicant_profile": profile,
                "requirement": {
                    k: requirement.get(k)
                    for k in ("statement", "obligation", "conditions", "exceptions")
                },
                "evidence": [
                    {"evidence_id": eid, "text": evidence[eid]["text"]}
                    for eid in requirement.get("evidence_ids", [])
                ],
            }
            try:
                answer, metrics = _generate(
                    self.compliance_provider,
                    model,
                    payload,
                    ASSESS_SCHEMA,
                    context_window=self._compliance_context,
                    max_tokens=self._compliance_output,
                    system=(
                        "Evalúa si el requisito verificado se aplica a esta convocatoria y a este solicitante. "
                        "No inventes hechos desconocidos ni los completes con conocimiento externo. Sí puedes deducir consecuencias lógicas "
                        "de hechos explícitos: por ejemplo, una solicitud individual no satisface una composición mínima de varios solicitantes. "
                        "Si los hechos conocidos demuestran el incumplimiento, indica not_met y no pidas datos que no cambiarían esa conclusión. "
                        "Usa unknown solo si la información es realmente insuficiente. Distingue el sujeto: solicitante directo, consorcio, "
                        "beneficiarios finales o entidad financiadora. No atribuyas obligaciones de otros actores al solicitante ni confundas "
                        "descripciones del programa con requisitos de elegibilidad. Conserva la incertidumbre de la verificación: un resultado "
                        "provisional no basta para una decisión definitiva."
                    ),
                    prompt_id=ASSESS_VERSION,
                )
                if answer.get("status") not in {
                    "met",
                    "not_met",
                    "unknown",
                    "not_applicable",
                }:
                    raise ValueError("Estado de cumplimiento no admitido.")
                if answer.get("applicability") not in {
                    "applicable",
                    "not_applicable",
                    "unknown",
                }:
                    raise ValueError("Aplicabilidad no admitida.")
                if answer.get("condition_status") not in {
                    "satisfied",
                    "not_satisfied",
                    "unresolved",
                    "not_applicable",
                }:
                    raise ValueError("Estado de condición no admitido.")
                if any(
                    not isinstance(answer.get(k), list)
                    or any(not isinstance(v, str) for v in answer[k])
                    for k in ("profile_facts_used", "additional_information_needed")
                ):
                    raise ValueError(
                        "Listas de perfil o información pendiente no válidas."
                    )
                outcome = {
                    **answer,
                    "provisional": not bool(verification.get("policy_accepted")),
                    "technical_status": "completed",
                    "metrics": metrics,
                    "model_identity": identity,
                    "contract_version": ASSESS_VERSION,
                }
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
                outcome = {
                    "status": "unknown",
                    "justification": f"Error técnico: {type(exc).__name__}: {exc}",
                    "profile_facts_used": [],
                    "additional_information_needed": [],
                    "technical_status": "error",
                }
        with self.sessions.begin() as s:
            effective = (
                (identity or {}).get("model")
                if isinstance(identity, dict)
                else identity
            )
            if not getattr(self.compliance_provider, "model_service_traced", False):
                s.add(
                    ModelInference(
                        id=str(uuid.uuid4()),
                        conversation_id=conversation_id,
                        turn_id=turn_id,
                        requested_model=model,
                        effective_model=effective,
                        tokens_input=metrics.get("input_tokens"),
                        tokens_output=metrics.get("output_tokens"),
                        latency_ms=metrics.get("latency_ms"),
                        status="failed" if error else "complete",
                        error=error,
                        attempts=[
                            {
                                "domain": "eligibility-compliance",
                                "contract_version": ASSESS_VERSION,
                                "requirement_fingerprint": _req_fp(requirement),
                                "document_identity": doc_fp,
                                "profile_fingerprint": _fp(_semantic_profile(profile)),
                                "model_identity": identity,
                            }
                        ],
                    )
                )
        return {
            "requirement": requirement,
            "requirement_fingerprint": _req_fp(requirement),
            "verification": verification,
            "verification_fingerprint": verification.get("requirement_fingerprint"),
            "outcome": outcome,
            "finding_id": None,
        }
