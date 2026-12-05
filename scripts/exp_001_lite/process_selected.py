#!/usr/bin/env python3
"""Procesa solo las convocatorias congeladas, de forma secuencial y reanudable."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

from public_grants.corpus import CorpusIndex
from public_grants.processing import DocumentProcessingService

VERSION = 'exp-001-lite-document-processing-v1'


def atomic_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)+'\n', encoding='utf-8')
    os.replace(temporary, path)


def manifest_path(root: Path, call_id: str, capture_id: str) -> Path:
    safe = ''.join(ch if ch.isalnum() or ch in '_.-' else '_' for ch in call_id).strip('._') or 'call'
    return root / 'derived' / 'calls' / 'sedia' / safe / capture_id / 'manifest.json'


def worker(root: Path, call_id: str, capture_id: str) -> dict:
    result = DocumentProcessingService(root).process_call('sedia', call_id, capture_id=capture_id)
    return {'call_id': call_id, 'capture_id': capture_id, 'status': result['status'],
        'manifest_path': result.get('manifest_path'),
        'document_count': len(result.get('documents', [])),
        'document_statuses': dict(Counter(item.get('processing_status') for item in result.get('documents', []))),
        'documents': [{'document_id': item.get('document_id'), 'sha256': item.get('sha256'),
            'processing_status': item.get('processing_status'), 'error': item.get('error'),
            'representations': item.get('representations', [])} for item in result.get('documents', [])]}


def _kill_process(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        process.kill()
    process.wait()


def _gpu_snapshot():
    try:
        completed = subprocess.run(['nvidia-smi', '--query-gpu=name,memory.used,memory.total,utilization.gpu',
            '--format=csv,noheader,nounits'], capture_output=True, text=True, timeout=5, check=True)
        fields = [value.strip() for value in completed.stdout.strip().split(',')]
        return {'name': fields[0], 'memory_used_mib': int(fields[1]),
            'memory_total_mib': int(fields[2]), 'utilization_percent': int(fields[3])}
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def process_selected(root: Path, config_path: Path, output: Path, *, timeout: int = 1800) -> dict:
    root = root.resolve(); config_path = config_path.resolve(); output = output.resolve()
    config = json.loads(config_path.read_text(encoding='utf-8'))
    sample_hash = hashlib.sha256((output / 'sample.jsonl').read_bytes()).hexdigest()
    import_manifest = json.loads((root / 'import-manifest.json').read_text(encoding='utf-8'))
    ids = list(config['selection']['selected_primary_calls'])
    state_path = output / 'processing-progress.json'
    old = json.loads(state_path.read_text(encoding='utf-8')) if state_path.exists() else {}
    if old and (old.get('selection_sha256') != sample_hash or
                old.get('corpus_fingerprint') != import_manifest['source_snapshot_fingerprint']):
        raise ValueError('El checkpoint pertenece a otra muestra/corpus; no se mezcla.')
    results = old.get('results', {})
    script = Path(__file__).resolve()
    for position, call_id in enumerate(ids, 1):
        capture_id = import_manifest['capture_ids'][call_id]
        derived_manifest = manifest_path(root, call_id, capture_id)
        previous = results.get(call_id, {})
        if derived_manifest.is_file():
            try:
                durable = json.loads(derived_manifest.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                durable = {}
        else:
            durable = {}
        if durable.get('status') == 'completed':
            results[call_id] = {**previous, 'status': 'completed', 'error': None,
                'manifest_path': str(derived_manifest.relative_to(root)),
                'document_count': len(durable.get('documents', [])),
                'document_statuses': dict(Counter(item.get('processing_status')
                    for item in durable.get('documents', [])))}
            atomic_json(state_path, {'schema_version': 'exp-001-lite-processing-progress-v1',
                'script_version': VERSION, 'selection_sha256': sample_hash,
                'corpus_fingerprint': import_manifest['source_snapshot_fingerprint'],
                'selected_call_count': len(ids),
                'completed_calls': sum(x.get('status') == 'completed' for x in results.values()),
                'updated_at_epoch': int(time.time()), 'results': results})
            print(f'[{position}/{len(ids)}] {call_id}: ya completada; omitida', flush=True)
            continue
        started = time.perf_counter()
        gpu_before = _gpu_snapshot()
        gpu_samples = []
        monitor_stop = threading.Event()
        def monitor_gpu():
            while not monitor_stop.is_set():
                snapshot = _gpu_snapshot()
                if snapshot:
                    gpu_samples.append(snapshot)
                monitor_stop.wait(1.0)
        monitor = threading.Thread(target=monitor_gpu, daemon=True)
        monitor.start()
        command = [sys.executable, str(script), '--corpus', str(root),
            '--_worker_call', call_id, '--_worker_capture', capture_id]
        env = dict(os.environ)
        env['PYTHONPATH'] = str(script.parents[2] / 'src') + os.pathsep + str(script.parents[2]) + os.pathsep + env.get('PYTHONPATH', '')
        process = subprocess.Popen(command, cwd=script.parents[2], env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        try:
            stdout, stderr = process.communicate(timeout=timeout)
            if process.returncode == 0:
                try:
                    result = None
                    for line in reversed(stdout.splitlines()):
                        try:
                            result = json.loads(line)
                            if isinstance(result, dict) and 'call_id' in result:
                                break
                        except ValueError:
                            continue
                    if not result or 'call_id' not in result:
                        raise ValueError('worker stdout did not contain a result object')
                    result.update(status=result.get('status', 'failed'), error=None)
                except ValueError:
                    durable = {}
                    if derived_manifest.is_file():
                        try: durable = json.loads(derived_manifest.read_text(encoding='utf-8'))
                        except (OSError, ValueError): pass
                    if durable.get('status') in {'completed', 'partial'}:
                        result = {'call_id': call_id, 'capture_id': capture_id,
                            'status': durable['status'], 'manifest_path': str(derived_manifest.relative_to(root)),
                            'document_count': len(durable.get('documents', [])),
                            'document_statuses': dict(Counter(item.get('processing_status')
                                for item in durable.get('documents', []))), 'error': None,
                            'worker_stdout_tail': stdout[-2000:]}
                    else:
                        result = {'status': 'failed', 'error': 'worker_invalid_json',
                            'stderr_tail': stderr[-2000:], 'stdout_tail': stdout[-2000:]}
            else:
                result = {'status': 'failed', 'error': f'worker_exit_{process.returncode}',
                    'stderr_tail': stderr[-2000:]}
        except subprocess.TimeoutExpired:
            _kill_process(process)
            result = {'status': 'failed', 'error': f'timeout_after_{timeout}_seconds'}
        monitor_stop.set(); monitor.join(timeout=6)
        gpu_after = _gpu_snapshot()
        result['gpu_runtime'] = {'before': gpu_before, 'after': gpu_after,
            'samples': len(gpu_samples),
            'peak_memory_used_mib': max((x['memory_used_mib'] for x in gpu_samples), default=None),
            'peak_utilization_percent': max((x['utilization_percent'] for x in gpu_samples), default=None)}
        result['elapsed_ms'] = round((time.perf_counter() - started) * 1000, 3)
        results[call_id] = result
        checkpoint = {'schema_version': 'exp-001-lite-processing-progress-v1',
            'script_version': VERSION, 'selection_sha256': sample_hash,
            'corpus_fingerprint': import_manifest['source_snapshot_fingerprint'],
            'selected_call_count': len(ids), 'completed_calls': sum(x.get('status') == 'completed' for x in results.values()),
            'updated_at_epoch': int(time.time()), 'results': results}
        atomic_json(state_path, checkpoint)
        print(f'[{position}/{len(ids)}] {call_id}: {result.get("status")} ({result.get("error") or "ok"})', flush=True)
    summary = {'schema_version': 'exp-001-lite-processing-metrics-v1',
        'script_version': VERSION, 'selected_call_count': len(ids),
        'completed_call_count': sum(r.get('status') == 'completed' for r in results.values()),
        'call_status_distribution': dict(Counter(r.get('status') for r in results.values())),
        'document_processing_status_distribution': dict(Counter(
            status for r in results.values() for status, n in r.get('document_statuses', {}).items()
            for _ in range(n))),
        'call_errors': {call: r.get('error') for call, r in results.items() if r.get('error')},
        'results': results}
    atomic_json(output / 'processing_metrics.json', summary)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--corpus', type=Path, default=Path('corpus_exp001'))
    parser.add_argument('--config', type=Path, default=Path('reports/exp-001-lite/experiment_config.json'))
    parser.add_argument('--output', type=Path, default=Path('reports/exp-001-lite'))
    parser.add_argument('--timeout-per-call', type=int, default=1800)
    parser.add_argument('--_worker_call', help=argparse.SUPPRESS)
    parser.add_argument('--_worker_capture', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args._worker_call:
        print(json.dumps(worker(args.corpus.resolve(), args._worker_call,
            args._worker_capture), ensure_ascii=False))
        return 0
    result = process_selected(args.corpus, args.config, args.output, timeout=args.timeout_per_call)
    print(json.dumps({key: value for key, value in result.items() if key != 'results'}, ensure_ascii=False, indent=2))
    return 0 if not result['call_errors'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
