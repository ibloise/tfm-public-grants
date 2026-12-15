"""Herramientas del dominio y sus operaciones sobre el estado de ejecución."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import datetime, timezone

from sqlalchemy import select

from ..documents.tokens import TokenEstimator
from ..persistence.models import Grant

TOOL_BEHAVIOR_VERSION = "document-navigation-v4-target-call-complement"
_EXPLICIT_DOCUMENT_SCOPE = (
    re.compile(r"\b(?:solo|unicamente|exclusivamente|limitate|cinete)\b.{0,100}\b(?:documentos?|fuentes?|archivos?|pdfs?|anexos?)\b"),
    re.compile(r"\b(?:documentos?|fuentes?|archivos?|pdfs?|anexos?)\b.{0,60}\b(?:solo|unicamente|exclusivamente)\b"),
    re.compile(r"\b(?:no consultes|no uses|no busques fuera de|do not use|do not search outside)\b.{0,100}\b(?:documentos?|sources?|files?|pdfs?|annexes?)\b"),
)


def _explicitly_restricts_documents(objective):
    text = unicodedata.normalize("NFKD", str(objective or "").casefold())
    text = "".join(char for char in text if not unicodedata.combining(char))
    return any(pattern.search(text) for pattern in _EXPLICIT_DOCUMENT_SCOPE)


class InvestigationTools:
    """Conecta memoria de investigación con el recuperador documental común."""

    def __init__(
        self,
        *,
        knowledge,
        store,
        evaluation_id,
        source,
        call_id,
        call_context,
        memory,
        objective="",
        context_window=8192,
        max_generation_tokens=1200,
    ):
        self.knowledge = knowledge
        self.store = store
        self.evaluation_id = evaluation_id
        self.source = source
        self.call_id = str(call_id)
        self.call_context = call_context
        self.memory = memory
        self.objective = objective
        self.context_window = context_window
        self.max_generation_tokens = max_generation_tokens
        self.token_estimator = TokenEstimator()
        self.evidence_by_id = {
            x["evidence_id"]: x for x in store.evidences(evaluation_id)
        }
        self.evidence_keys = {
            x.get("identity_key"): x["evidence_id"]
            for x in self.evidence_by_id.values()
            if x.get("identity_key")
        }
        self.searches = {}
        self.search_scope_notices = {}
        self.search_history = []
        self.seen_search_evidence = set(self.evidence_by_id)
        self.searched_evidence_since_update = set()
        self.research_actions_since_update = 0
        self.read_evidence_sets = []
        self.direct_read_chunks = set()
        self.seen_document_ids = set()
        self.document_inventory_total = None
        self.document_inventory_next_offset = 0

    def list_documents(self, offset: int = 0, limit: int = 10) -> dict:
        result = self.knowledge.list_documents(
            self._grant_id(), offset=offset, limit=limit
        )
        document_ids = [item["document_id"] for item in result["documents"]]
        self.document_inventory_total = result.get("total", self.document_inventory_total)
        self.document_inventory_next_offset = result.get("next_offset")
        new_document_ids = [
            document_id for document_id in document_ids
            if document_id not in self.seen_document_ids
        ]
        self.seen_document_ids.update(document_ids)
        return {
            **result,
            "new_document_ids": new_document_ids,
            "inventory_seen_count": len(self.seen_document_ids),
            "inventory_complete": result.get("next_offset") is None,
            "documents": [
                {
                    key: document.get(key)
                    for key in (
                        "document_id", "title", "type", "role", "publication_metadata",
                        "representations_available", "chunk_count", "page_start", "page_end",
                        "processing_status",
                    )
                }
                for document in result["documents"]
            ],
        }

    def search_evidence(
        self, query: str, top_k: int = 5, document_ids: list[str] | None = None
    ) -> dict:
        document_ids = list(dict.fromkeys(document_ids or []))
        key = self._query_key(query, document_ids)
        if key in self.searches:
            ids = self.searches[key]
            scope_notice = self.search_scope_notices.get(key)
            self._record_research_action(ids)
            self.search_history.append(
                {
                    "query": query,
                    "evidence_ids": ids,
                    "new_evidence_count": 0,
                    "overlap_ratio": 1.0 if ids else 0.0,
                }
            )
            return {
                "repeated": True,
                "evidence_ids": ids,
                "new_evidence_ids": [],
                "overlap_ratio": 1.0 if ids else 0.0,
                "scope_notice": scope_notice,
                "limitations": [scope_notice] if scope_notice else [],
                "instruction": "La búsqueda ya se ejecutó; interpreta y registra evidencia antes de continuar.",
            }
        status = self.knowledge.preparation(self._grant_id())
        limits = list(status.get("limitations", []))
        if status.get("documentary_investigation") != "ready":
            self.memory["coverage_limitations"] = list(
                dict.fromkeys(
                    self.memory.get("coverage_limitations", [])
                    + limits
                    + [
                        "La cobertura documental no está preparada; los resultados vacíos no descartan requisitos."
                    ]
                )
            )
        budget = max(0, self._available_evidence_budget(query))
        if budget < 128:
            self._record_research_action()
            return {
                "query": query,
                "evidence": [],
                "evidence_ids": [],
                "limitations": limits,
                "empty_reason": "context_budget_exhausted",
            }
        representation_ids = None
        selected_documents_unprocessed = False
        if document_ids:
            documents = [
                self.knowledge.document(self._grant_id(), document_id)
                for document_id in document_ids
            ]
            representation_ids = list(
                dict.fromkeys(
                    document["representation_ids"][0]
                    for document in documents
                    if document["representation_ids"]
                )
            )
            selected_documents_unprocessed = not representation_ids
        grant_id = self._grant_id()
        found = self.knowledge.search_chunks(
            query, grant_id=grant_id, representation_ids=representation_ids, limit=top_k
        )
        scope_notice = None
        if document_ids and not any(
            (row.get("applicability") or {}).get("classification") == "target_call"
            for row in found
        ):
            restricted_notice = (
                "La búsqueda limitada a los documentos solicitados no devolvió evidencia clasificada como específica de esta convocatoria (target_call)."
            )
            if _explicitly_restricts_documents(self.objective):
                scope_notice = (
                    restricted_notice
                    + " Se ha respetado la restricción expresa y no se han consultado otros documentos."
                )
            else:
                complementary = self.knowledge.search_chunks(
                    query, grant_id=grant_id, representation_ids=None, limit=max(1, top_k)
                )
                target_rows = [
                    row for row in complementary
                    if (row.get("applicability") or {}).get("classification") == "target_call"
                ]
                if target_rows:
                    target_row = target_rows[0]
                    found = [row for row in found if row["chunk_id"] != target_row["chunk_id"]]
                    if top_k > 0 and len(found) >= top_k:
                        found = found[: top_k - 1]
                    found.append(target_row)
                    scope_notice = (
                        restricted_notice
                        + " Se añadió un fragmento específico de la convocatoria mediante una búsqueda complementaria acotada al corpus indexado."
                    )
            if scope_notice:
                limits.append(scope_notice)
                self.memory["coverage_limitations"] = list(
                    dict.fromkeys(self.memory.get("coverage_limitations", []) + [scope_notice])
                )
        items = []
        unknown_scope = sum(
            (item.get("applicability") or {}).get("classification") == "unknown"
            for item in found
        )
        if unknown_scope:
            limitation = f"No se pudo determinar el ámbito de aplicación de {unknown_scope} fragmento(s) recuperado(s); se mantienen como ámbito desconocido."
            limits.append(limitation)
            self.memory["coverage_limitations"] = list(
                dict.fromkeys(
                    self.memory.get("coverage_limitations", []) + [limitation]
                )
            )
        for result in found:
            full = self.knowledge.get_chunk(
                result["chunk_id"], grant_id=self._grant_id()
            )
            p = (full.get("provenance") or [{}])[0]
            item = {
                "chunk_ids": [result["chunk_id"]],
                "representation_id": result["representation_id"],
                "text": result["text"],
                "context_text": result["locator"].get("context_text", ""),
                "locator": result["locator"],
                "section_hierarchy": full["section_hierarchy"],
                "page_start": full["page_start"],
                "page_end": full["page_end"],
                "applicability": result.get("applicability"),
                "representation_sha256": p.get("representation_sha256"),
                "text_fingerprint": __import__("hashlib")
                .sha256(result["text"].encode())
                .hexdigest(),
                "occurrences": result.get("occurrences", []),
                "document_references": [
                    {
                        "capture_id": p.get("capture_id"),
                        "reference_id": p.get("reference_id"),
                        "provenance": p.get("provenance", {}),
                    }
                ],
            }
            registered = self._register(item, origin="search")
            items.append(self._for_model(registered))
        ids = [x["evidence_id"] for x in items]
        new_ids = sorted(set(ids) - self.seen_search_evidence)
        overlap = _overlap(ids, self.seen_search_evidence)
        repeated = bool(ids) and (not new_ids or overlap >= 0.8)
        self.searches[key] = ids
        if scope_notice:
            self.search_scope_notices[key] = scope_notice
        self._record_research_action(ids)
        self.seen_search_evidence.update(ids)
        self.search_history.append(
            {
                "query": query,
                "evidence_ids": ids,
                "new_evidence_count": len(new_ids),
                "overlap_ratio": overlap,
            }
        )
        return {
            "query": query,
            "document_ids": document_ids,
            "evidence": items,
            "evidence_ids": ids,
            "new_evidence_ids": new_ids,
            "overlap_ratio": overlap,
            "repeated": repeated,
            "candidate_count": len(found),
            "limitations": limits,
            "scope_notice": scope_notice,
            "empty_reason": None
            if found
            else (
                "selected_documents_not_processed"
                if selected_documents_unprocessed
                else "incomplete_index"
                if status.get("documentary_investigation") != "ready"
                else "no_matches"
            ),
        }

    def read_document(
        self,
        document_id: str,
        page_start: int | None = None,
        page_end: int | None = None,
        offset: int = 0,
        limit: int = 5,
    ) -> dict:
        grant_id = self._grant_id()
        page = self.knowledge.document_chunks(
            grant_id,
            document_id,
            page_start=page_start,
            page_end=page_end,
            offset=offset,
            limit=limit,
        )
        document = page["document"]
        budget = max(0, self._available_evidence_budget(document["title"]))
        selected = []
        omitted = []
        used = 0
        already_read_items = [
            item for item in page["chunks"]
            if item["chunk_id"] in self.direct_read_chunks
        ]
        pending_items = [
            item for item in page["chunks"]
            if item["chunk_id"] not in self.direct_read_chunks
        ]
        for item in pending_items + already_read_items:
            was_read = item["chunk_id"] in self.direct_read_chunks
            evidence = next(
                (saved for saved in self.evidence_by_id.values()
                 if item["chunk_id"] in saved.get("chunk_ids", [])),
                None,
            ) if was_read else None
            evidence = evidence or self._document_evidence(item, document, grant_id)
            tokens = self.token_estimator.count(
                json.dumps(self._for_model({"evidence_id": "E000", **evidence}), ensure_ascii=False)
            )
            if tokens <= budget - used:
                selected.append((item, evidence, tokens, was_read))
                used += tokens
            elif not was_read:
                omitted.append(item)
        registered = []
        for item, evidence, _, was_read in selected:
            registered_item = (
                evidence
                if was_read
                else self._register(evidence, origin="document_read")
            )
            self.direct_read_chunks.add(item["chunk_id"])
            registered.append(self._for_model(registered_item))
        self._record_research_action([x["evidence_id"] for x in registered])
        selected_ids = [x["evidence_id"] for x in registered]
        first_omitted = next(
            (i for i, item in enumerate(page["chunks"]) if item in omitted), None
        )
        next_offset = (
            offset + first_omitted
            if first_omitted is not None
            else page["next_offset"]
        )
        pending_count = max(0, page["total"] - (offset + len(page["chunks"])))
        pending_count += len(omitted)
        repeated = bool(page["chunks"]) and not any(not row[3] for row in selected) and not omitted and all(
            item["chunk_id"] in self.direct_read_chunks for item in page["chunks"]
        )
        return {
            "repeated": repeated,
            "document_id": document_id,
            "title": document["title"],
            "capture_id": document["capture_id"],
            "chunks": registered,
            "evidence_ids": selected_ids,
            "selected_chunk_ids": [x[0]["chunk_id"] for x in selected],
            "omitted_chunk_ids": [x["chunk_id"] for x in omitted],
            "total_chunks_matching": page["total"],
            "offset": offset,
            "limit": limit,
            "next_offset": next_offset,
            "pending_chunk_count": pending_count,
            "token_estimate": used,
            "page_filter_unavailable": page["page_filter_unavailable"],
            "message": (
                "Estos fragmentos ya se leyeron; consulta sus evidence_ids, amplía contexto o continúa la lectura."
                if repeated
                else
                "Algunos fragmentos de esta página quedan pendientes por el presupuesto de contexto; "
                "repite la lectura desde next_offset tras consolidar memoria."
                if omitted or pending_count
                else None
            ),
        }

    def _document_evidence(self, item, document, grant_id):
        from ..retrieval.applicability import classify_call_applicability

        with self.store.sessions() as session:
            grant = session.get(Grant, grant_id)
            identifier = grant.official_id if grant else self.call_id
        applicability = classify_call_applicability(
            identifier, item.get("section_hierarchy"), item.get("locator")
        )
        ref = {
            "capture_id": item["capture_id"],
            "reference_id": item["reference_id"],
            "source": self.source,
            "source_id": self.call_id,
            "file_name": document["title"],
            "provenance": {
                "reference_id": item["reference_id"],
                "capture_id": item["capture_id"],
                "file_name": document["title"],
                "role": document.get("role"),
            },
        }
        return {
            "chunk_ids": [item["chunk_id"]],
            "representation_id": item["representation_id"],
            "representation_sha256": item["representation_sha256"],
            "text": item["text"],
            "context_text": (item.get("locator") or {}).get("context_text", ""),
            "locator": item.get("locator") or {},
            "section_hierarchy": item.get("section_hierarchy") or [],
            "page_start": item.get("page_start"),
            "page_end": item.get("page_end"),
            "text_fingerprint": hashlib.sha256(item["text"].encode()).hexdigest(),
            "applicability": applicability,
            "occurrences": [
                {
                    "grant_id": grant_id,
                    "capture_id": item["capture_id"],
                    "reference_id": item["reference_id"],
                    "representation_id": item["representation_id"],
                    "provenance": ref["provenance"],
                }
            ],
            "document_references": [ref],
        }

    def expand_evidence(self, evidence_id: str) -> dict:
        if evidence_id not in self.evidence_by_id:
            raise KeyError(f"Evidencia desconocida: {evidence_id}")
        self._record_research_action()
        center = self.evidence_by_id[evidence_id]["chunk_ids"][0]
        rows = self.knowledge.expand_chunk(center, grant_id=self._grant_id())
        expanded = []
        unknown_scope = sum(
            (row.get("applicability") or {}).get("classification") == "unknown"
            for row in rows
        )
        limitations = []
        if unknown_scope:
            limitation = f"No se pudo determinar el ámbito de aplicación de {unknown_scope} fragmento(s) ampliado(s); se mantienen como ámbito desconocido."
            limitations.append(limitation)
            self.memory["coverage_limitations"] = list(
                dict.fromkeys(
                    self.memory.get("coverage_limitations", []) + [limitation]
                )
            )
        for row in rows:
            if row["chunk_id"] == center:
                continue
            p = (row.get("provenance") or [{}])[0]
            chunk = self.knowledge.get_chunk(row["chunk_id"], grant_id=self._grant_id())
            item = {
                "chunk_ids": [row["chunk_id"]],
                "representation_id": p.get("representation_id"),
                "text": row["text"],
                "context_text": row["locator"].get("context_text", ""),
                "locator": row["locator"],
                "section_hierarchy": row["section_hierarchy"],
                "applicability": row.get("applicability"),
                "page_start": row["page_start"],
                "page_end": row["page_end"],
                "representation_sha256": p.get("representation_sha256"),
                "text_fingerprint": __import__("hashlib")
                .sha256(row["text"].encode())
                .hexdigest(),
                "occurrences": chunk.get("provenance", []),
                "document_references": [
                    {
                        "capture_id": p.get("capture_id"),
                        "reference_id": p.get("reference_id"),
                        "provenance": p.get("provenance", {}),
                    }
                ],
            }
            expanded.append(
                self._for_model(
                    self._register(item, origin="expand", expanded_from=evidence_id)
                )
            )
        return {
            "evidence_id": evidence_id,
            "expanded_evidence": expanded,
            "omitted_evidence_ids": [],
            "message": None,
            "limitations": limitations,
        }

    def _grant_id(self):
        with self.store.sessions() as s:
            grant = s.scalar(
                select(Grant).where(
                    Grant.source_id == self.source, Grant.official_id == self.call_id
                )
            )
            if grant is None:
                raise KeyError(f"No existe {self.source}/{self.call_id}.")
            return grant.id

    def restore_actions(self, actions):
        for row in actions:
            name = row.get("action")
            result = row.get("result") or {}
            if name in {
                "search_evidence",
                "read_evidence",
                "expand_evidence",
                "read_document",
            } and row.get("status") in {"completed", "repeated"}:
                self.research_actions_since_update += 1
            if name == "update_memory" and row.get("status") == "completed":
                self.research_actions_since_update = 0
                self.searched_evidence_since_update.clear()
            if name == "list_documents" and row.get("status") in {"completed", "repeated"}:
                if result.get("total") is not None:
                    self.document_inventory_total = result["total"]
                self.document_inventory_next_offset = result.get("next_offset")
                result_ids = result.get("new_document_ids")
                if result_ids is None:
                    result_ids = [
                        item.get("document_id") for item in result.get("documents", [])
                        if item.get("document_id")
                    ]
                self.seen_document_ids.update(result_ids)
            if name == "search_evidence" and row.get("status") in {
                "completed",
                "repeated",
            }:
                args = row.get("arguments", {})
                query = args.get("query")
                document_ids = args.get("document_ids") or []
                ids = list(result.get("evidence_ids", []))
                if query:
                    query_key = self._query_key(query, document_ids)
                    self.searches[query_key] = ids
                    if result.get("scope_notice"):
                        self.search_scope_notices[query_key] = result["scope_notice"]
                self.search_history.append(
                    {
                        "query": query or "",
                        "document_ids": document_ids,
                        "evidence_ids": ids,
                        "new_evidence_count": len(set(ids) - self.seen_search_evidence),
                        "overlap_ratio": _overlap(ids, self.seen_search_evidence),
                    }
                )
                self.seen_search_evidence.update(ids)
            if name == "read_evidence" and row.get("status") in {
                "completed",
                "repeated",
            }:
                ids = result.get("selected_evidence_ids")
                if ids is None:
                    ids = [
                        item for item in row.get("arguments", {}).get("evidence_ids", [])
                        if item not in result.get("omitted_evidence_ids", [])
                    ]
                if ids:
                    self.read_evidence_sets.append(set(ids))
            if name == "read_document" and row.get("status") in {"completed", "repeated"}:
                self.direct_read_chunks.update(result.get("selected_chunk_ids", []))

    @staticmethod
    def _query_key(query, document_ids=None):
        canonical = {
            "query": " ".join(query.casefold().split()),
            "document_ids": sorted(set(document_ids or [])),
        }
        return hashlib.sha256(
            json.dumps(canonical, ensure_ascii=False, sort_keys=True).encode()
        ).hexdigest()

    def _available_evidence_budget(self, extra=""):
        memory_projection = {
            "findings": [
                {
                    "id": x.get("id"),
                    "statement": x.get("statement"),
                    "obligation": x.get("obligation"),
                    "evidence_count": len(x.get("evidence_ids", [])),
                }
                for x in self.memory.get("findings", [])
            ],
            "pending_questions": self.memory.get("pending_questions", []),
            "contradictions": self.memory.get("contradictions", []),
        }
        call_context = getattr(
            self.call_context, "to_dict", lambda: self.call_context
        )()
        fixed = (
            self.token_estimator.count(
                json.dumps(
                    {
                        "instruction": "document investigation actions",
                        "objective": self.objective,
                        "call_context": call_context,
                        "memory": memory_projection,
                        "extra": extra,
                    },
                    ensure_ascii=False,
                )
            )
            + 700
        )
        return self.context_window - self.max_generation_tokens - 512 - fixed

    def read_evidence(self, evidence_ids: list[str]) -> dict:
        missing = [item for item in evidence_ids if item not in self.evidence_by_id]
        if missing:
            raise KeyError(f"Evidencias no disponibles en esta evaluación: {missing}")
        ids = list(dict.fromkeys(evidence_ids))
        requested = set(ids)
        already_read = set().union(*self.read_evidence_sets) if self.read_evidence_sets else set()
        pending_ids = [item for item in ids if item not in already_read]
        if requested and not pending_ids:
            self._record_research_action(ids)
            return {
                "repeated": True,
                "evidence_ids": ids,
                "evidence": [],
                "message": "Estas evidencias ya se leyeron; registra hallazgos o finaliza.",
            }
        self._record_research_action(ids)
        budget = max(0, self._available_evidence_budget("read_evidence"))
        selected = []
        omitted = []
        used = 0
        for eid in pending_ids:
            item = self._for_model(self.evidence_by_id[eid])
            tokens = self.token_estimator.count(json.dumps(item, ensure_ascii=False))
            if len(selected) < 4 and used + tokens <= budget:
                selected.append(eid)
                used += tokens
            else:
                omitted.append(eid)
        if selected:
            self.read_evidence_sets.append(set(selected))
        return {
            "repeated": False,
            "evidence_ids": ids,
            "selected_evidence_ids": selected,
            "evidence": [
                self._for_model(self.evidence_by_id[item]) for item in selected
            ],
            "omitted_evidence_ids": omitted,
            "token_estimate": used,
            "message": "Resultados paginados por presupuesto; solicita los IDs omitidos en otra llamada."
            if omitted
            else None,
        }

    def read_memory(self, finding_ids=None, offset=0, limit=20):
        findings = self.memory.get("findings", [])
        if finding_ids is not None:
            if not isinstance(finding_ids, list) or any(
                not isinstance(x, str) for x in finding_ids
            ):
                raise ValueError("finding_ids debe ser una lista de IDs.")
            selected = [x for x in findings if x.get("id") in finding_ids]
        else:
            if (
                not isinstance(offset, int)
                or offset < 0
                or not isinstance(limit, int)
                or not 1 <= limit <= 50
            ):
                raise ValueError(
                    "offset/limit inválidos; limit debe estar entre 1 y 50."
                )
            selected = findings[offset : offset + limit]
        return {
            "finding_count": len(findings),
            "findings": selected,
            "offset": offset,
            "returned_count": len(selected),
            "pending_question_count": len(self.memory.get("pending_questions", [])),
            "contradiction_count": len(self.memory.get("contradictions", [])),
            "coverage_limitation_count": len(
                self.memory.get("coverage_limitations", [])
            ),
        }

    def update_memory(self, changes):
        if not isinstance(changes, dict):
            raise ValueError("changes debe ser un objeto.")
        before = _memory_projection(self.memory)
        findings = {item["id"]: item for item in self.memory.get("findings", [])}
        retired = changes.get("retire_findings", [])
        if not isinstance(retired, list) or any(
            not isinstance(x, str) for x in retired
        ):
            raise ValueError("retire_findings debe ser una lista de IDs.")
        retired_ids = list(dict.fromkeys(retired))
        if any(finding_id not in findings for finding_id in retired_ids):
            raise ValueError("No se puede retirar un hallazgo inexistente.")
        for finding_id in retired_ids:
            findings.pop(finding_id)
        updates = changes.get("findings", changes.get("upsert_findings", []))
        if not isinstance(updates, list):
            raise ValueError("findings debe ser una lista.")
        current_max = max(
            [
                int(match.group(1))
                for key in findings
                if (match := re.fullmatch(r"F(\d+)", key))
            ]
            + [0]
        )
        next_number = max(int(self.memory.get("finding_sequence", 0)), current_max) + 1
        added = []
        used_ids = {x["id"] for x in self.memory.get("findings", [])} | set(
            self.memory.get("retired_finding_ids", [])
        )
        validated = []
        for item in updates:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("statement"), str)
                or not item["statement"].strip()
            ):
                raise ValueError("Cada hallazgo requiere statement no vacío.")
            evidence_ids = item.get("evidence_ids", [])
            if (
                not isinstance(evidence_ids, list)
                or not evidence_ids
                or any(
                    not isinstance(x, str) or x not in self.evidence_by_id
                    for x in evidence_ids
                )
            ):
                raise ValueError(
                    "Los hallazgos solo pueden citar evidence_ids registrados en esta evaluación."
                )
            obligation = item.get("obligation", "unknown")
            if obligation not in {"mandatory", "optional", "conditional", "unknown"}:
                raise ValueError(f"Obligation no admitida: {obligation}")
            kind = item.get("kind", "requirement")
            if kind not in {"requirement", "condition", "exception", "other"}:
                raise ValueError(f"Categoría de hallazgo no admitida: {kind}")
            finding_id = item.get("id")
            if finding_id is None:
                signature = _finding_signature(
                    {
                        "statement": item["statement"].strip(),
                        "kind": kind,
                        "obligation": obligation,
                        "conditions": _strings(item.get("conditions", [])),
                        "exceptions": _strings(item.get("exceptions", [])),
                        "evidence_ids": list(dict.fromkeys(evidence_ids)),
                    }
                )
                finding_id = next(
                    (
                        prior["id"]
                        for prior in findings.values()
                        if _finding_signature(prior) == signature
                    ),
                    None,
                )
                if finding_id is None:
                    finding_id = f"F{next_number:03d}"
                    next_number += 1
            if not isinstance(finding_id, str) or not re.fullmatch(
                r"F\d{3,}", finding_id
            ):
                raise ValueError("El ID del hallazgo debe seguir el formato F001.")
            if finding_id in used_ids and finding_id not in findings:
                raise ValueError(
                    f"No se puede reutilizar un identificador retirado: {finding_id}"
                )
            if finding_id in used_ids and finding_id not in {
                x["id"] for x in self.memory.get("findings", [])
            }:
                raise ValueError(
                    f"Identificador repetido en la actualización: {finding_id}"
                )
            if any(x["id"] == finding_id for x in validated):
                raise ValueError(f"Identificador duplicado: {finding_id}")
            prior = findings.get(finding_id, {})
            finding = {
                "id": finding_id,
                "statement": item["statement"].strip(),
                "kind": kind,
                "obligation": obligation,
                "conditions": _strings(item.get("conditions", [])),
                "exceptions": _strings(item.get("exceptions", [])),
                "evidence_ids": list(dict.fromkeys(evidence_ids)),
                "verification_status": "unverified",
                "created_at": prior.get("created_at") or _now(),
                "updated_at": _now() if prior else None,
            }
            validated.append(finding)
            match = re.fullmatch(r"F(\d+)", finding_id)
            if match:
                current_max = max(current_max, int(match.group(1)))
        pending = (
            _strings(changes["pending_questions"])
            if "pending_questions" in changes
            else self.memory.get("pending_questions", [])
        )
        contradictions = (
            _strings(changes["contradictions"])
            if "contradictions" in changes
            else self.memory.get("contradictions", [])
        )
        limitations = (
            _strings(changes["coverage_limitations"])
            if "coverage_limitations" in changes
            else self.memory.get("coverage_limitations", [])
        )
        coverage_status = changes.get(
            "coverage_status", self.memory.get("coverage_status", "unknown")
        )
        if coverage_status not in {"sufficient", "insufficient", "unknown"}:
            raise ValueError(
                "coverage_status debe ser sufficient, insufficient o unknown."
            )
        if coverage_status == "sufficient" and not any(
            evidence_id in self.evidence_by_id
            for finding in [*findings.values(), *validated]
            for evidence_id in finding.get("evidence_ids", [])
        ):
            raise ValueError(
                "coverage_status sufficient requiere hallazgos sustentados en evidencias registradas."
            )
        for finding in validated:
            findings[finding["id"]] = finding
            added.append(finding["id"])
        self.memory["pending_questions"] = pending
        self.memory["contradictions"] = contradictions
        self.memory["coverage_limitations"] = limitations
        self.memory["coverage_status"] = coverage_status
        self.memory["findings"] = sorted(findings.values(), key=lambda x: x["id"])
        self.memory["retired_finding_ids"] = list(
            dict.fromkeys(self.memory.get("retired_finding_ids", []) + retired_ids)
        )
        self.memory["finding_sequence"] = max(
            int(self.memory.get("finding_sequence", 0)), current_max, next_number - 1
        )
        after = _memory_projection(self.memory)
        changed_fields = [key for key in before if before[key] != after[key]]
        material_change = bool(changed_fields)
        if material_change:
            self.research_actions_since_update = 0
            self.searched_evidence_since_update.clear()
        return {
            "findings_registered": added,
            "findings_retired": retired_ids,
            "finding_count": len(self.memory["findings"]),
            "pending_question_count": len(self.memory.get("pending_questions", [])),
            "material_change": material_change,
            "changed_fields": changed_fields,
            "repeated": not material_change,
        }

    def _register(self, item, *, origin, expanded_from=None):
        identity_key = hashlib.sha256(
            json.dumps(
                {
                    "chunks": item.get("chunk_ids"),
                    "representation_sha256": item.get("representation_sha256"),
                    "text_fingerprint": item.get("text_fingerprint"),
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        existing = self.evidence_keys.get(identity_key)
        if existing:
            return self.evidence_by_id[existing]
        index = len(self.evidence_by_id) + 1
        evidence_id = f"E{index:03d}"
        saved = {
            **item,
            "evidence_id": evidence_id,
            "identity_key": identity_key,
            "origin": origin,
            "expanded_from": expanded_from,
        }
        self.store.append_evidence(self.evaluation_id, saved)
        self.evidence_by_id[evidence_id] = saved
        self.evidence_keys[identity_key] = evidence_id
        return saved

    @staticmethod
    def _for_model(item):
        refs = []
        for ref in item.get("document_references", []):
            provenance = ref.get("provenance") or {}
            refs.append(
                {
                    "source": ref.get("source"),
                    "source_id": ref.get("source_id"),
                    "reference": ref.get("reference")
                    or provenance.get("reference")
                    or provenance.get("variant_reference"),
                    "file_name": ref.get("file_name")
                    or provenance.get("file_name")
                    or provenance.get("nombreFic"),
                }
            )
        locator = item.get("locator") or {}
        result = {
            "evidence_id": item["evidence_id"],
            "text": item.get("text", ""),
            "context_text": item.get("context_text", ""),
            "section_hierarchy": item.get("section_hierarchy")
            or locator.get("section_hierarchy", []),
            "locator": {
                "label": locator.get("label"),
                "section": locator.get("section"),
            },
            "page_start": item.get("page_start"),
            "page_end": item.get("page_end"),
            "block_type": item.get("block_type"),
            "document_references": refs,
        }
        applicability = item.get("applicability")
        if applicability:
            result["applicability"] = {
                k: applicability.get(k)
                for k in ("classification", "basis", "directly_applicable")
            }
        return result

    def progress_summary(self):
        return {
            "document_inventory": {
                "documents_seen": len(self.seen_document_ids),
                "total_documents": self.document_inventory_total,
                "next_offset": self.document_inventory_next_offset,
                "complete": (
                    self.document_inventory_next_offset is None
                    and self.document_inventory_total is not None
                ),
            },
            "research_actions_since_memory_update": self.research_actions_since_update,
            "available_evidence_ids": list(self.evidence_by_id)[-24:],
            "new_evidence_ids_since_memory_update": sorted(
                self.searched_evidence_since_update
            )[-12:],
            "recent_searches": [
                {
                    "query": row["query"][:120],
                    "new_evidence_count": row["new_evidence_count"],
                    "overlap_ratio": round(row["overlap_ratio"], 2),
                    "evidence_ids": row["evidence_ids"][:8],
                }
                for row in self.search_history[-6:]
            ],
        }

    def _record_research_action(self, evidence_ids=()):
        self.research_actions_since_update += 1
        self.searched_evidence_since_update.update(evidence_ids)


def _strings(value):
    if not isinstance(value, list):
        raise ValueError("El valor debe ser una lista de textos.")
    if any(not isinstance(item, str) for item in value):
        raise ValueError("La lista solo puede contener textos.")
    return list(dict.fromkeys(item.strip() for item in value if item.strip()))


def _finding_signature(item):
    return (
        " ".join(str(item.get("statement") or "").casefold().split()),
        item.get("kind", "requirement"),
        item.get("obligation", "unknown"),
        tuple(sorted(_strings(item.get("conditions", [])))),
        tuple(sorted(_strings(item.get("exceptions", [])))),
        tuple(sorted(set(item.get("evidence_ids", [])))),
    )


def _memory_projection(memory):
    findings = []
    for item in memory.get("findings", []):
        findings.append(
            {
                key: item.get(key)
                for key in (
                    "id",
                    "statement",
                    "kind",
                    "obligation",
                    "verification_status",
                )
            }
        )
        findings[-1].update(
            conditions=sorted(_strings(item.get("conditions", []))),
            exceptions=sorted(_strings(item.get("exceptions", []))),
            evidence_ids=sorted(set(item.get("evidence_ids", []))),
        )
    return {
        "findings": sorted(findings, key=lambda item: item.get("id") or ""),
        "retired_finding_ids": sorted(set(memory.get("retired_finding_ids", []))),
        "pending_questions": sorted(_strings(memory.get("pending_questions", []))),
        "contradictions": sorted(_strings(memory.get("contradictions", []))),
        "coverage_limitations": sorted(
            _strings(memory.get("coverage_limitations", []))
        ),
        "coverage_status": memory.get("coverage_status", "unknown"),
    }


def _now():
    return datetime.now(timezone.utc).isoformat()


def _overlap(evidence_ids, prior_ids):
    current = set(evidence_ids)
    if not current:
        return 0.0
    return len(current & set(prior_ids)) / len(current)
