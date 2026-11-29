"""Servicios de aplicación usados tanto por la CLI como por futuras interfaces."""
from datetime import datetime, timezone
import json
import uuid

from .bdns_acquisition import BDNSAcquirer
from .corpus import CorpusIndex


class AcquisitionService:
    def __init__(self, clients, directory):
        self.clients, self.directory = clients, directory
        self.index = CorpusIndex(directory)

    def acquire_plan(self, plan, *, resume=True):
        if plan.source != 'bdns':
            raise NotImplementedError('Adquisición SEDIA pendiente de integración con el almacén común')
        run_id = str(uuid.uuid4())
        started = datetime.now(timezone.utc).isoformat()
        plan_json = json.dumps(plan.to_dict(), ensure_ascii=False, sort_keys=True)
        resumed = False
        with self.index.connect() as db:
            if resume:
                prior = db.execute('''SELECT id FROM runs WHERE source=? AND status='partial'
                    AND plan_json=? ORDER BY started_at DESC LIMIT 1''', (plan.source, plan_json)).fetchone()
                if prior:
                    run_id, resumed = prior['id'], True
                    db.execute('UPDATE runs SET status=? WHERE id=?', ('running', run_id))
            if not resumed:
                db.execute('INSERT INTO runs VALUES (?,?,?,?,?)',
                           (run_id, plan.source, started, 'running', plan_json))
        results = []
        acquirer = BDNSAcquirer(self.clients['bdns'], directory=self.directory)
        for selected in plan.selected:
            source_id = selected['source_id']
            try:
                manifest = acquirer.acquire(source_id)
                self.index.record_capture('bdns', source_id, manifest['capture_id'], manifest['captured_at'],
                                          json.loads((self.index.root / manifest['detail_path']).read_text(encoding='utf-8')),
                                          'partial' if (manifest['coverage']['failed'] or manifest['coverage']['skipped']
                                                        or manifest['coverage']['unresolved_resources'])
                                          else 'completed_technically')
                for item in manifest['documents']:
                    doc = item['document']
                    self.index.record_document('bdns', source_id, manifest['capture_id'], doc.get('id', 'unknown'),
                                               'convocatoria_documento', doc,
                                               {'sha256': item['sha256'], 'size_bytes': item['size_bytes']} if item.get('sha256') else None,
                                               item['status'])
                results.append(manifest)
            except Exception as exc:
                results.append({'number': source_id, 'status': 'failed', 'error': f'{type(exc).__name__}: {exc}'})
        state = 'partial' if any(item.get('status') == 'failed' or item.get('coverage', {}).get('failed')
                                  or item.get('coverage', {}).get('skipped')
                                  or item.get('coverage', {}).get('unresolved_resources') for item in results) else 'completed_technically'
        with self.index.connect() as db:
            db.execute('UPDATE runs SET status=? WHERE id=?', (state, run_id))
        return {'run_id': run_id, 'status': state, 'resumed': resumed, 'results': results}
