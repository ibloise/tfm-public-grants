"""Resolución segura de representaciones bajo las raíces configuradas."""
from pathlib import Path

class DocumentAccess:
    def __init__(self, roots): self.roots=tuple(Path(p).resolve() for p in roots)
    def resolve(self, value):
        path=Path(value)
        for root in self.roots:
            candidate=(path if path.is_absolute() else root/path).resolve()
            if candidate.is_relative_to(root) and candidate.is_file(): return candidate
        return None
    def read_text(self, value, limit=2_000_000):
        path=self.resolve(value)
        if not path: return None
        return path.read_text(encoding='utf-8',errors='replace')[:limit]
