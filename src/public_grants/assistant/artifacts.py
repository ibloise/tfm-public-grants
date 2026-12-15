"""Proyecciones de resultados y métricas conversacionales."""

from __future__ import annotations


def _artifact_evidence_ids(kind, artifact):
    def collect(value):
        found = set()
        if isinstance(value, dict):
            for key, item in value.items():
                if key == "evidence_ids" and isinstance(item, list):
                    found.update(x for x in item if isinstance(x, str))
                else:
                    found.update(collect(item))
        elif isinstance(value, list):
            for item in value:
                found.update(collect(item))
        return found

    if kind in {"investigation", "assessment"}:
        return collect(artifact)
    return set()


def _artifact_evaluation_ids(artifact):
    found = {
        x
        for x in (artifact.get("evaluation_id"), artifact.get("followup_evaluation_id"))
        if isinstance(x, str)
    }

    def walk(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key in {"evaluation_id", "source_evaluation_id"} and isinstance(
                    item, str
                ):
                    found.add(item)
                else:
                    walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(artifact)
    return found


def _bounded_value(value, limit=4000):
    """Limita texto devuelto al orquestador e indica cada campo que requiere consulta focalizada."""
    if isinstance(value, dict):
        return {key: _bounded_value(item, limit) for key, item in value.items()}
    if isinstance(value, list):
        rows = [_bounded_value(item, limit) for item in value[:20]]
        if len(value) > 20:
            rows.append(
                {
                    "additional_items_available": len(value) - 20,
                    "note": "Consulta por identificador para recuperar los elementos omitidos.",
                }
            )
        return rows
    if isinstance(value, str) and len(value) > limit:
        return {
            "text": value[:limit],
            "text_truncated": True,
            "additional_text_available": True,
        }
    return value


def _compact(kind, artifact):
    if kind == "search":
        rows = artifact.get("candidates", [])
        candidates = []
        for i, row in enumerate(rows[:10], 1):
            description = row.get("summary") or row.get("description") or ""
            candidates.append(
                {
                    "position": i,
                    "source": row.get("source"),
                    "call_id": str(row.get("identifier")),
                    "title": row.get("title"),
                    "programme": row.get("programme"),
                    "summary": description[:500],
                    "summary_truncated": len(description) > 500,
                    "topics": (row.get("topics") or [])[:8],
                    "topics_truncated": len(row.get("topics") or []) > 8,
                    "status": row.get("status"),
                    "closing_date": row.get("closing_date"),
                    "url": row.get("url"),
                }
            )
        recommendations = artifact.get("recommended_call_ids", [])[:5]
        return {
            "query": artifact.get("query"),
            "candidate_count": len(rows),
            "candidates": candidates,
            "recommended_call_ids": recommendations,
            "recommendation_count": len(recommendations),
            "full_result_available": True,
            "note": "Consulta get_call para una ficha completa.",
        }
    if kind == "investigation":
        return {
            "call": artifact.get("call"),
            "scope": artifact.get("scope", "focused"),
            "status": artifact.get("status"),
            "technical_status": artifact.get("technical_status"),
            "completion_status": artifact.get("completion_status"),
            "grounding_status": artifact.get("grounding_status"),
            "conclusion": artifact.get("conclusion"),
            "grounding_issues": artifact.get("grounding_issues", []),
            "finding_count": len(artifact.get("findings", [])),
            "findings": artifact.get("findings", [])[:12],
            "additional_findings_available": max(
                0, len(artifact.get("findings", [])) - 12
            ),
            "pending_questions": artifact.get("pending_questions", []),
            "coverage_limitations": artifact.get("coverage_limitations", []),
        }
    if kind == "assessment":
        return {
            "call": artifact.get("call"),
            "scope": artifact.get("scope"),
            "status": artifact.get("status"),
            "technical_status": artifact.get("technical_status"),
            "inventory_sufficient": artifact.get("inventory_sufficient"),
            "conclusion": artifact.get("conclusion"),
            "requirement_count": len(artifact.get("requirements", [])),
            "requirements": artifact.get("requirements", [])[:20],
            "additional_requirements_available": max(
                0, len(artifact.get("requirements", [])) - 20
            ),
        }
    if kind == "call":
        official = dict(artifact.get("official") or {})
        description = official.get("description") or ""
        official["description"] = description[:1000]
        official["description_truncated"] = len(description) > 1000
        return {
            "official": official,
            "characterizations": artifact.get("characterizations", []),
            "note": "Consulta get_call para una ficha completa.",
        }
    return artifact
