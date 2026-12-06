"""Lectura tolerante de los contratos históricos EXP-001 a EXP-005."""
from __future__ import annotations
import csv, json
from pathlib import Path
import zipfile

class ExperimentalArtifacts:
    def __init__(self, root): self.root = Path(root).resolve()
    def _path(self, exp, name): return self.root / f'exp-{exp:03d}-lite' / name
    @staticmethod
    def _json(path):
        try: return json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError): return None
    @staticmethod
    def _jsonl(path):
        rows=[]
        try:
            for line in path.read_text(encoding='utf-8').splitlines():
                if line.strip():
                    try: rows.append(json.loads(line))
                    except ValueError: continue
        except OSError: pass
        return rows
    def available(self):
        return {f'EXP-{n:03d}': self._path(n,'manifest.json').is_file() for n in range(1,6)}
    def summary(self):
        out={}
        for n in range(1,6):
            folder=self._path(n,'')
            if not folder.is_dir(): continue
            out[n]={'manifest':self._json(folder/'manifest-derived-v2.json') or self._json(folder/'manifest.json'),
                    'metrics':list(csv.DictReader((folder/'metrics.csv').open(encoding='utf-8'))) if (folder/'metrics.csv').is_file() else [],
                    'folder':folder}
        return out
    def candidates(self):
        data=self._json(self._path(5,'manifest-derived-v2.json')) or self._json(self._path(5,'manifest.json')) or {}
        return data.get('candidates',[]), data.get('cases',[])
    def load_case_bundle(self, candidate):
        rel=(candidate.get('case') or {}).get('bundle_path')
        if not rel: return None
        path=self.resolve_artifact(rel)
        if not path: return None
        return self._json(path)
    def resolve_artifact(self, rel):
        path=Path(rel)
        if path.parts and path.parts[0]==self.root.name: path=Path(*path.parts[1:])
        root=self.root
        resolved=(root/path).resolve()
        return resolved if resolved.is_relative_to(root) and resolved.is_file() else None
    def attempt(self, candidate, extractor=None):
        prov=candidate.get('provenance',[])
        if extractor: prov=[p for p in prov if p.get('extractor')==extractor]
        attempts=[]
        for p in prov:
            path=self.resolve_artifact(str(p.get('source_artifact','')))
            if path: attempts.append({'provenance':p,'artifact':self._json(path)})
        return attempts
    def extractions(self, candidate, extractor):
        sample_id=(candidate.get('case') or {}).get('sample_id')
        if not sample_id: return []
        folder=self._path(4,f'runs/{extractor}/{sample_id}')
        return [{'path':str(path.relative_to(self.root.parent)),'artifact':self._json(path)}
                for path in sorted(folder.glob('attempt-*.json'))] if folder.is_dir() else []
    def verifications(self, candidate):
        candidate_id=candidate.get('candidate_id')
        if not candidate_id: return []
        found=[]
        run_root=self._path(5,'runs')
        if run_root.is_dir():
            for path in run_root.glob(f'*/{candidate_id}/attempt-*.json'):
                row=self._json(path)
                if row: found.append(row)
        archive=self._path(5,'EXP-005-LITE-diagnostics.zip')
        if archive.is_file():
            try:
                with zipfile.ZipFile(archive) as zf:
                    for name in zf.namelist():
                        if not name.startswith('runs/') or f'/{candidate_id}/attempt-' not in name or not name.endswith('.json'):
                            continue
                        try: found.append(json.loads(zf.read(name)))
                        except (ValueError,KeyError): continue
            except (OSError,zipfile.BadZipFile): pass
        unique={str((r.get('verifier'),r.get('attempt'),r.get('execution_fingerprint'))):r for r in found}
        return sorted(unique.values(),key=lambda r:(str(r.get('verifier')),int(r.get('attempt') or 0)))
