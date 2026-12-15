"""Herramientas del dominio y sus operaciones sobre el estado de ejecución."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select

from ..catalog.temporal import temporal_status
from ..eligibility.service import EligibilityService
from ..investigation.service import investigate
from ..persistence.models import Grant, Investigation
from .artifacts import (
    _artifact_evaluation_ids,
    _artifact_evidence_ids,
    _bounded_value,
    _compact,
)
from .store import _jsonable


@dataclass(frozen=True)
class TurnContext:
    user_message_id: str | None = None
    turn_id: str | None = None


class ConversationTools:
    """Implementa las herramientas conversacionales sobre servicios comunes."""

    def __init__(
        self,
        *,
        knowledge,
        store,
        conversation_id,
        investigator_provider,
        verifier_provider,
        compliance_provider,
        on_event=None,
    ):
        self.knowledge = knowledge
        self.investigator_provider = investigator_provider
        self.verifier_provider = verifier_provider
        self.compliance_provider = compliance_provider
        self.store = store
        self.conversation_id = conversation_id
        self.turn = TurnContext()
        self.on_event = on_event
        self.corpus = "unified-corpus"
        self.verifier_model = knowledge.config.models.verification
        self.assessment_model = knowledge.config.models.compliance
        self.evaluator_model = knowledge.config.models.investigation
        self.search_profiles = {"catalog-search-v1"}
        self.default_search_profile = "catalog-search-v1"
        self.requested_search_profile = "catalog-search-v1"
        self.lock_search_profile = True

    def _search(self, query, filters, limit, profile):
        mapped = {}
        if filters.get("source"):
            mapped["source"] = filters["source"]
        if filters.get("identifier") is not None:
            mapped["identifier"] = filters["identifier"]
        for key in (
            "temporal_states",
            "opening_from",
            "opening_to",
            "closing_from",
            "closing_to",
            "overlaps_from",
            "overlaps_to",
            "include_historical",
            "reference_date",
        ):
            if key in filters:
                mapped[key] = filters[key]
        for source_key, target in (
            ("application_period_start", "overlaps_from"),
            ("application_period_end", "overlaps_to"),
        ):
            if source_key in filters:
                mapped[target] = filters[source_key]
        temporal = filters.get("temporal")
        explicit = any(
            key in filters
            for key in (
                "temporal_states",
                "opening_from",
                "opening_to",
                "closing_from",
                "closing_to",
                "overlaps_from",
                "overlaps_to",
                "application_period_start",
                "application_period_end",
                "include_historical",
            )
        )
        if temporal == "any":
            mapped["include_historical"] = True
        elif temporal in {"active", "open"} and not explicit:
            mapped["temporal_states"] = {"open", "upcoming", "unknown"}
        elif temporal in {"closed", "upcoming", "unknown"}:
            mapped["temporal_states"] = {temporal}
        elif not explicit:
            mapped["temporal_states"] = {"open", "upcoming", "unknown"}
        found = self.knowledge.search_grants(query, limit=limit, **mapped)
        out = []
        for row in found:
            g = row["grant"]
            tags = row.get("characterization") or {}
            out.append(
                {
                    "source": g.source_id,
                    "identifier": g.official_id,
                    "title": g.title,
                    "description": g.description,
                    "programme": g.program,
                    "status": g.official_status,
                    "opening_date": g.opening_at,
                    "closing_date": g.closing_at,
                    "budget": g.budget_amount,
                    "url": g.official_url,
                    "score": row["score"],
                    "position": row["position"],
                    "representation_id": row.get("representation_id"),
                    "temporal_state": row["temporal_state"],
                    "characterization": tags,
                    "summary": tags.get("summary"),
                    "topics": tags.get("topics", []),
                    "sectors": tags.get("sectors", []),
                    "activities": tags.get("activities", []),
                    "target_entities": tags.get("target_entities", []),
                    "geographic_scope": tags.get("geographic_scope", []),
                    "participation_mode": tags.get("participation_mode"),
                    "funding_type": tags.get("funding_type"),
                }
            )
        return out

    def search_calls(
        self,
        query,
        filters=None,
        top_k=10,
        index_profile=None,
        search_purpose="discovery",
    ):
        normalized = self.normalize_search_arguments(
            {
                "query": query,
                "filters": filters or {},
                "top_k": top_k,
                "index_profile": index_profile,
                "search_purpose": search_purpose,
            }
        )
        filters = dict(normalized["filters"])
        search_purpose = normalized.get("search_purpose", "discovery")
        identifier = filters.get("identifier")
        if identifier is not None:
            filters["identifier"] = identifier
            normalized["query"] = identifier
        else:
            filters.setdefault(
                "reference_date", datetime.now(timezone.utc).date().isoformat()
            )
        explicit = any(
            key in filters
            for key in (
                "temporal_states",
                "opening_from",
                "opening_to",
                "closing_from",
                "closing_to",
                "overlaps_from",
                "overlaps_to",
                "application_period_start",
                "application_period_end",
                "include_historical",
            )
        )
        if (
            not identifier
            and search_purpose == "known_call"
            and not explicit
            and "temporal" not in filters
        ):
            filters["include_historical"] = True
        elif not identifier and not explicit and "temporal" not in filters:
            filters["temporal"] = "active"
        resolution = {"status": "ranked_search", "matched_identities": []}
        if identifier and search_purpose == "known_call":
            rows = self._catalog_search_exact(identifier, filters, top_k)
            if rows:
                resolution = {
                    "status": "exact_identifier",
                    "matched_identities": [
                        {"source": row["source"], "identifier": row["identifier"]}
                        for row in rows
                    ],
                }
            else:
                # Algunos modelos colocan el título en filters.identifier. Solo
                # se interpreta como título ante una coincidencia exacta del
                # nombre del catálogo; un ID inválido nunca cae a búsqueda temática.
                title_matches = [
                    grant
                    for grant in self._known_call_matches(
                        identifier, source=filters.get("source")
                    )
                    if self._normalize_call_name(grant.title)
                    == self._normalize_call_name(identifier)
                ]
                if title_matches:
                    filters.pop("identifier", None)
                    if filters.get("temporal") == "active":
                        filters.pop("temporal")
                    if not any(
                        key in filters
                        for key in (
                            "temporal_states", "opening_from", "opening_to",
                            "closing_from", "closing_to", "overlaps_from",
                            "overlaps_to", "application_period_start",
                            "application_period_end", "include_historical",
                        )
                    ):
                        filters["include_historical"] = True
                    rows = []
                    for grant in title_matches:
                        rows.extend(
                            self._catalog_search_exact(
                                grant.official_id,
                                {**filters, "source": grant.source_id},
                                top_k,
                            )
                        )
                    rows = rows[:top_k]
                    resolution = {
                        "status": (
                            "known_call_resolved"
                            if len(title_matches) == 1 and rows
                            else "known_call_ambiguous"
                            if len(title_matches) > 1 and rows
                            else "known_call_filtered_out"
                        ),
                        "matched_identities": [
                            {"source": grant.source_id, "identifier": grant.official_id, "title": grant.title}
                            for grant in title_matches
                        ],
                    }
                else:
                    resolution = {"status": "identifier_not_found", "matched_identities": []}
        elif identifier:
            rows = self._catalog_search_exact(identifier, filters, top_k)
            resolution = {
                "status": "exact_identifier" if rows else "identifier_not_found",
                "matched_identities": [
                    {"source": row["source"], "identifier": row["identifier"]}
                    for row in rows
                ],
            }
        elif search_purpose == "known_call":
            if filters.get("temporal") == "active":
                # active es el valor predeterminado del descubrimiento; para una
                # identidad conocida solo se conservan restricciones concretas.
                filters.pop("temporal")
            if not any(
                key in filters
                for key in (
                    "temporal_states", "opening_from", "opening_to",
                    "closing_from", "closing_to", "overlaps_from",
                    "overlaps_to", "application_period_start",
                    "application_period_end", "include_historical",
                )
            ):
                filters["include_historical"] = True
            matches = self._known_call_matches(query, source=filters.get("source"))
            resolution["matched_identities"] = [
                {
                    "source": grant.source_id,
                    "identifier": grant.official_id,
                    "title": grant.title,
                }
                for grant in matches
            ]
            if not matches:
                # La petición identifica una convocatoria concreta. No presentar
                # otra convocatoria similar como sustituta silenciosa.
                rows = []
                resolution["status"] = "known_call_not_found"
            else:
                rows = []
                for grant in matches:
                    rows.extend(
                        self._catalog_search_exact(
                            grant.official_id,
                            {**filters, "source": grant.source_id},
                            top_k,
                        )
                    )
                rows = rows[:top_k]
                resolution["status"] = (
                    "known_call_resolved"
                    if len(matches) == 1 and rows
                    else "known_call_ambiguous"
                    if len(matches) > 1 and rows
                    else "known_call_filtered_out"
                )
        else:
            rows = self._search(query, filters, top_k, "catalog-search-v1")
        artifact = {
            "kind": "search",
            "query": query,
            "search_purpose": search_purpose,
            "identity_resolution": resolution,
            "requested_filters": dict(filters),
            "effective_filters": self._effective_filters(filters),
            "index_profile": "catalog-search-v1",
            "candidates": rows,
            "recommended_call_ids": [],
        }
        ref = self.store.save_result(
            self.conversation_id,
            "search",
            artifact,
            f"{len(rows)} convocatorias recuperadas.",
            turn_id=self.turn.turn_id,
        )
        compact = []
        for idx, row in enumerate(rows, 1):
            call_ref = self.store.call_reference(
                self.conversation_id, row["source"], row["identifier"]
            )
            self.store.link_call_reference_result(
                self.conversation_id, call_ref, ref["result_id"]
            )
            compact.append(
                {
                    "source": row["source"],
                    "call_id": row["identifier"],
                    "title": row["title"],
                    "summary": (row.get("summary") or row["description"] or "")[:500],
                    "full_result_available": True,
                    "closing_date": _jsonable(row["closing_date"]),
                    "status": row["status"],
                    "url": row["url"],
                    "position": idx,
                    "score": row["score"],
                    "temporal_state": row["temporal_state"],
                    "call_ref": call_ref,
                }
            )
        data = self.store.load(self.conversation_id)
        for row in compact:
            if not any(
                x.get("call_ref") == row["call_ref"] for x in data["recovered_calls"]
            ):
                data["recovered_calls"].append(row)
        self.store.save(self.conversation_id, data)
        return {
            "kind": "search",
            "result_id": ref["result_id"],
            "search_purpose": search_purpose,
            "identity_resolution": resolution,
            "candidate_count": len(compact),
            "candidates": compact,
            "recommendations": [],
            "recommendation_count": 0,
        }

    @staticmethod
    def _normalize_call_name(value):
        normalized = unicodedata.normalize("NFKD", str(value or "").casefold())
        normalized = "".join(
            char for char in normalized if not unicodedata.combining(char)
        )
        return "".join(char for char in normalized if char.isalnum())

    def _known_call_matches(self, query, *, source=None):
        normalized = self._normalize_call_name(query)
        if len(normalized) < 3:
            return []
        statement = select(Grant)
        if source:
            statement = statement.where(Grant.source_id == source)
        if self.knowledge.allowed_grant_ids is not None:
            statement = statement.where(
                Grant.id.in_(self.knowledge.allowed_grant_ids or {"__none__"})
            )
        with self.knowledge.sessions() as session:
            grants = list(session.scalars(statement))
        matches = []
        for grant in grants:
            identities = (
                self._normalize_call_name(grant.title),
                self._normalize_call_name(grant.official_id),
            )
            if any(normalized == value or normalized in value for value in identities):
                matches.append(grant)
        return sorted(matches, key=lambda grant: (grant.source_id, grant.official_id))

    @staticmethod
    def normalize_search_arguments(arguments):
        normalized = dict(arguments)
        filters = dict(normalized.get("filters") or {})
        raw_identifier = filters.get("identifier")
        identifier, inferred_source = _normalize_official_identifier(
            raw_identifier if raw_identifier is not None else normalized.get("query")
        )
        if inferred_source is None:
            _, inferred_source = _normalize_official_identifier(normalized.get("query"))
        if identifier is not None:
            filters["identifier"] = identifier
            if inferred_source and not filters.get("source"):
                filters["source"] = inferred_source
        normalized["filters"] = filters
        return normalized

    def _catalog_search_exact(self, identifier, filters, limit):
        """Resuelve IDs oficiales en el catálogo, sin ranking híbrido ni sustitutos similares."""
        temporal_states = filters.get("temporal_states")
        temporal = filters.get("temporal")
        if not temporal_states and temporal in {
            "open",
            "upcoming",
            "closed",
            "unknown",
        }:
            temporal_states = [temporal]
        elif not temporal_states and temporal in {"active", "open"}:
            temporal_states = ["open", "upcoming", "unknown"]
        options = {
            key: filters[key]
            for key in (
                "opening_from",
                "opening_to",
                "closing_from",
                "closing_to",
                "overlaps_from",
                "overlaps_to",
                "reference_date",
            )
            if filters.get(key) is not None
        }
        if filters.get("application_period_start") is not None:
            options["overlaps_from"] = filters["application_period_start"]
        if filters.get("application_period_end") is not None:
            options["overlaps_to"] = filters["application_period_end"]
        if temporal_states:
            options["temporal_states"] = temporal_states
        options["include_historical"] = bool(
            filters.get(
                "include_historical",
                temporal not in {"active", "open", "closed", "upcoming", "unknown"},
            )
        )
        grants = self.knowledge.catalog_grants(
            source=filters.get("source"), identifier=identifier, **options
        )
        rows = []
        for position, grant in enumerate(grants[:limit], 1):
            with self.knowledge.sessions() as session:
                characterization = self.knowledge.retrieval.current_characterization(
                    session, grant
                )
            tags = (characterization.result if characterization else {}) or {}
            rows.append(
                {
                    "source": grant.source_id,
                    "identifier": grant.official_id,
                    "title": grant.title,
                    "description": grant.description,
                    "programme": grant.program,
                    "status": grant.official_status,
                    "opening_date": grant.opening_at,
                    "closing_date": grant.closing_at,
                    "budget": grant.budget_amount,
                    "url": grant.official_url,
                    "score": 1.0,
                    "position": position,
                    "representation_id": None,
                    "temporal_state": temporal_status(grant),
                    "summary": tags.get("summary"),
                    "topics": tags.get("topics", []),
                    "sectors": tags.get("sectors", []),
                    "activities": tags.get("activities", []),
                    "target_entities": tags.get("target_entities", []),
                    "geographic_scope": tags.get("geographic_scope", []),
                    "participation_mode": tags.get("participation_mode"),
                    "funding_type": tags.get("funding_type"),
                }
            )
        return rows

    @staticmethod
    def _effective_filters(filters):
        mapped = {k: v for k, v in filters.items() if k != "temporal"}
        if "application_period_start" in mapped:
            mapped["overlaps_from"] = mapped.pop("application_period_start")
        if "application_period_end" in mapped:
            mapped["overlaps_to"] = mapped.pop("application_period_end")
        if filters.get("temporal") == "any":
            mapped["include_historical"] = True
        elif filters.get("temporal") in {"active", "open"}:
            mapped["temporal_states"] = ["open", "upcoming", "unknown"]
        elif filters.get("temporal") in {"closed", "upcoming", "unknown"}:
            mapped["temporal_states"] = [filters["temporal"]]
        elif filters.get("identifier") is not None and not any(
            k in mapped
            for k in (
                "temporal_states",
                "opening_from",
                "opening_to",
                "closing_from",
                "closing_to",
                "overlaps_from",
                "overlaps_to",
                "include_historical",
            )
        ):
            mapped["include_historical"] = True
        elif not any(
            k in mapped
            for k in (
                "temporal_states",
                "opening_from",
                "opening_to",
                "closing_from",
                "closing_to",
                "overlaps_from",
                "overlaps_to",
                "include_historical",
            )
        ):
            mapped["temporal_states"] = ["open", "upcoming", "unknown"]
        return mapped

    def get_call(self, source: str, call_id: str) -> dict:
        grant = _jsonable(self.knowledge.get_grant(source, call_id))
        grant.update(source=source, identifier=str(call_id))
        artifact = {
            "kind": "call",
            "official": grant,
            "characterization": (grant.get("characterization") or {}).get("result"),
            "preparation": self.knowledge.preparation(grant["id"]),
            "documents": self.knowledge.references(grant["id"]),
        }
        ref = self.store.save_result(
            self.conversation_id,
            "call",
            artifact,
            f"Ficha oficial de {grant.get('title')}.",
            turn_id=self.turn.turn_id,
        )
        call_ref = self.store.call_reference(self.conversation_id, source, str(call_id))
        self.store.link_call_reference_result(
            self.conversation_id, call_ref, ref["result_id"]
        )
        return {
            "kind": "call",
            "result_id": ref["result_id"],
            "call_ref": call_ref,
            "official": grant,
            "preparation": artifact["preparation"],
        }

    def investigate_call(self, source: str, call_id: str, objective: str) -> dict:
        limits = self.knowledge.config.inference.per_role.get("investigation", {})
        result = investigate(
            knowledge=self.knowledge,
            source=source,
            identifier=call_id,
            objective=objective,
            provider=self.investigator_provider,
            model=self.evaluator_model,
            scope="focused",
            on_event=lambda x: self._emit(x["event"], x["status"], x.get("details")),
            context_window=limits.get(
                "context_tokens", self.knowledge.config.inference.context_tokens
            ),
            max_tokens=limits.get(
                "max_output_tokens", self.knowledge.config.inference.max_output_tokens
            ),
            conversation_id=self.conversation_id,
            turn_id=self.turn.turn_id,
        )
        ref = self.store.save_result(
            self.conversation_id,
            "investigation",
            result,
            f"Investigación {result['status']}.",
            turn_id=self.turn.turn_id,
        )
        call_ref = self.store.call_reference(self.conversation_id, source, str(call_id))
        self.store.link_call_reference_result(
            self.conversation_id, call_ref, ref["result_id"]
        )
        evidence_refs = {
            evidence_id: self.store.evidence_reference(
                self.conversation_id,
                result["evaluation_id"],
                evidence_id,
                ref["result_id"],
                call_ref=call_ref,
            )
            for evidence_id in result.get("evidence_ids", [])
        }
        findings = []
        for item in result.get("findings", [])[:12]:
            local_ids = item.get("evidence_ids", [])
            references = []
            for source_ref in item.get("references", []):
                evidence_id = source_ref.get("evidence_id")
                conversation_ref = evidence_refs.get(evidence_id)
                if not conversation_ref:
                    continue
                locator = source_ref.get("locator") or {}
                references.append(
                    {
                        "evidence_ref": conversation_ref,
                        **{
                            key: source_ref[key]
                            for key in ("page_start", "page_end")
                            if source_ref.get(key) is not None
                        },
                        "locator": {
                            key: locator[key]
                            for key in ("label", "section")
                            if locator.get(key) is not None
                        },
                    }
                )
            findings.append(
                {
                    "id": item.get("id"),
                    "statement": str(item.get("statement") or ""),
                    "kind": item.get("kind"),
                    "obligation": item.get("obligation"),
                    "conditions": item.get("conditions") or [],
                    "exceptions": item.get("exceptions") or [],
                    "evidence_ids": list(
                        dict.fromkeys(
                            evidence_refs[eid]
                            for eid in local_ids
                            if eid in evidence_refs
                        )
                    ),
                    "references": references,
                }
            )
        return {
            "kind": "investigation",
            "result_id": ref["result_id"],
            "evaluation_id": result["evaluation_id"],
            "status": result["status"],
            "technical_status": result.get("technical_status"),
            "completion_status": result.get("completion_status"),
            "grounding_status": result.get("grounding_status"),
            "conclusion": result["conclusion"],
            "grounding_issues": result.get("grounding_issues", []),
            "findings": findings,
            "evidence_ids": list(evidence_refs.values()),
            "evidence_references": list(evidence_refs.values()),
            "additional_findings_available": max(
                0, len(result.get("findings", [])) - len(findings)
            ),
            "omitted_finding_ids": [x.get("id") for x in result.get("findings", [])[len(findings):] if x.get("id")],
            "coverage_limitations": result["coverage_limitations"],
            "reused": bool(result.get("reused")),
            "instruction": "Resultado terminal. No reinicies un objetivo equivalente; usa estos hallazgos sustentados y comunica las limitaciones.",
            "call_ref": call_ref,
        }

    def assess_call(self, source: str, call_id: str, scope="eligibility", objective=None) -> dict:
        if scope not in {"eligibility", "focused"}:
            raise ValueError("scope debe ser eligibility o focused.")
        objective = (objective or ("Investigar requisitos de elegibilidad" if scope == "eligibility" else "Evaluar el requisito solicitado por el usuario")).strip()
        profile = self.read_profile()
        state = self.store.load(self.conversation_id)
        # La identidad oficial es suficiente para operar; seleccionar la llamada
        # en un paso separado no aporta coherencia ni evidencia.
        fingerprint = None
        from ..investigation.service import (
            investigation_configuration_fingerprint,
            investigation_fingerprint,
        )

        gid = self.knowledge.get_grant(source, call_id)["id"]
        fingerprint = investigation_fingerprint(self.knowledge, gid)
        inventory_model = (
            getattr(self.investigator_provider, "model", None)
            or self.knowledge.config.models.investigation
        )
        inventory_config, inventory_identity = investigation_configuration_fingerprint(
            self.knowledge,
            model=inventory_model,
            scope=scope,
            provider=self.investigator_provider,
            reuse_scope_id=(self.conversation_id if self.knowledge.conversation_scoped_investigation_reuse else None),
        )
        with self.knowledge.sessions() as s:
            rows = list(
                s.scalars(
                    select(Investigation)
                    .where(
                        Investigation.grant_id == gid,
                        Investigation.document_fingerprint == fingerprint,
                        Investigation.objective == objective,
                        Investigation.configuration_fingerprint == inventory_config,
                        Investigation.status.in_(["completed", "partial"]),
                    )
                    .order_by(Investigation.created_at.desc())
                )
            )
        inventory = next(
            (
                x
                for x in rows
                if (x.scope or {}).get("manifest", {}).get("scope") == scope
                and (x.scope or {}).get("manifest", {}).get("model_identity")
                == inventory_identity
                and (x.scope or {}).get("manifest", {}).get("contract_version")
                == "investigation-action-v1"
                and isinstance((x.scope or {}).get("result"), dict)
                and (x.scope or {}).get("result", {}).get("scope") == scope
                and (x.scope or {}).get("result", {}).get("status") == x.status
            ),
            None,
        )
        if inventory is None:
            limits = self.knowledge.config.inference.per_role.get("investigation", {})
            inventory_result = investigate(
                knowledge=self.knowledge,
                source=source,
                identifier=call_id,
                objective=objective,
                provider=self.investigator_provider,
                model=self.evaluator_model,
                scope=scope,
                on_event=lambda x: self._emit(
                    x["event"], x["status"], x.get("details")
                ),
                context_window=limits.get(
                    "context_tokens", self.knowledge.config.inference.context_tokens
                ),
                max_tokens=limits.get(
                    "max_output_tokens",
                    self.knowledge.config.inference.max_output_tokens,
                ),
                conversation_id=self.conversation_id,
                turn_id=self.turn.turn_id,
            )
            if inventory_result.get("status") not in {"completed", "partial"}:
                return {
                    "status": "unknown",
                    "inventory_status": inventory_result.get("status"),
                    "technical_status": "not_started",
                    "coverage_limitations": inventory_result.get(
                        "coverage_limitations", []
                    ),
                    "message": "La investigación no terminó en un estado evaluable; no se inicia verificación ni se concluye elegibilidad.",
                }
            with self.knowledge.sessions() as s:
                inventory = s.get(Investigation, inventory_result["evaluation_id"])
            if inventory is None:
                raise RuntimeError("No se pudo persistir el inventario documental.")
        result = EligibilityService(
            self.knowledge,
            verifier_provider=self.verifier_provider,
            compliance_provider=self.compliance_provider,
        ).assess(
            inventory.id,
            profile,
            conversation_id=self.conversation_id,
            turn_id=self.turn.turn_id,
        )
        ref = self.store.save_result(
            self.conversation_id,
            "assessment",
            result,
            f"Evaluación {result['status']}.",
            profile_version=profile.get("version"),
            turn_id=self.turn.turn_id,
        )
        call_ref = self.store.call_reference(self.conversation_id, source, str(call_id))
        requirement_rows = []
        for item in result.get("requirements", [])[:12]:
            req = item.get("requirement", {})
            evidence_refs = []
            for evidence_id in req.get("evidence_ids", []):
                try:
                    evidence_refs.append(self.store.evidence_reference(
                        self.conversation_id, result["investigation_id"], evidence_id,
                        ref["result_id"], call_ref=call_ref,
                    ))
                except (KeyError, ValueError):
                    continue
            requirement_rows.append({
                "id": req.get("id"), "statement": req.get("statement"),
                "obligation": req.get("obligation"), "conditions": req.get("conditions", []),
                "exceptions": req.get("exceptions", []), "evidence_refs": evidence_refs,
                "verification": item.get("verification"), "outcome": item.get("outcome"),
            })
        return {
            "kind": "assessment",
            "result_id": ref["result_id"],
            "scope": scope,
            "status": result["status"],
            "technical_status": result.get("technical_status"),
            "investigation_status": result.get("investigation_status"),
            "inventory_sufficient": result.get("inventory_sufficient"),
            "requirements_identified": result.get("requirements_identified", 0),
            "requirements_evaluated": result.get("requirements_evaluated", 0),
            "requirements": requirement_rows,
            "additional_requirements_available": max(0, len(result.get("requirements", [])) - len(requirement_rows)),
            "verification_count": len(result.get("verifications", [])),
            "compliance_count": sum(
                1
                for item in result.get("requirements", [])
                if item.get("outcome", {}).get("technical_status") == "completed"
            ),
            "evaluation_id": result.get("evaluation_id"),
            "conclusion": result["conclusion"],
        }

    def read_previous_result(
        self, result_id, requirement_id=None, evidence_id=None, evaluation_id=None
    ):
        record, artifact = self.store.result(self.conversation_id, result_id)
        value = {
            "kind": record["kind"],
            "summary": record["summary"],
            "artifact": _compact(record["kind"], artifact),
        }
        if requirement_id:
            rows = (
                artifact.get("requirements", [])
                if record["kind"] == "assessment"
                else artifact.get("findings", [])
            )
            item = next(
                (
                    x
                    for x in rows
                    if (x.get("requirement") or x).get("id") == requirement_id
                ),
                None,
            )
            if item is None:
                raise KeyError(requirement_id)
            value["requirement"] = _bounded_value(item)
        if evidence_id:
            inv_id = (
                evaluation_id
                or artifact.get("evaluation_id")
                or artifact.get("investigation_id")
            )
            if not inv_id:
                raise ValueError(
                    "El resultado no identifica la investigación de origen."
                )
            available = _artifact_evidence_ids(record["kind"], artifact)
            if evidence_id not in available:
                raise ValueError("La evidencia no pertenece al resultado solicitado.")
            from ..investigation.service import InvestigationStore

            rows = InvestigationStore(
                self.knowledge.sessions, self.knowledge
            ).evidences(inv_id)
            item = next((x for x in rows if x["evidence_id"] == evidence_id), None)
            if item is None:
                raise KeyError(evidence_id)
            value["evidence"] = _bounded_value(item)
        return value

    def begin_turn(self, message_id: str, turn_id: str | None = None):
        self.turn = TurnContext(message_id, turn_id)

    def read_profile(self):
        return self.store.load(self.conversation_id)["profile"]

    def resolve_call_ref(self, call_ref):
        item = self.store.reference(self.conversation_id, call_ref)
        if item["kind"] != "call":
            raise ValueError(f"{call_ref} no es una referencia de convocatoria.")
        return {"source": item["source"], "call_id": item["call_id"]}

    def available_references(self):
        registry = self.store.load(self.conversation_id).get("reference_registry", {})
        return {key: "convocatoria recuperada" for key in registry.get("calls", {})} | {
            key: "evidencia documental validada" for key in registry.get("evidence", {})
        }

    def record_recommendations(self, call_refs):
        data = self.store.load(self.conversation_id)
        added = []
        for call_ref in call_refs:
            call = self.resolve_call_ref(call_ref)
            ref_obj = self.store.reference(self.conversation_id, call_ref)
            if not ref_obj.get("result_ids"):
                raise ValueError(
                    f"{call_ref} no se ha recuperado en esta conversación."
                )
            if not any(
                x.get("source") == call["source"]
                and str(x.get("call_id")) == call["call_id"]
                for x in data.get("recommended_calls", [])
            ):
                data.setdefault("recommended_calls", []).append(
                    {
                        **call,
                        "call_ref": call_ref,
                        "recommendation_source": "orchestrator",
                    }
                )
                added.append(call_ref)
        self.store.save(self.conversation_id, data)
        return added

    def update_profile(self, changes):
        if not isinstance(changes, list):
            raise ValueError("changes debe ser una lista.")
        data = self.store.load(self.conversation_id)
        profile = data["profile"]
        if not changes:
            return {"updated_fields": [], "profile_version": profile.get("version", 0), "no_op": True}
        facts = dict(profile.get("facts", {}))
        validated = []
        user_messages = {
            m["message_id"] for m in data["messages"] if m.get("role") == "user"
        }
        for item in changes:
            if not isinstance(item, dict):
                raise ValueError("Cada cambio de perfil debe ser un objeto.")
            field = item.get("field")
            operation = item.get("operation", "set")
            certainty = item.get("certainty", "explicit")
            source_id = self.turn.user_message_id
            if not isinstance(field, str) or not field.strip():
                raise ValueError("Cada dato requiere field.")
            if operation not in {"set", "remove"}:
                raise ValueError("operation debe ser set o remove.")
            if certainty not in {"explicit", "inferred", "unknown", "hypothetical"}:
                raise ValueError("certainty no admitida.")
            if source_id not in user_messages:
                raise ValueError(
                    "El dato debe referenciar un mensaje de usuario existente."
                )
            value = item.get("value")
            if (
                operation == "set"
                and certainty != "unknown"
                and value in (None, "", [], {})
            ):
                raise ValueError("Un dato establecido requiere value.")
            if certainty == "unknown" or operation == "remove":
                value = None
                certainty = "unknown"
            validated.append(
                {
                    "field": field.strip(),
                    "operation": operation,
                    "certainty": certainty,
                    "source_message_id": source_id,
                    "value": value,
                }
            )
        before = profile_fingerprint(profile)
        for item in validated:
            previous = facts.get(item["field"], {})
            source_ids = list(
                dict.fromkeys(
                    (
                        previous.get("source_message_ids")
                        or (
                            [previous["source_message_id"]]
                            if previous.get("source_message_id")
                            else []
                        )
                    )
                    + [item["source_message_id"]]
                )
            )
            facts[item["field"]] = {
                "value": item["value"],
                "certainty": item["certainty"],
                "source_message_id": item["source_message_id"],
                "source_message_ids": source_ids,
                "updated_at": __import__("datetime")
                .datetime.now()
                .astimezone()
                .isoformat(),
            }
        semantic_changed = profile_fingerprint({"facts": facts}) != before
        if facts != profile.get("facts", {}):
            snapshot = {
                "version": profile.get("version", 0) + (1 if semantic_changed else 0),
                "facts": facts,
            }
            if semantic_changed:
                data["profile_history"].append(
                    {
                        "version": profile.get("version", 0),
                        "profile_fingerprint": profile_fingerprint(profile),
                        "facts": profile.get("facts", {}),
                    }
                )
            data["profile"] = snapshot
            self.store.save(self.conversation_id, data)
        result = {
            "profile": self.read_profile(),
            "profile_fingerprint": profile_fingerprint({"facts": facts}),
            "updated_fields": [x["field"] for x in validated],
        }
        self.store.append_event(
            self.conversation_id,
            {
                "event": "profile_update",
                "status": "completed",
                "details": {
                    "fields": result["updated_fields"],
                    "certainty": {x["field"]: x["certainty"] for x in validated},
                    "source_message_id": self.turn.user_message_id,
                },
            },
        )
        return result

    def select_call(self, source, call_id):
        data = self.store.load(self.conversation_id)
        found = False
        for result in data.get("results", []):
            _, artifact = self.store.result(self.conversation_id, result["result_id"])
            if result.get("kind") == "search" and any(
                row.get("source") == source
                and str(row.get("identifier")) == str(call_id)
                for row in artifact.get("candidates", [])
            ):
                found = True
                break
            official = artifact.get("official") or {}
            if (
                result.get("kind") == "call"
                and official.get("source") == source
                and str(official.get("identifier")) == str(call_id)
            ):
                found = True
                break
        if not found:
            raise ValueError(
                "La convocatoria debe haberse recuperado en una búsqueda o ficha de esta conversación antes de seleccionarla."
            )
        item = {"source": source, "call_id": str(call_id)}
        if not any(
            x.get("source") == source and str(x.get("call_id")) == str(call_id)
            for x in data["selected_calls"]
        ):
            data["selected_calls"].append(item)
            self.store.save(self.conversation_id, data)
        return {"selected": item}

    def validate_references(self, references):
        validated = []
        for ref in references:
            if isinstance(ref, str):
                obj = self.store.reference(self.conversation_id, ref)
                if obj["kind"] == "call":
                    result_ids = list(reversed(obj.get("result_ids", [])))
                    resolved = None
                    for result_id in result_ids:
                        try:
                            record, artifact = self.store.result(
                                self.conversation_id, result_id
                            )
                        except (OSError, KeyError, ValueError):
                            continue
                        if record.get("kind") == "search" and any(
                            x.get("source") == obj["source"]
                            and str(x.get("identifier")) == obj["call_id"]
                            for x in artifact.get("candidates", [])
                        ):
                            resolved = {
                                "result_id": result_id,
                                "kind": "search",
                                "source": obj["source"],
                                "call_id": obj["call_id"],
                                "evaluation_id": None,
                                "evidence_ids": [],
                                "conversation_ref": ref,
                            }
                            break
                        official = artifact.get("official") or {}
                        if (
                            record.get("kind") == "call"
                            and official.get("source") == obj["source"]
                            and str(official.get("identifier")) == obj["call_id"]
                        ):
                            resolved = {
                                "result_id": result_id,
                                "kind": "call",
                                "source": obj["source"],
                                "call_id": obj["call_id"],
                                "evaluation_id": None,
                                "evidence_ids": [],
                                "conversation_ref": ref,
                            }
                            break
                    if not resolved:
                        raise ValueError(
                            f"{ref} no tiene una búsqueda de origen válida."
                        )
                    validated.append(resolved)
                    continue
                result_ids = list(reversed(obj.get("result_ids", [])))
                resolved = None
                for result_id in result_ids:
                    try:
                        record, artifact = self.store.result(
                            self.conversation_id, result_id
                        )
                    except (OSError, KeyError, ValueError):
                        continue
                    if record.get("kind") not in {"investigation", "assessment"}:
                        continue
                    available = _artifact_evidence_ids(record["kind"], artifact)
                    if (
                        obj["evidence_id"] not in available
                        and f"{obj['evaluation_id']}::{obj['evidence_id']}"
                        not in available
                    ):
                        continue
                    if obj["evaluation_id"] not in _artifact_evaluation_ids(artifact):
                        continue
                    call_ref = obj.get("call_ref")
                    call = None
                    if call_ref:
                        try:
                            call = self.store.reference(self.conversation_id, call_ref)
                        except KeyError:
                            continue
                        if call.get("kind") != "call":
                            continue
                    resolved = {
                        "result_id": result_id,
                        "kind": record["kind"],
                        "source": call.get("source") if call else None,
                        "call_id": call.get("call_id") if call else None,
                        "evaluation_id": obj["evaluation_id"],
                        "evidence_ids": [obj["evidence_id"]],
                        "conversation_ref": ref,
                    }
                    break
                if not resolved:
                    raise ValueError(
                        f"{ref} no está vinculado a una evidencia persistida válida."
                    )
                validated.append(resolved)
                continue
            if not isinstance(ref, dict):
                raise ValueError("La referencia debe ser un ID conversacional.")
            result_id = ref.get("result_id")
            evidence_ids = ref.get("evidence_ids", [])
            if not isinstance(result_id, str):
                raise ValueError("Cada referencia requiere result_id.")
            ref_record, artifact = self.store.result(self.conversation_id, result_id)
            if not isinstance(evidence_ids, list) or any(
                not isinstance(x, str) for x in evidence_ids
            ):
                raise ValueError("evidence_ids debe ser una lista de texto.")
            available = _artifact_evidence_ids(ref_record["kind"], artifact)
            if any(eid not in available for eid in evidence_ids):
                raise ValueError(
                    f"La referencia contiene evidencias ajenas al resultado {result_id}."
                )
            if available and not evidence_ids:
                raise ValueError(
                    f"La referencia {result_id} contiene evidencias documentales; indica los IDs citados."
                )
            evaluation_ids = _artifact_evaluation_ids(artifact)
            cited_evaluation = ref.get("evaluation_id")
            if cited_evaluation and cited_evaluation not in evaluation_ids:
                raise ValueError(
                    "La evaluación citada no pertenece al resultado referenciado."
                )
            if evidence_ids and ref_record["kind"] in {"investigation", "assessment"}:
                if not cited_evaluation:
                    raise ValueError(
                        "Una referencia documental requiere evaluation_id de origen."
                    )
                if cited_evaluation not in evaluation_ids:
                    raise ValueError(
                        "La evaluación citada no pertenece al resultado referenciado."
                    )
            call = artifact.get("call") or artifact.get("official") or {}
            source = call.get("source")
            call_id = call.get("identifier") or call.get("call_id")
            if ref_record["kind"] == "search":
                candidates = artifact.get("candidates", [])
                source = ref.get("source")
                call_id = ref.get("call_id")
                if candidates and not (source and call_id):
                    raise ValueError(
                        "Una referencia de búsqueda debe identificar source y call_id."
                    )
                if candidates and not any(
                    x.get("source") == source
                    and str(x.get("identifier")) == str(call_id)
                    for x in candidates
                ):
                    raise ValueError(
                        "La convocatoria citada no pertenece a los resultados de esa búsqueda."
                    )
            elif ref.get("source") is not None and ref.get("source") != source:
                raise ValueError(
                    "La fuente citada no coincide con el resultado referenciado."
                )
            if (
                ref_record["kind"] != "search"
                and ref.get("call_id") is not None
                and str(ref.get("call_id")) != str(call_id)
            ):
                raise ValueError(
                    "El identificador de convocatoria no coincide con el resultado referenciado."
                )
            validated.append(
                {
                    "result_id": result_id,
                    "kind": ref_record["kind"],
                    "source": source,
                    "call_id": str(call_id) if call_id is not None else None,
                    "evaluation_id": cited_evaluation
                    or artifact.get("evaluation_id")
                    or artifact.get("assessment_id"),
                    "evidence_ids": evidence_ids,
                }
            )
        return validated

    def _emit(self, event, status, details=None):
        value = {"event": event, "status": status, "details": details or {}}
        self.store.append_event(self.conversation_id, value)
        if self.on_event:
            self.on_event(value)


def profile_fingerprint(value):
    import hashlib
    import json

    facts = value.get("facts", {}) if isinstance(value, dict) else {}
    semantic = {
        key: {
            "value": item.get("value"),
            "certainty": item.get("certainty", "explicit"),
        }
        for key, item in sorted(facts.items())
        if isinstance(item, dict) and item.get("certainty", "explicit") == "explicit"
    }
    return hashlib.sha256(
        json.dumps(
            semantic, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()


def _official_identifier(query):
    return _normalize_official_identifier(query)[0]


def _normalize_official_identifier(value):
    """Normaliza solo alias oficiales inequívocos, conservando el resto intacto."""
    original = str(value or "").strip()
    bdns = re.fullmatch(r"(?:BDNS\s*[:\-]?\s*)?(\d{5,})", original, re.IGNORECASE)
    if bdns:
        return bdns.group(1), "bdns" if re.match(r"BDNS", original, re.I) else None
    bdns = re.search(r"(?<![A-Z0-9])BDNS\s*[:\-]?\s*(\d{5,})(?!\d)", original, re.I)
    if bdns:
        return bdns.group(1), "bdns"
    match = re.search(
        r"(?<![A-Z0-9])HORIZON-[A-Z0-9]+(?:-[A-Z0-9]+)+(?![A-Z0-9])",
        original,
        re.IGNORECASE,
    )
    if match:
        return match.group(0), "sedia"
    match = re.search(r"(?<!\d)\d{5,}(?!\d)", original)
    return (match.group(0), None) if match else (None, None)
