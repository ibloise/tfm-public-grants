import json
import sys
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from corpus_fixture import build
from public_grants.documents.chunking import StructuredDocumentReader
from public_grants.documents.docling import DoclingProcessor
from public_grants.persistence.identity import processing_fingerprint
from public_grants.persistence.models import (
    Chunk,
    ChunkOccurrence,
    DocumentObject,
    DocumentReference,
    DocumentRepresentation,
    Grant,
    GrantCapture,
    ProcessingTask,
    Source,
)


def _docling_json(page_number, batch_number):
    docling_core = pytest.importorskip("docling_core.types.doc")
    from docling_core.types.doc.common.reference import ProvenanceItem
    from docling_core.types.doc.labels import DocItemLabel

    document = docling_core.DoclingDocument(name=f"batch-{batch_number}")
    document.add_page(
        page_no=page_number,
        size=docling_core.Size(width=100, height=100),
    )
    provenance = ProvenanceItem(
        page_no=page_number,
        bbox=docling_core.BoundingBox(l=0, t=0, r=100, b=20),
        charspan=(0, 20),
    )
    heading = document.add_heading(
        text=f"Sección {batch_number}", level=1, prov=provenance
    )
    document.add_text(
        label=DocItemLabel.TEXT,
        text=f"Contenido de página {page_number}",
        prov=provenance,
        parent=heading,
    )
    document.add_table(
        data=docling_core.TableData(
            table_cells=[
                docling_core.TableCell(
                    start_row_offset_idx=0,
                    end_row_offset_idx=1,
                    start_col_offset_idx=0,
                    end_col_offset_idx=1,
                    text=f"Dato {page_number}",
                )
            ],
            num_rows=1,
            num_cols=1,
        ),
        prov=provenance,
        parent=heading,
    )
    return document.export_to_dict()


class BatchedProcessor:
    def __init__(self, total_pages=101, fail_once_at=None):
        self.total_pages = total_pages
        self.fail_once_at = fail_once_at
        self.calls = []
        self.failed = False

    def page_count(self, path):
        return self.total_pages

    def process(self, path):
        return {
            "document_json": {"text": "Documento pequeño"},
            "markdown": "Documento pequeño",
            "language": None,
        }

    def process_pages(
        self,
        path,
        *,
        page_start,
        page_end,
        batch_number,
        total_batches,
        total_pages,
    ):
        self.calls.append((page_start, page_end))
        if self.fail_once_at == page_start and not self.failed:
            self.failed = True
            raise RuntimeError("fallo sintético en lote")
        return {
            "document_json": _docling_json(page_start, batch_number),
            "markdown": f"## Página {page_start}\n\nContenido",
            "language": None,
        }


def _seed_pdf(pipe, tmp_path):
    content = b"%PDF-1.7\nSynthetic PDF for bounded conversion."
    stored_path, digest = pipe.storage.put(content, suffix=".pdf")
    grant_id = str(uuid.uuid4())
    with pipe.sessions.begin() as session:
        session.add(Source(id="bdns", name="BDNS", enabled=True, metadata_json={}))
        session.flush()
        session.add(
            Grant(
                id=grant_id,
                source_id="bdns",
                official_id="BATCH-1",
                source_metadata={},
            )
        )
        session.flush()
        capture = GrantCapture(
            id=str(uuid.uuid4()),
            grant_id=grant_id,
            version=1,
            technical_status="acquired",
            document_coverage="unknown",
            regulatory_coverage="unknown",
            raw_payload={},
        )
        session.add(capture)
        session.flush()
        object_id = str(uuid.uuid4())
        session.add(
            DocumentObject(
                id=object_id,
                sha256=digest,
                size_bytes=len(content),
                original_path=stored_path.relative_to(pipe.storage.root).as_posix(),
            )
        )
        session.add(
            DocumentReference(
                id=str(uuid.uuid4()),
                grant_id=grant_id,
                capture_id=capture.id,
                object_id=object_id,
                label="Long report.pdf",
                role="official_document",
                metadata_json={},
            )
        )
    return grant_id, object_id


class _InputFormat:
    PDF = "pdf"
    DOCX = "docx"


class _PdfOptions:
    def __init__(self):
        self.do_ocr = True
        self.accelerator_options = SimpleNamespace(device="auto")


class _PdfOption:
    def __init__(self, *, pipeline_options):
        self.pipeline_options = pipeline_options


class _WordOption:
    pass


class _Document:
    def export_to_dict(self):
        return {"text": "rango"}

    def export_to_markdown(self):
        return "rango"


def test_docling_processor_uses_native_inclusive_page_range(tmp_path):
    pipe, engine = build(tmp_path)
    calls = []

    class Converter:
        def __init__(self, **kwargs):
            pass

        def convert(self, path, *, page_range=(1, 999)):
            calls.append((path, page_range))
            return SimpleNamespace(document=_Document())

    processor = DoclingProcessor(
        pipe.config,
        bindings_factory=lambda: (
            _InputFormat,
            _PdfOptions,
            Converter,
            _PdfOption,
            _WordOption,
        ),
        device_resolver=lambda requested: "cuda:0",
    )
    result = processor.process_pages(
        tmp_path / "document.pdf",
        page_start=51,
        page_end=100,
        batch_number=2,
        total_batches=3,
        total_pages=101,
    )
    assert calls == [(str(tmp_path / "document.pdf"), (51, 100))]
    assert result["page_start"] == 51 and result["page_end"] == 100
    processor.close()
    engine.dispose()


