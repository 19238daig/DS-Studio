"""Non-secret source fingerprints for resident executors and comparable evals."""
import hashlib
from functools import lru_cache
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]


def source_fingerprint(root=ROOT):
    root=Path(root)
    files=sorted([*root.joinpath('src').rglob('*.py'),*root.joinpath('config/prompts').glob('*.txt'),
                  *root.joinpath('config/metrics').glob('*.json'),*root.joinpath('config/file-domains').glob('*.json'),
                  *root.joinpath('templates').glob('*')])
    signature=tuple((str(p),p.stat().st_mtime_ns,p.stat().st_size) for p in files if p.is_file())
    return _digest(signature, str(root))


@lru_cache(maxsize=4)
def _digest(signature,root):
    digest=hashlib.sha256()
    for name,_,_ in signature:
        path=Path(name)
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()
