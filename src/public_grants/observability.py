"""Métricas ligeras del proceso para localizar picos de memoria."""

from __future__ import annotations

import logging
import resource
from pathlib import Path

logger = logging.getLogger(__name__)


def rss_snapshot():
    values = {}
    status = Path("/proc/self/status")
    if status.is_file():
        for line in status.read_text(encoding="ascii", errors="ignore").splitlines():
            if line.startswith(("VmRSS:", "VmHWM:")):
                key, raw, *_ = line.split()
                values[key.rstrip(":").lower() + "_bytes"] = int(raw) * 1024
    if "vmhwm_bytes" not in values:
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        values["vmhwm_bytes"] = int(peak * (1024 if peak < 10**9 else 1))
    values.setdefault("vmrss_bytes", None)
    return values


def log_rss(stage, **details):
    snapshot = rss_snapshot()
    fields = " ".join(
        f"{key}={value}" for key, value in sorted({**snapshot, **details}.items())
    )
    logger.info("process_memory stage=%s %s", stage, fields)
    return snapshot
