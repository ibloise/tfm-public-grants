#!/usr/bin/env python3
"""Crea una vista XLSX filtrada de la muestra experimental congelada."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.worksheet.datavalidation import DataValidation


def build(source_xlsx: Path, sample_jsonl: Path, evidence_jsonl: Path, output: Path) -> dict:
    sample = [json.loads(line) for line in sample_jsonl.read_text(encoding='utf-8').splitlines() if line]
    primary = [row for row in sample if row.get('sample_role') == 'primary']
    selected_calls = {row['call_id'] for row in primary}
    human = [row for row in primary if row.get('subsamples', {}).get('human_review')]
    evidence = [json.loads(line) for line in evidence_jsonl.read_text(encoding='utf-8').splitlines() if line]
    evidence_by_id = {row['evidence_id']: row for row in evidence}
    workbook = load_workbook(source_xlsx)

    # Keep only selected calls on the high-volume data sheets; mapping and instructions remain intact.
    for sheet_name, call_column in (('Anotaciones', 2), ('Evidencias', 3), ('Incidencias', 1)):
        sheet = workbook[sheet_name]
        for row_idx in range(sheet.max_row, 1, -1):
            value = sheet.cell(row_idx, call_column).value
            if str(value) not in selected_calls:
                sheet.delete_rows(row_idx, 1)
        sheet.auto_filter.ref = sheet.dimensions
        sheet.freeze_panes = 'A2'

    summary = workbook['Resumen']
    for row_idx in range(summary.max_row, 1, -1):
        summary.delete_rows(row_idx, 1)
    summary.append(('Convocatorias incluidas', len(selected_calls)))
    summary.append(('Pares convocatoria-campo', len(primary)))
    summary.append(('Anotaciones en submuestra de revisión', len(human)))
    summary.append(('Evidencias relacionadas', sum(len(row.get('evidence_ids', [])) for row in primary)))
    summary.append(('Muestra congelada', str(sample_jsonl.name)))

    title = 'Revisión LITE (40)'
    if title in workbook.sheetnames:
        del workbook[title]
    sheet = workbook.create_sheet(title)
    headers = ['Sample ID', 'ID anotación', 'ID convocatoria', 'Título', 'Campo',
        'Estado original Astra', 'Valor original Astra', 'ID evidencias',
        'Documento con hash disponible', 'Correspondencia literal/chunk',
        'Revisión de documentación', 'Decisión humana', 'Estado validado',
        'Valor validado', 'Observaciones']
    sheet.append(headers)
    for row in human:
        ev_rows = [evidence_by_id.get(identifier, {}) for identifier in row.get('evidence_ids', [])]
        doc_available = any(e.get('document_available_by_hash') for e in ev_rows)
        mapping_types = sorted({e.get('match_type', 'unknown') for e in ev_rows})
        sheet.append([row['sample_id'], row['annotation_id'], row['call_id'], row.get('title'),
            row['field_id'], row.get('original_status'), row.get('original_value'),
            ', '.join(row.get('evidence_ids', [])), doc_available,
            ', '.join(mapping_types), 'Disponible' if doc_available else 'No confirmado',
            'Pendiente', None, None, None])
    decision = DataValidation(type='list', formula1='"Pendiente,Confirmado,Corregido,Ambiguo,Evidencia insuficiente,No evaluable,Excluido"')
    sheet.add_data_validation(decision)
    decision.add(f'L2:L{max(2, sheet.max_row)}')
    semantic = DataValidation(type='list', formula1='"extracted,ambiguous,conflicting,not_found,not_stated,not_applicable,insufficient_evidence,not_evaluated"', allow_blank=True)
    sheet.add_data_validation(semantic)
    semantic.add(f'M2:M{max(2, sheet.max_row)}')
    for cell in sheet[1]:
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = PatternFill('solid', fgColor='1F4E78')
        cell.alignment = Alignment(wrap_text=True, vertical='center')
    editable_fill = PatternFill('solid', fgColor='E2F0D9')
    for row_idx in range(2, sheet.max_row + 1):
        for col_idx in range(12, 16):
            sheet.cell(row_idx, col_idx).fill = editable_fill
        for cell in sheet[row_idx]:
            cell.alignment = Alignment(wrap_text=True, vertical='top')
    for col, width in {'A':24,'B':22,'C':42,'D':54,'E':30,'F':24,'G':60,'H':28,
        'I':24,'J':36,'K':24,'L':28,'M':24,'N':50,'O':50}.items():
        sheet.column_dimensions[col].width = width
    sheet.freeze_panes = 'A2'
    sheet.auto_filter.ref = sheet.dimensions
    sheet.row_dimensions[1].height = 42
    sheet.sheet_view.showGridLines = False
    output.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(output)
    return {'selected_calls': len(selected_calls), 'primary_pairs': len(primary),
        'human_review_rows': len(human), 'document_available_rows': sum(
            1 for row in human if any(evidence_by_id.get(eid, {}).get('document_available_by_hash')
                                      for eid in row.get('evidence_ids', [])))}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=Path('reports/exp-001-lite/prep-refresh/manual_review.xlsx'))
    parser.add_argument('--sample', type=Path, default=Path('reports/exp-001-lite/sample.jsonl'))
    parser.add_argument('--evidence', type=Path, default=Path('reports/exp-001-lite/prep-refresh/evidence_mapping.jsonl'))
    parser.add_argument('--output', type=Path, default=Path('reports/exp-001-lite/manual_review.xlsx'))
    args = parser.parse_args(argv)
    print(json.dumps(build(args.source, args.sample, args.evidence, args.output), ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
