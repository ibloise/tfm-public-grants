"""Identidades persistidas a partir de JSON canónico."""

import json
import uuid
from hashlib import sha256

from .config import ProcessingConfig


def _json(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
    )


def _hash(value):
    return sha256(_json(value).encode()).hexdigest()


def _id(*parts):
    return str(
        uuid.uuid5(uuid.NAMESPACE_URL, "public-grants:" + ":".join(map(str, parts)))
    )


def processing_fingerprint(config: ProcessingConfig) -> str:
    return _hash(
        {
            **config.options,
            "processor": config.processor,
            "version": config.version,
        }
    )
