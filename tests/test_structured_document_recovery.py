"""Recuperación verificable de texto cuando falla una representación estructurada."""

import hashlib
import json

import pytest

from public_grants.documents.chunking import (
    ChunkingConfig,
    StructuralChunker,
    StructuredDocumentReader,
)


@pytest.fixture
def document(tmp_path):
    primary = tmp_path / "layout.json"
    primary.write_text("JSON dañado", encoding="utf-8")
    fallback = tmp_path / "text.md"
    fallback.write_text(
        "# Anexo\n\n## Importes\n\n"
        "| Entidad | Importe |\n|---|---|\n| Municipio A | 100 EUR |\n"
        "| Municipio B | 250 EUR |\n| Municipio C | 500 EUR |\n\n"
        "- La memoria técnica es obligatoria.\n",
        encoding="utf-8",
    )
    fallback_hash = hashlib.sha256(fallback.read_bytes()).hexdigest()
    return {
        "path": primary.name,
        "representation_type": "docling_json",
        "representation_sha256": hashlib.sha256(primary.read_bytes()).hexdigest(),
        "alternate_representations_json": json.dumps([
            {"kind": "markdown", "path": fallback.name, "sha256": fallback_hash},
        ]),
    }, fallback_hash


def test_verified_markdown_recovers_table_rows_with_headers_and_section(tmp_path, document):
    metadata, fallback_hash = document
    read = StructuredDocumentReader(tmp_path).read(metadata)
    assert read.valid
    assert read.representation_type == "markdown"
    assert read.representation_sha256 == fallback_hash
    assert {item["code"] for item in read.limitations} >= {"markdown_fallback_used"}
    assert read.blocks[-1].block_type == "list"
    assert "memoria técnica" in read.blocks[-1].text

    chunker = StructuralChunker(ChunkingConfig(target_tokens=16, max_tokens=22, overlap_tokens=2))
    chunks, limitations = chunker.chunk(
        "synthetic-document", read.representation_type, read.representation_sha256, read.blocks,
    )
    table = [chunk for chunk in chunks if chunk.block_type == "table"]
    assert len(table) > 1
    assert not limitations
    assert all(chunk.section_hierarchy == ("Anexo", "Importes") for chunk in table)
    assert all("Entidad" in chunk.text and "Importe" in chunk.text for chunk in table)
    for row in ("Municipio A", "Municipio B", "Municipio C"):
        assert sum(row in chunk.text for chunk in table) == 1
    assert all(chunk.representation_sha256 == fallback_hash for chunk in chunks)


@pytest.mark.parametrize("reason", ["hash", "outside"])
def test_failed_primary_does_not_index_unverified_markdown(tmp_path, document, reason):
    metadata, fallback_hash = document
    original = tmp_path / "text.md"
    if reason == "hash":
        original.write_text("Importe alterado", encoding="utf-8")
    else:
        storage = tmp_path / "storage"
        storage.mkdir()
        (storage / metadata["path"]).write_text("JSON dañado", encoding="utf-8")
        metadata["alternate_representations_json"] = json.dumps([
            {"kind": "markdown", "path": "../text.md", "sha256": fallback_hash},
        ])
        tmp_path = storage

    read = StructuredDocumentReader(tmp_path).read(metadata)

    assert not read.valid
    assert read.blocks == []
    assert "markdown_fallback_used" not in {item["code"] for item in read.limitations}
    assert read.representation_sha256 == metadata["representation_sha256"]
