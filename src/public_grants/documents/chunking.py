"""Lectura estructural y fragmentación determinista del documentos."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from html import unescape
from pathlib import Path
from typing import Any

CHUNKER_VERSION = "structural-v2"
TOKEN_ESTIMATOR = "unicode-word-punctuation-v1"
_TOKEN = re.compile(r"\w+|[^\w\s]", re.UNICODE)
_SKIP_KEYS = {
    "artifacttype",
    "artifactversion",
    "captureid",
    "capturedat",
    "processedat",
    "manifestpath",
    "processingstatus",
    "sha256",
    "checksum",
    "documentoccurrences",
    "representations",
    "conversion",
    "cachehit",
    "derivedfrom",
    "previousmanifestassessment",
    "weight",
    "apiversion",
    "highlightedfragments",
    "datasource",
    "executionid",
    "runid",
    "requestid",
    "traceid",
    "provenance",
}


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(value):
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _tokens(text):
    return list(_TOKEN.finditer(text))


def estimate_tokens(text):
    """Estimación reproducible; no equivale a la tokenización de un modelo."""
    return len(_tokens(text))


def _key_name(value):
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


def _skip_key(key, *, source="bdns", path=""):
    normalized = _key_name(key)
    if normalized in _SKIP_KEYS:
        return True
    # BDNS normalized JSON can use generic business keys. Exclude only fields
    # whose technical meaning is established by their containing branch.
    technical_suffixes = (
        "sha256",
        "checksum",
        "filepath",
        "filename",
        "ingestdate",
        "queuedate",
    )
    if normalized.endswith(technical_suffixes):
        return True
    if source == "sedia" and normalized in {
        "url",
        "href",
        "link",
        "links",
        "path",
        "localpath",
        "reference",
        "identifier",
        "callidentifier",
        "language",
        "original",
    }:
        return True
    if source == "bdns" and (
        normalized in {"url", "href", "link", "links", "path", "localpath"}
        and re.search(
            r"(?:documentos|documentoccurrences|archivos|ficheros|referencias|anexos|documentacion)",
            path,
            re.I,
        )
    ):
        return True
    return False


@dataclass(frozen=True)
class ChunkingConfig:
    target_tokens: int = 400
    max_tokens: int = 800
    overlap_tokens: int = 50

    def __post_init__(self):
        if self.target_tokens < 1 or self.max_tokens < self.target_tokens:
            raise ValueError("Se requiere 1 <= target_tokens <= max_tokens")
        if self.overlap_tokens < 0 or self.overlap_tokens >= self.max_tokens:
            raise ValueError("overlap_tokens debe estar entre 0 y max_tokens - 1")

    @property
    def fingerprint(self):
        return _digest(
            {
                "version": CHUNKER_VERSION,
                "estimator": TOKEN_ESTIMATOR,
                "target_tokens": self.target_tokens,
                "max_tokens": self.max_tokens,
                "overlap_tokens": self.overlap_tokens,
            }
        )


@dataclass(frozen=True)
class DocumentBlock:
    """Unidad intermedia con texto indexable y localización en el original."""

    block_type: str
    text: str
    position: int
    section_hierarchy: tuple[str, ...] = ()
    source_path: str = "$"
    source_refs: tuple[str, ...] = ()
    page_start: int | None = None
    page_end: int | None = None
    group_key: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    occurrence_contexts: tuple[dict[str, Any], ...] = ()


@dataclass
class DocumentReadResult:
    blocks: list[DocumentBlock]
    representation_type: str
    representation_sha256: str
    limitations: list[dict[str, str]] = field(default_factory=list)
    valid: bool = True


@dataclass(frozen=True)
class Chunk:
    """Fragmento determinista previo a su persistencia."""

    chunk_id: str
    document_id: str
    text: str
    position: int
    block_type: str
    section_hierarchy: tuple[str, ...]
    locator: dict[str, Any]
    page_start: int | None
    page_end: int | None
    chunking_version: str
    representation_type: str
    representation_sha256: str
    token_count: int
    context_text: str

    @property
    def content_hash(self):
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()

    @property
    def token_estimate(self):
        return self.token_count


class StructuredDocumentReader:
    """Lee JSON normalizado, captura SEDIA o JSON exportado por Docling."""

    def __init__(self, corpus_root):
        self.root = Path(corpus_root).resolve()

    def read(self, document):
        limitations = []
        primary_kind = document["representation_type"]
        primary = self._read_artifact(
            document["path"], document["representation_sha256"]
        )
        if primary is None:
            limitations.append(
                self._limitation(
                    "representation_unavailable",
                    document["path"],
                    "No se pudo leer o verificar la representación principal.",
                )
            )
            if primary_kind == "docling_json":
                fallback = self._markdown_fallback(document, limitations)
                if fallback:
                    return fallback
            return DocumentReadResult(
                [], primary_kind, document["representation_sha256"], limitations, False
            )
        data, _ = primary
        if primary_kind == "normalized_json":
            blocks = self._bdns_blocks(data)
            if not blocks:
                limitations.append(
                    self._limitation(
                        "empty_indexable_content",
                        document["path"],
                        "El JSON normalizado no contiene campos textuales indexables.",
                    )
                )
            return DocumentReadResult(
                blocks, primary_kind, document["representation_sha256"], limitations
            )
        if primary_kind == "normalized_sedia_consolidated_capture":
            blocks = self._sedia_blocks(data)
            if not blocks:
                limitations.append(
                    self._limitation(
                        "empty_indexable_content",
                        document["path"],
                        "La captura consolidada SEDIA no contiene texto de variantes indexable.",
                    )
                )
            return DocumentReadResult(
                blocks, primary_kind, document["representation_sha256"], limitations
            )
        if primary_kind == "docling_json":
            try:
                blocks = self._docling_blocks(data)
            except Exception as exc:
                limitations.append(
                    self._limitation(
                        "docling_json_unusable",
                        document["path"],
                        f"No se pudo recorrer DoclingDocument mediante docling_core: {type(exc).__name__}: {exc}",
                    )
                )
                blocks = []
            if blocks:
                return DocumentReadResult(
                    blocks, primary_kind, document["representation_sha256"], limitations
                )
            limitations.append(
                self._limitation(
                    "docling_json_empty",
                    document["path"],
                    "Docling no produjo bloques textuales utilizables.",
                )
            )
            fallback = self._markdown_fallback(document, limitations)
            if fallback:
                return fallback
            return DocumentReadResult(
                [], primary_kind, document["representation_sha256"], limitations, False
            )
        limitations.append(
            self._limitation(
                "representation_type_unsupported",
                document["path"],
                f"Tipo de representación no soportado: {primary_kind}",
            )
        )
        return DocumentReadResult(
            [], primary_kind, document["representation_sha256"], limitations, False
        )

    def _read_artifact(self, relative_path, expected_hash):
        path = Path(relative_path)
        if path.is_absolute():
            return None
        full_path = (self.root / path).resolve()
        if not full_path.is_relative_to(self.root):
            return None
        try:
            data = full_path.read_bytes()
        except OSError:
            return None
        actual = hashlib.sha256(data).hexdigest()
        if expected_hash and actual != expected_hash:
            return None
        try:
            return json.loads(data), actual
        except (ValueError, UnicodeDecodeError):
            return None

    def _hash_matches(self, relative_path, expected_hash):
        path = Path(relative_path)
        if path.is_absolute():
            return False
        full_path = (self.root / path).resolve()
        if not full_path.is_relative_to(self.root):
            return False
        try:
            actual = hashlib.sha256(full_path.read_bytes()).hexdigest()
        except OSError:
            return False
        return actual == expected_hash

    @staticmethod
    def _limitation(code, path, detail):
        return {"code": code, "path": path, "detail": detail}

    def _bdns_blocks(self, data):
        blocks = []

        def visit(value, path, parent_label, section=()):
            if isinstance(value, dict):
                for key, child in value.items():
                    if _skip_key(key, source="bdns", path=path):
                        continue
                    label = f"{parent_label}.{key}" if parent_label else str(key)
                    visit(child, f"{path}.{key}" if path else key, label, section)
            elif isinstance(value, list):
                for ordinal, child in enumerate(value):
                    visit(child, f"{path}[{ordinal}]", parent_label, section)
            elif isinstance(value, (str, int, float)) and not isinstance(value, bool):
                text = str(value).strip()
                if text:
                    blocks.append(
                        DocumentBlock(
                            "field",
                            f"{parent_label}: {text}",
                            len(blocks),
                            section,
                            path or "$",
                            (path or "$",),
                            group_key=path or "$",
                        )
                    )
            elif isinstance(value, bool):
                blocks.append(
                    DocumentBlock(
                        "field",
                        f"{parent_label}: {str(value).lower()}",
                        len(blocks),
                        section,
                        path or "$",
                        (path or "$",),
                        group_key=path or "$",
                    )
                )

        if isinstance(data, dict):
            visit(data, "", "", ())
        return blocks

    def _sedia_blocks(self, data):
        blocks = []
        variants = data.get("variants") if isinstance(data, dict) else None
        if not isinstance(variants, list):
            return blocks
        for variant_index, variant in enumerate(variants):
            if not isinstance(variant, dict):
                continue
            reference = variant.get("reference")
            appearances = variant.get("appearances")
            if not isinstance(appearances, list):
                continue
            for appearance_index, appearance in enumerate(appearances):
                if not isinstance(appearance, dict) or not isinstance(
                    appearance.get("record"), dict
                ):
                    continue
                record = appearance["record"]
                identity = appearance.get("identity") or {}
                language = identity.get("language") or record.get("language")
                page, position = appearance.get("page"), appearance.get("position")
                original = appearance.get("original") or {}
                context = {
                    "variant_reference": reference,
                    "language": language,
                    "page": page,
                    "result_position": position,
                    "original_page_path": original.get("path"),
                    "original_page_sha256": original.get("sha256"),
                    "appearance_path": f"variants[{variant_index}].appearances[{appearance_index}].record",
                }
                start = len(blocks)
                self._walk_fields(
                    record,
                    f"variants[{variant_index}].record",
                    "",
                    blocks,
                    group_prefix=f"{reference}|{language}",
                    context=context,
                )
                # Canonical structural path excludes appearance ordinal; contexts remain distinct.
                for offset in range(start, len(blocks)):
                    block = blocks[offset]
                    normalized_path = re.sub(
                        r"\.appearances\[\d+\]", "", block.source_path
                    )
                    blocks[offset] = DocumentBlock(
                        block.block_type,
                        block.text,
                        block.position,
                        block.section_hierarchy,
                        normalized_path,
                        (normalized_path,),
                        block.page_start,
                        block.page_end,
                        block.group_key,
                        {
                            **block.metadata,
                            "variant_reference": reference,
                            "variant_language": language,
                        },
                        (context,),
                    )
        deduplicated = {}
        for block in blocks:
            key = (
                block.block_type,
                block.text,
                block.source_path,
                block.group_key,
                block.metadata.get("variant_reference"),
                block.metadata.get("variant_language"),
            )
            prior = deduplicated.get(key)
            if prior is None:
                deduplicated[key] = block
                continue
            contexts = {
                _canonical(item): item
                for item in prior.occurrence_contexts + block.occurrence_contexts
            }
            deduplicated[key] = DocumentBlock(
                prior.block_type,
                prior.text,
                prior.position,
                prior.section_hierarchy,
                prior.source_path,
                prior.source_refs,
                prior.page_start,
                prior.page_end,
                prior.group_key,
                prior.metadata,
                tuple(contexts[item] for item in sorted(contexts)),
            )
        return list(deduplicated.values())

    def _walk_fields(self, value, path, label, blocks, *, group_prefix, context):
        if isinstance(value, dict):
            for key, child in value.items():
                if (
                    _skip_key(key, source="sedia", path=path)
                    or key == "children"
                    or key in {"metadata", "enrichedMetadata"}
                    and not isinstance(child, dict)
                ):
                    continue
                next_path = f"{path}.{key}"
                next_label = f"{label}.{key}" if label else str(key)
                if key in {"metadata", "enrichedMetadata"}:
                    self._walk_fields(
                        child,
                        next_path,
                        label,
                        blocks,
                        group_prefix=group_prefix,
                        context=context,
                    )
                else:
                    self._walk_fields(
                        child,
                        next_path,
                        next_label,
                        blocks,
                        group_prefix=group_prefix,
                        context=context,
                    )
        elif isinstance(value, list):
            for ordinal, child in enumerate(value):
                self._walk_fields(
                    child,
                    f"{path}[{ordinal}]",
                    label,
                    blocks,
                    group_prefix=group_prefix,
                    context=context,
                )
        elif isinstance(value, str):
            text = unescape(value).strip()
            if text:
                # Use a stable route without the appearance index for duplicate appearances.
                route = re.sub(r"\.appearances\[\d+\]", "", path)
                display = f"{label}: {text}" if label else text
                blocks.append(
                    DocumentBlock(
                        "field",
                        display,
                        len(blocks),
                        (),
                        route,
                        (route,),
                        group_key=f"{group_prefix}|{route}|{_digest(text)}",
                        metadata={
                            "variant_reference": context["variant_reference"],
                            "variant_language": context["language"],
                        },
                        occurrence_contexts=(context,),
                    )
                )

    def _docling_blocks(self, data):
        if data.get("schema_name") == "DoclingBatchedDocument":
            blocks = []
            for batch in data.get("batches", []):
                artifact = self._read_artifact(
                    batch["document_path"], batch["document_sha256"]
                )
                if artifact is None:
                    raise ValueError(
                        f"Representación ausente o corrupta del lote {batch['number']}"
                    )
                batch_data, _ = artifact
                boundary = (
                    f"Discontinuidad estructural: páginas {batch['page_start']}–"
                    f"{batch['page_end']} (lote {batch['number']}/"
                    f"{data['total_batches']})"
                )
                for block in self._docling_document_blocks(batch_data):
                    batch_prefix = f"page-batch[{batch['number']}]"
                    source_path = f"{batch_prefix}:{block.source_path}"
                    source_refs = tuple(
                        f"{batch_prefix}:{reference}" for reference in block.source_refs
                    )
                    blocks.append(
                        DocumentBlock(
                            block.block_type,
                            block.text,
                            len(blocks),
                            (boundary, *block.section_hierarchy),
                            source_path,
                            source_refs,
                            block.page_start,
                            block.page_end,
                            f"{batch_prefix}:{block.group_key}",
                            {
                                **block.metadata,
                                **(
                                    {
                                        "table_ref": (
                                            f"{batch_prefix}:{block.metadata['table_ref']}"
                                        )
                                    }
                                    if block.metadata.get("table_ref")
                                    else {}
                                ),
                                "processing_batch": batch["number"],
                                "processing_batch_total": data["total_batches"],
                            },
                            block.occurrence_contexts,
                        )
                    )
            return blocks

        return self._docling_document_blocks(data)

    def _docling_document_blocks(self, data):
        # Docling's public model restores reference resolution and ordered body traversal.
        from docling_core.types.doc import ContentLayer, DoclingDocument

        document = DoclingDocument.model_validate(data)
        blocks, headings = [], []
        for item, level in document.iterate_items(
            with_groups=False,
            traverse_pictures=True,
            included_content_layers={ContentLayer.BODY},
        ):
            label = getattr(item, "label", None)
            label = getattr(label, "value", label)
            label = str(label or "unknown")
            if label in {"page_header", "page_footer"}:
                continue
            ref = getattr(item, "self_ref", None) or f"order:{len(blocks)}"
            raw_text = getattr(item, "text", None)
            if label in {"title", "section_header"}:
                heading = str(raw_text or "").strip()
                header_level = getattr(item, "level", None) or level or 1
                while headings and headings[-1][0] >= header_level:
                    headings.pop()
                if heading:
                    headings.append((header_level, heading))
                continue
            section = tuple(text for _, text in headings)
            pages = sorted(
                {
                    int(prov.page_no)
                    for prov in (getattr(item, "prov", None) or [])
                    if getattr(prov, "page_no", None) is not None
                }
            )
            page_start, page_end = (pages[0], pages[-1]) if pages else (None, None)
            if label == "table":
                text, table_meta = self._table_text(item, document)
                if not text.strip():
                    continue
                blocks.append(
                    DocumentBlock(
                        "table",
                        text,
                        len(blocks),
                        section,
                        ref,
                        (ref,),
                        page_start,
                        page_end,
                        group_key=f"table:{ref}",
                        metadata=table_meta,
                    )
                )
                continue
            if isinstance(raw_text, str) and raw_text.strip():
                block_type = (
                    "list"
                    if label == "list_item"
                    else "footnote"
                    if label == "footnote"
                    else "paragraph"
                )
                parent = getattr(item, "parent", None)
                parent_ref = getattr(parent, "cref", None) or getattr(
                    parent, "ref", None
                )
                blocks.append(
                    DocumentBlock(
                        block_type,
                        raw_text.strip(),
                        len(blocks),
                        section,
                        ref,
                        (ref,),
                        page_start,
                        page_end,
                        group_key=f"{section}|{block_type}|{parent_ref or 'body'}",
                        metadata={"docling_label": label, "reading_order": len(blocks)},
                    )
                )
            elif label not in {"picture"}:
                # Preserve future Docling text-bearing item types without serializing metadata.
                fallback = getattr(item, "orig", None)
                if isinstance(fallback, str) and fallback.strip():
                    blocks.append(
                        DocumentBlock(
                            "unknown",
                            fallback.strip(),
                            len(blocks),
                            section,
                            ref,
                            (ref,),
                            page_start,
                            page_end,
                            group_key=f"{section}|unknown",
                            metadata={
                                "docling_label": label,
                                "reading_order": len(blocks),
                            },
                        )
                    )
        return blocks

    @staticmethod
    def _table_text(item, document):
        data = getattr(item, "data", None)
        grid = getattr(data, "grid", None) or []
        rows = [
            [str(getattr(cell, "text", "") or "").strip() for cell in row]
            for row in grid
        ]
        if not rows:
            return "", {
                "table_rows": [],
                "table_headers": [],
                "table_ref": item.self_ref,
            }
        header_rows = sorted(
            {
                cell.start_row_offset_idx
                for row in grid
                for cell in row
                if bool(getattr(cell, "column_header", False))
            }
        )
        explicit_header = bool(header_rows)
        if explicit_header:
            width = max((len(row) for row in rows), default=0)
            headers = [
                " / ".join(
                    value
                    for row_index in header_rows
                    if row_index < len(rows) and len(rows[row_index]) > column
                    for value in [rows[row_index][column]]
                    if value
                )
                for column in range(width)
            ]
            body = [row for idx, row in enumerate(rows) if idx not in header_rows]
            body_start = 1
        else:
            headers = []
            body = rows
            body_start = 1
        captions = []
        for caption in getattr(item, "captions", None) or []:
            resolved = (
                caption.resolve(doc=document)
                if hasattr(caption, "resolve")
                else caption
            )
            text = str(getattr(resolved, "text", "") or "").strip()
            if text:
                captions.append(text)
        title = " ".join(value for value in captions if value)
        try:
            rendered = item.export_to_markdown(doc=document)
        except Exception:
            rendered = ""
        if not rendered:
            rendered = "\n".join(" | ".join(row) for row in rows)
        if title:
            rendered = title + "\n\n" + rendered
        if not explicit_header:
            rendered = (
                title
                + ("\n\n" if title else "")
                + "\n".join(" | ".join(row) for row in rows)
            )
        merged_cells = sum(
            1
            for row in grid
            for cell in row
            if getattr(cell, "start_row_offset_idx", 0) + 1
            < getattr(cell, "end_row_offset_idx", 1)
            or getattr(cell, "start_col_offset_idx", 0) + 1
            < getattr(cell, "end_col_offset_idx", 1)
        )
        return rendered, {
            "table_headers": headers,
            "table_rows": body,
            "table_data_row_start": body_start,
            "table_title": title,
            "table_ref": item.self_ref,
            "header_explicit": explicit_header,
            "header_row_indices": header_rows,
            "merged_cell_count": merged_cells,
        }

    def _markdown_fallback(self, document, limitations):
        try:
            artifacts = json.loads(document["alternate_representations_json"])
        except (ValueError, TypeError):
            artifacts = []
        artifact = next(
            (item for item in artifacts if item.get("kind") == "markdown"), None
        )
        if not artifact:
            return None
        path = Path(artifact.get("path", ""))
        if path.is_absolute():
            return None
        full_path = (self.root / path).resolve()
        if not full_path.is_relative_to(self.root):
            return None
        try:
            raw = full_path.read_bytes()
        except OSError:
            return None
        actual = hashlib.sha256(raw).hexdigest()
        if artifact.get("sha256") and artifact["sha256"] != actual:
            return None
        text = raw.decode("utf-8", errors="replace")
        blocks = []
        section = []
        for line_number, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped:
                continue
            heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
            if heading:
                depth, title = len(heading.group(1)), heading.group(2).strip()
                section = section[: depth - 1] + [title]
                continue
            if stripped.startswith("|") and stripped.endswith("|"):
                # Markdown tables are kept as a row-aware block; divider rows are excluded.
                if re.fullmatch(r"\|[\s:|-]+\|", stripped):
                    continue
                cells = [cell.strip() for cell in stripped.strip("|").split("|")]
                if blocks and blocks[-1].block_type == "table":
                    previous = blocks[-1]
                    rows = previous.metadata["table_rows"] + [cells]
                    blocks[-1] = DocumentBlock(
                        "table",
                        previous.text + "\n" + stripped,
                        previous.position,
                        tuple(section),
                        previous.source_path,
                        previous.source_refs,
                        group_key=previous.group_key,
                        metadata={**previous.metadata, "table_rows": rows},
                    )
                else:
                    blocks.append(
                        DocumentBlock(
                            "table",
                            stripped,
                            len(blocks),
                            tuple(section),
                            f"markdown:line:{line_number}",
                            (f"markdown:line:{line_number}",),
                            group_key=f"mdtable:{line_number}",
                            metadata={
                                "table_headers": cells,
                                "table_rows": [],
                                "table_data_row_start": 1,
                            },
                        )
                    )
                continue
            list_item = bool(re.match(r"^(?:[-*+] |\d+[.)] )", stripped))
            block_type = "list" if list_item else "paragraph"
            blocks.append(
                DocumentBlock(
                    block_type,
                    stripped,
                    len(blocks),
                    tuple(section),
                    f"markdown:line:{line_number}",
                    (f"markdown:line:{line_number}",),
                    group_key=f"{section}|{block_type}|{'list' if list_item else 'paragraph'}",
                )
            )
        if blocks:
            limitations.append(
                self._limitation(
                    "markdown_fallback_used",
                    artifact["path"],
                    "Se utilizó Markdown alternativo porque la estructura JSON Docling no estaba disponible.",
                )
            )
            return DocumentReadResult(blocks, "markdown", actual, limitations)
        return None

    def _markdown_hash_matches(self, document, expected_hash):
        try:
            artifacts = json.loads(document["alternate_representations_json"])
        except (ValueError, TypeError):
            return False
        artifact = next(
            (item for item in artifacts if item.get("kind") == "markdown"), None
        )
        if not artifact:
            return False
        path = Path(artifact.get("path", ""))
        if path.is_absolute():
            return False
        full_path = (self.root / path).resolve()
        if not full_path.is_relative_to(self.root):
            return False
        try:
            actual = hashlib.sha256(full_path.read_bytes()).hexdigest()
        except OSError:
            return False
        return actual == expected_hash and (
            not artifact.get("sha256") or artifact["sha256"] == actual
        )


class StructuralChunker:
    def __init__(self, config=None):
        self.config = config or ChunkingConfig()

    def chunk(self, document_id, representation_type, representation_sha256, blocks):
        chunks, limitations, current = [], [], []

        def flush():
            if current:
                chunks.extend(
                    self._make_chunk(
                        document_id,
                        representation_type,
                        representation_sha256,
                        len(chunks),
                        current,
                        self.config.fingerprint,
                    )
                )
                current.clear()

        for block in blocks:
            if block.block_type == "table":
                flush()
                if not block.metadata.get("header_explicit", True):
                    limitations.append(
                        {
                            "code": "table_header_structure_unknown",
                            "path": block.source_path,
                            "detail": "Docling no identificó encabezados; se conservaron todas las filas sin inferir cabecera.",
                        }
                    )
                if len(
                    block.metadata.get("header_row_indices", [])
                ) > 1 or block.metadata.get("merged_cell_count", 0):
                    limitations.append(
                        {
                            "code": "table_complex_structure",
                            "path": block.source_path,
                            "detail": "La tabla contiene encabezados multinivel o celdas fusionadas; se conserva el texto sin garantizar reconstrucción tabular completa.",
                        }
                    )
                chunks.extend(
                    self._table_chunks(
                        document_id,
                        representation_type,
                        representation_sha256,
                        len(chunks),
                        block,
                        limitations,
                    )
                )
                continue
            pieces = self._split_long_block(block)
            for piece, token_start, token_end in pieces:
                if current:
                    prior = current[0]
                    same_group = (
                        prior.group_key == piece.group_key
                        and prior.section_hierarchy == piece.section_hierarchy
                        and prior.block_type == piece.block_type
                    )
                    candidate = "\n\n".join(item.text for item in current + [piece])
                    if (
                        not same_group
                        or estimate_tokens(candidate) > self.config.target_tokens
                    ):
                        flush()
                if estimate_tokens(piece.text) > self.config.max_tokens:
                    limitations.append(
                        {
                            "code": "oversized_atomic_block",
                            "path": piece.source_path,
                            "detail": f"Un bloque indivisible supera max_tokens ({estimate_tokens(piece.text)} > {self.config.max_tokens}).",
                        }
                    )
                if (
                    current
                    and estimate_tokens(
                        "\n\n".join(item.text for item in current + [piece])
                    )
                    > self.config.max_tokens
                ):
                    flush()
                current.append(piece)
        flush()
        chunks = self._deduplicate(chunks)
        for item in chunks:
            if item.token_estimate > self.config.max_tokens:
                reason = (
                    "table_rendering_or_indivisible_row"
                    if item.block_type == "table"
                    else "indivisible_or_unexpected_block"
                )
                limitations.append(
                    {
                        "code": "chunk_exceeds_max_tokens",
                        "path": item.locator.get("source_refs", [None])[0],
                        "chunk_id": item.chunk_id,
                        "detail": f"Chunk {item.chunk_id} estima {item.token_estimate} tokens; máximo configurado {self.config.max_tokens}; motivo={reason}.",
                    }
                )
        return chunks, limitations

    def _split_long_block(self, block):
        spans = _tokens(block.text)
        if len(spans) <= self.config.max_tokens:
            return [(block, 0, len(spans))]
        output, start = [], 0
        step = max(1, self.config.max_tokens - self.config.overlap_tokens)
        while start < len(spans):
            end = min(start + self.config.max_tokens, len(spans))
            text = block.text[spans[start].start() : spans[end - 1].end()]
            piece = DocumentBlock(
                block.block_type,
                text,
                block.position,
                block.section_hierarchy,
                block.source_path,
                block.source_refs,
                block.page_start,
                block.page_end,
                block.group_key,
                {**block.metadata, "token_window": [start, end]},
                block.occurrence_contexts,
            )
            output.append((piece, start, end))
            if end == len(spans):
                break
            start += step
        return output

    def _table_chunks(
        self,
        document_id,
        representation_type,
        representation_sha256,
        position,
        block,
        limitations,
    ):
        rows = block.metadata.get("table_rows") or []
        headers = block.metadata.get("table_headers") or []
        structured_text = self._render_table(
            headers, rows, block.metadata.get("table_title", "")
        )
        if (
            not rows
            or max(estimate_tokens(block.text), estimate_tokens(structured_text))
            <= self.config.max_tokens
        ):
            if rows:
                block = DocumentBlock(
                    block.block_type,
                    block.text,
                    block.position,
                    block.section_hierarchy,
                    block.source_path,
                    block.source_refs,
                    block.page_start,
                    block.page_end,
                    block.group_key,
                    {**block.metadata, "row_range": [1, len(rows)]},
                    block.occurrence_contexts,
                )
            return self._make_chunk(
                document_id,
                representation_type,
                representation_sha256,
                position,
                [block],
                self.config.fingerprint,
            )
        output, selected, row_start = [], [], 1
        for row_index, row in enumerate(rows, start=1):
            candidate_rows = selected + [row]
            table_text = self._render_table(
                headers, candidate_rows, block.metadata.get("table_title", "")
            )
            if selected and estimate_tokens(table_text) > self.config.target_tokens:
                output.extend(
                    self._make_table_part(
                        document_id,
                        representation_type,
                        representation_sha256,
                        position + len(output),
                        block,
                        headers,
                        selected,
                        row_start,
                        row_index - 1,
                    )
                )
                row_start, selected = row_index, []
            selected.append(row)
            if (
                estimate_tokens(
                    self._render_table(
                        headers, selected, block.metadata.get("table_title", "")
                    )
                )
                > self.config.max_tokens
            ):
                limitations.append(
                    {
                        "code": "oversized_table_row",
                        "path": block.source_path,
                        "detail": f"La fila {row_index} de la tabla excede max_tokens; se conserva completa.",
                    }
                )
                output.extend(
                    self._make_table_part(
                        document_id,
                        representation_type,
                        representation_sha256,
                        position + len(output),
                        block,
                        headers,
                        selected,
                        row_start,
                        row_index,
                    )
                )
                row_start, selected = row_index + 1, []
        if selected:
            output.extend(
                self._make_table_part(
                    document_id,
                    representation_type,
                    representation_sha256,
                    position + len(output),
                    block,
                    headers,
                    selected,
                    row_start,
                    row_start + len(selected) - 1,
                )
            )
        return output

    @staticmethod
    def _render_table(headers, rows, title=""):
        rendered = []
        if title:
            rendered.append(title)
            rendered.append("")
        if headers:
            rendered.append("| " + " | ".join(headers) + " |")
            rendered.append("| " + " | ".join("---" for _ in headers) + " |")
        rendered.extend("| " + " | ".join(row) + " |" for row in rows)
        return "\n".join(rendered)

    def _make_table_part(
        self,
        document_id,
        representation_type,
        representation_sha256,
        position,
        block,
        headers,
        rows,
        row_start,
        row_end,
    ):
        text = self._render_table(headers, rows, block.metadata.get("table_title", ""))
        part = DocumentBlock(
            "table",
            text,
            block.position,
            block.section_hierarchy,
            block.source_path,
            block.source_refs,
            block.page_start,
            block.page_end,
            block.group_key,
            {**block.metadata, "table_rows": rows, "row_range": [row_start, row_end]},
            block.occurrence_contexts,
        )
        return self._make_chunk(
            document_id,
            representation_type,
            representation_sha256,
            position,
            [part],
            self.config.fingerprint,
        )

    def _make_chunk(
        self,
        document_id,
        representation_type,
        representation_sha256,
        position,
        blocks,
        chunking_version,
    ):
        text = "\n\n".join(block.text for block in blocks).strip()
        first = blocks[0]
        refs = sorted({ref for block in blocks for ref in block.source_refs})
        locator = {"source_refs": refs, "group_key": first.group_key}
        if first.metadata.get("variant_reference") is not None:
            contexts = {
                _canonical(context): context
                for block in blocks
                for context in block.occurrence_contexts
            }
            locator.update(
                variant_reference=first.metadata["variant_reference"],
                variant_language=first.metadata.get("variant_language"),
                variant_occurrences=[contexts[key] for key in sorted(contexts)],
            )
        if first.metadata.get("table_ref"):
            locator.update(
                table_ref=first.metadata["table_ref"],
                row_range=first.metadata.get("row_range"),
            )
        windows = [
            block.metadata["token_window"]
            for block in blocks
            if "token_window" in block.metadata
        ]
        if windows:
            locator["token_windows"] = windows
        identity_locator = {
            key: value for key, value in locator.items() if key != "variant_occurrences"
        }
        identity_position = (
            position if not identity_locator.get("source_refs") else None
        )
        identity = [
            document_id,
            representation_type,
            representation_sha256,
            chunking_version,
            identity_locator,
            identity_position,
            text,
        ]
        chunk_id = _digest(identity)
        pages = [
            page
            for block in blocks
            for page in (block.page_start, block.page_end)
            if page is not None
        ]
        sections = first.section_hierarchy
        context_text = " > ".join(sections)
        return [
            Chunk(
                chunk_id,
                document_id,
                text,
                position,
                first.block_type,
                tuple(sections),
                locator,
                min(pages) if pages else None,
                max(pages) if pages else None,
                chunking_version,
                representation_type,
                representation_sha256,
                estimate_tokens(text),
                context_text,
            )
        ]

    @staticmethod
    def _deduplicate(chunks):
        output = {}
        for chunk in chunks:
            prior = output.get(chunk.chunk_id)
            if prior is None:
                output[chunk.chunk_id] = chunk
                continue
            prior_contexts = prior.locator.get("variant_occurrences", [])
            new_contexts = chunk.locator.get("variant_occurrences", [])
            merged = {_canonical(item): item for item in prior_contexts + new_contexts}
            output[chunk.chunk_id] = Chunk(
                prior.chunk_id,
                prior.indexed_document_id,
                prior.text,
                prior.position,
                prior.block_type,
                prior.section_hierarchy,
                {
                    **prior.locator,
                    "variant_occurrences": [merged[key] for key in sorted(merged)],
                }
                if merged
                else prior.locator,
                prior.page_start,
                prior.page_end,
                prior.chunking_version,
                prior.representation_type,
                prior.representation_sha256,
                prior.token_estimate,
                prior.context_text,
            )
        return list(output.values())
