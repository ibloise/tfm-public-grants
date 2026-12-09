"""Serialización JSON sin transformar los campos originales."""

import json


def dumps(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def loads(value):
    return json.loads(value)
