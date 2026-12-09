"""Estimación determinista de tokens para presupuestos de contexto."""

import math


class TokenEstimator:
    """Estimador reproducible orientativo: ceil(bytes UTF-8 / 4). No sustituye tokenizer LLM."""

    version = "utf8-bytes-div-4-v1"

    def count(self, text: str) -> int:
        return math.ceil(len(text.encode("utf-8")) / 4)