def test_docling_page_count_uses_pypdfium_and_closes_document(monkeypatch, tmp_path):
    pipe, engine = build(tmp_path)

    class PdfDocument:
        closed = False

        def __len__(self):
            return 485

        def close(self):
            self.closed = True

    pdf_document = PdfDocument()
    monkeypatch.setitem(
        sys.modules,
        "pypdfium2",
        SimpleNamespace(PdfDocument=lambda path: pdf_document),
    )
    processor = DoclingProcessor(pipe.config)
    assert processor.page_count(tmp_path / "document.pdf") == 485
    assert pdf_document.closed
    engine.dispose()


def test_small_pdf_keeps_single_conversion_path(tmp_path):
    pipe, engine = build(tmp_path)
    grant_id, _ = _seed_pdf(pipe, tmp_path)
    processor = BatchedProcessor(total_pages=49)
    pipe.processor = processor
    result = pipe.process(grant_ids=[grant_id])
    assert result["processed"] == 1
    assert processor.calls == []
    with pipe.sessions() as session:
        representation = session.scalar(select(DocumentRepresentation))
        assert representation.kind == "docling_json"
    engine.dispose()


def test_long_pdf_resumes_completed_ranges_and_publishes_only_after_success(tmp_path):
    pipe, engine = build(tmp_path)
    grant_id, object_id = _seed_pdf(pipe, tmp_path)
    processor = BatchedProcessor(fail_once_at=51)
    pipe.processor = processor
    first_events = []
    first = pipe.process(grant_ids=[grant_id], progress=first_events.append)
    assert first["status"] == "partial" and first["failed"] == 1
    assert processor.calls == [(1, 50), (51, 100)]
    with pipe.sessions() as session:
        assert not list(
            session.scalars(
                select(DocumentRepresentation).where(
                    DocumentRepresentation.object_id == object_id
                )
            )
        )
        task = session.scalar(
            select(ProcessingTask).where(ProcessingTask.object_id == object_id)
        )
        assert task.status == "failed"
        assert task.config["failed_batch"]["page_start"] == 51
        assert task.config["batches"][0]["page_end"] == 50

    resumed_events = []
    resumed = pipe.process(grant_ids=[grant_id], progress=resumed_events.append)
    assert resumed["status"] == "complete" and resumed["processed"] == 1
    assert processor.calls == [(1, 50), (51, 100), (51, 100), (101, 101)]
    assert any(event["status"] == "page_batch_reused" for event in resumed_events)
    assert all(
        "vmrss_bytes" in event for event in resumed_events if "batch_number" in event
    )
    with pipe.sessions() as session:
        representations = list(
            session.scalars(
                select(DocumentRepresentation).where(
                    DocumentRepresentation.object_id == object_id
                )
            )
        )
        task = session.scalar(
            select(ProcessingTask).where(ProcessingTask.object_id == object_id)
        )
        index_rep = next(rep for rep in representations if rep.kind == "docling_json")
        manifest = json.loads(pipe.storage.resolve_path(index_rep.path).read_text())
        assert manifest["page_count"] == 101
        assert manifest["page_batch_size"] == 50
        assert (
            manifest["source_sha256"] == session.get(DocumentObject, object_id).sha256
        )
        assert task.status == "complete"

    reader = StructuredDocumentReader(pipe.storage.root)
    blocks = reader._docling_blocks(manifest)
    assert [block.page_start for block in blocks] == [1, 1, 51, 51, 101, 101]
    assert len({block.source_path for block in blocks}) == 6
    assert all(
        "Discontinuidad estructural" in block.section_hierarchy[0] for block in blocks
    )
    assert [block.block_type for block in blocks].count("table") == 3
    assert all(
        f"Sección {batch}" in blocks[2 * (batch - 1)].section_hierarchy
        for batch in (1, 2, 3)
    )

    calls_before_reuse = list(processor.calls)
    reused = pipe.process(grant_ids=[grant_id])
    assert reused["reused"] == 1
    assert processor.calls == calls_before_reuse
    engine.dispose()


def test_chunk_reads_batched_artifacts_from_storage_root_outside_working_directory(
    tmp_path, monkeypatch
):
    pipe, engine = build(tmp_path)
    grant_id, _ = _seed_pdf(pipe, tmp_path)
    pipe.processor = BatchedProcessor(total_pages=101)
    assert pipe.process(grant_ids=[grant_id])["status"] == "complete"

    unrelated_working_directory = tmp_path / "unrelated"
    unrelated_working_directory.mkdir()
    monkeypatch.chdir(unrelated_working_directory)

    result = pipe.chunk(grant_ids=[grant_id])

    assert result["chunks_created"] > 0
    assert result["occurrences_created"] > 0
    with pipe.sessions() as session:
        chunks = list(session.scalars(select(Chunk).order_by(Chunk.page_start)))
        chunk_ids = [chunk.id for chunk in chunks]
        occurrences = list(
            session.scalars(
                select(ChunkOccurrence).where(ChunkOccurrence.chunk_id.in_(chunk_ids))
            )
        )
    assert {chunk.page_start for chunk in chunks} == {1, 51, 101}
    assert all(chunk.page_end == chunk.page_start for chunk in chunks)
    assert all(
        any(
            reference.startswith("page-batch[")
            for reference in chunk.locator["source_refs"]
        )
        for chunk in chunks
    )
    assert occurrences
    engine.dispose()


def test_batch_size_is_operational_and_does_not_change_representation_fingerprint(
    tmp_path,
):
    pipe, engine = build(tmp_path)
    fingerprint = processing_fingerprint(pipe.config.processing)
    pipe.config.processing.page_batch_size = 100
    assert processing_fingerprint(pipe.config.processing) == fingerprint
    engine.dispose()
