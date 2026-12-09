"""Almacén físico de originales y derivados direccionado por SHA-256."""

import hashlib
import os
import shutil
import tempfile
from hashlib import sha256
from pathlib import Path


class DocumentStorage:
    def __init__(self, root):
        self.root = Path(root)
        self.originals = self.root / "originals"
        self.derived = self.root / "derived"

    def initialize(self):
        self.originals.mkdir(parents=True, exist_ok=True)
        self.derived.mkdir(parents=True, exist_ok=True)

    def resolve_path(self, path):
        """Resuelve una ruta registrada relativa a la raíz del almacén.

        Las rutas absolutas se conservan; las relativas siempre son relativas
        a ``root`` y nunca deben llegar ya prefijadas por esa raíz.
        """
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = self.root / candidate
        return candidate.resolve()

    def put(self, content: bytes, *, derived=False, suffix=""):
        digest = sha256(content).hexdigest()
        base = self.derived if derived else self.originals
        directory = base / digest[:2]
        directory.mkdir(parents=True, exist_ok=True)
        if not derived:
            existing = next(directory.glob(digest + "*"), None)
            if existing is not None:
                return existing, digest
        target = directory / (digest + suffix)
        if not target.exists():
            fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".pending-")
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                try:
                    os.link(tmp, target)
                except FileExistsError:
                    pass
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
        return target, digest

    def put_file(self, source, *, derived=False, suffix=""):
        """Persiste un archivo sin cargar todo su contenido en memoria."""
        source = Path(source)
        digest_builder = hashlib.sha256()
        with source.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest_builder.update(block)
        digest = digest_builder.hexdigest()
        base = self.derived if derived else self.originals
        directory = base / digest[:2]
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / (digest + suffix)
        if not target.exists():
            fd, temporary = tempfile.mkstemp(dir=target.parent, prefix=".pending-")
            try:
                with os.fdopen(fd, "wb") as destination, source.open("rb") as stream:
                    shutil.copyfileobj(stream, destination, length=1024 * 1024)
                    destination.flush()
                    os.fsync(destination.fileno())
                try:
                    os.link(temporary, target)
                except FileExistsError:
                    pass
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        return target, digest

    def verify_path(self, path, digest, size_bytes):
        """Verifica una ruta registrada relativa a root o una ruta absoluta."""
        candidate = self.resolve_path(path)
        try:
            if candidate.stat().st_size != size_bytes:
                return False
            actual = hashlib.sha256(candidate.read_bytes()).hexdigest()
            return actual == digest
        except OSError:
            return False
