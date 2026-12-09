"""Identidad estructurada y determinista de la convocatoria objetivo."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class CallContext:
    source: str
    identifier: str
    topic_id: str | None = None
    parent_call_id: str | None = None
    title: str | None = None
    programme: str | None = None
    alternate_ids: tuple[str, ...] = ()
    version: str = "call-context-v1"

    def __post_init__(self):
        if not self.source.strip() or not self.identifier.strip():
            raise ValueError("CallContext requiere fuente e identificador.")
        object.__setattr__(
            self,
            "alternate_ids",
            tuple(
                dict.fromkeys(
                    str(item).strip()
                    for item in self.alternate_ids
                    if item and str(item).strip()
                )
            ),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_mapping(
        cls, value: "CallContext | dict[str, Any] | None"
    ) -> "CallContext | None":
        if value is None or isinstance(value, cls):
            return value
        if not isinstance(value, dict):
            raise TypeError("CallContext debe ser un objeto o mapping.")
        allowed = {
            "source",
            "identifier",
            "topic_id",
            "parent_call_id",
            "title",
            "programme",
            "alternate_ids",
            "version",
        }
        data = {
            key: item
            for key, item in value.items()
            if key in allowed and item is not None
        }
        data["alternate_ids"] = tuple(data.get("alternate_ids") or ())
        return cls(**data)


def _values(value):
    if isinstance(value, list):
        return [str(item) for item in value if item not in (None, "")]
    if value in (None, ""):
        return []
    return [str(value)]


def _label(value):
    return next((item for item in _values(value) if not item.isdecimal()), None)


def _find_target(value, identifier):
    """Busca un registro de captura que identifique la convocatoria solicitada."""
    if isinstance(value, dict):
        ids = []
        for key in (
            "identifier",
            "id",
            "sourceId",
            "source_id",
            "codigoBDNS",
            "numeroConvocatoria",
        ):
            ids.extend(_values(value.get(key)))
        if identifier in ids:
            return value
        for child in value.values():
            found = _find_target(child, identifier)
            if found is not None:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _find_target(child, identifier)
            if found is not None:
                return found
    return None


def resolve_call_context(
    corpus_directory: str | Path,
    source: str,
    identifier: str,
    *,
    title: str | None = None,
) -> CallContext:
    """Resuelve metadatos de capturas locales sin inferir ni inventar campos."""
    source, identifier = str(source), str(identifier)
    path = Path(corpus_directory) / "index.sqlite3"
    record = None
    if path.is_file():
        db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        try:
            rows = db.execute(
                """SELECT raw_json FROM captures
                WHERE source=? AND source_id=? ORDER BY captured_at DESC,id DESC""",
                (source, identifier),
            ).fetchall()
            for (raw,) in rows:
                try:
                    payload = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                candidate = None
                if source == "sedia" and isinstance(payload, dict):
                    results = payload.get("results")
                    if (
                        isinstance(results, list)
                        and len(results) == 1
                        and isinstance(results[0], dict)
                    ):
                        candidate = results[0]
                candidate = candidate or _find_target(payload, identifier)
                if candidate is not None:
                    record = candidate
                    break
        except sqlite3.Error:
            record = None
        finally:
            db.close()
    metadata = record.get("metadata") if isinstance(record, dict) else {}
    metadata = metadata if isinstance(metadata, dict) else {}
    if source == "sedia":
        parent = _values(record.get("callIdentifier") if record else None)
        parent = parent or _values(metadata.get("callIdentifier"))
        topic = _values(record.get("identifier") if record else None) or [identifier]
        topic_title = title or next(
            iter(_values(record.get("content") if record else None)), None
        )
        programme = _label(
            (record or {}).get("frameworkProgramme")
            or metadata.get("frameworkProgramme")
        )
        alternates = (
            _values((record or {}).get("ccm2Id"))
            + _values((record or {}).get("callccm2Id"))
            + _values(metadata.get("ccm2Id"))
            + _values(metadata.get("callccm2Id"))
        )
        return CallContext(
            source,
            identifier,
            topic[0],
            parent[0] if parent else None,
            topic_title,
            programme,
            tuple(alternates),
        )
    title_value = title
    programme = None
    if isinstance(record, dict):
        title_value = title_value or next(
            iter(
                _values(
                    record.get("title")
                    or record.get("titulo")
                    or record.get("denominacion")
                    or record.get("name")
                )
            ),
            None,
        )
        programme = next(
            iter(
                _values(
                    record.get("programme")
                    or record.get("programa")
                    or record.get("instrument")
                )
            ),
            None,
        )
    return CallContext(source, identifier, title=title_value, programme=programme)


def call_context_from_bundle(bundle) -> CallContext | None:
    data = bundle.data if hasattr(bundle, "data") else bundle
    query = data.get("query") or {}
    existing = CallContext.from_mapping(query.get("call_context"))
    if existing:
        return existing
    calls = (query.get("scope") or {}).get("calls") or []
    if len(calls) != 1:
        return None
    source, identifier = calls[0]
    return CallContext(
        str(source),
        str(identifier),
        topic_id=str(identifier) if source == "sedia" else None,
    )
