"""Content-addressed local helpers survive app updates without changing running workers."""
from __future__ import annotations
import hashlib
import os
from pathlib import Path

from storage import RelayError


def stage(store):
    modules = {p.name: p.read_bytes() for p in Path(__file__).parent.glob('*.py')}
    digest = hashlib.sha256(b''.join(name.encode() + modules[name] for name in sorted(modules))).hexdigest()[:20]
    directory = store.root / 'integration' / digest
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name, contents in modules.items():
        path = directory / name
        try:
            with path.open('xb') as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(contents)
                stream.flush()
                os.fsync(stream.fileno())
        except FileExistsError:
            if path.is_symlink() or path.read_bytes() != contents:
                raise RelayError('A Relay helper changed unexpectedly. Existing workers were kept intact.')
    return directory
