"""Stable, path-independent identity for the API and its bundled synthetic records."""

import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def app_fingerprint(root: Path = ROOT) -> str:
    digest = hashlib.sha256()
    paths = [*(root / "backend").rglob("*.py"), *(root / "fixtures").glob("*.json")]
    for path in sorted(paths, key=lambda p: p.relative_to(root).as_posix()):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        # Universal newlines keep Windows worktrees comparable with the Linux image.
        digest.update(hashlib.sha256(path.read_text(encoding="utf8").encode()).digest())
    return digest.hexdigest()
