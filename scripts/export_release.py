"""Build or verify a source bundle without changing the user's Git index.

Includes tracked and non-ignored untracked working-tree files from a fixed
source allowlist. This is a local delivery artifact, not a commit or publication.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import tempfile
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.check_publication import REQUIRED, git, inspect_blob, local_secrets
from src.build_info import source_fingerprint

SOURCE_DIRECTORIES = {'src', 'scripts', 'config', 'templates', 'skills', 'vendor', 'db', 'frontend', 'docs', 'tests', '.github', 'docker'}
ROOT_FILES = REQUIRED | {'SECURITY.md', 'pyproject.toml', 'requirements.lock', 'worker.py',
                         '.gitignore', '.gitattributes', '.dockerignore', 'docker-compose.yml', 'docker-compose.demo.yml'}
BUILD_DIRECTORIES = {'node_modules', 'dist', 'build', '__pycache__', 'test-results',
                     'playwright-report', 'coverage', '.vite'}
MANIFEST = 'SOURCE_MANIFEST.json'
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_BYTES = 256 * 1024 * 1024


class ReleaseError(RuntimeError):
    pass


def allowed_path(name: str) -> bool:
    path = PurePosixPath(name)
    if (not path.parts or path.is_absolute() or '..' in path.parts or
            '\\' in name or ':' in name or name != path.as_posix()):
        return False
    if any(part.casefold() in BUILD_DIRECTORIES for part in path.parts):
        return False
    if name in ROOT_FILES:
        return True
    if path.parts[0] not in SOURCE_DIRECTORIES or len(path.parts) < 2:
        return False
    # Runtime/data locations are never admitted, including nested locations.
    return not any(x['reason'] in {'private_or_runtime_path', 'dataset_archive_or_private_material'}
                   for x in inspect_blob(name, b'', '100644', []))


def delivery_secrets(root: Path):
    paths = [root / '.env']
    private = root / '.runtime'
    if private.is_dir():
        paths.extend(sorted(private.glob('*/demo.env')))
    return local_secrets(root, paths)


def build(root: Path, output: Path) -> dict:
    root = root.resolve()
    output = output.resolve()
    if output.exists():
        raise ReleaseError('Output already exists; choose a new delivery filename.')
    names = set(filter(None, git(root, 'ls-files', '--cached', '--others', '--exclude-standard', '-z').decode('utf-8').split('\0')))
    files = {}
    modes = {}
    issues = []
    total = 0
    secrets = delivery_secrets(root)
    for name in sorted(names):
        if not allowed_path(name):
            continue
        path = root / name
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            issues.append({'path': name, 'reason': 'non_regular_file'})
            continue
        if not path.exists():  # Deleted working-tree files must stay deleted.
            continue
        if not path.is_file():
            issues.append({'path': name, 'reason': 'non_regular_file'})
            continue
        size = path.stat().st_size
        total += size
        if size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
            raise ReleaseError('Source file or bundle exceeds the delivery size limit.')
        content = path.read_bytes()
        mode = '100755' if os.name != 'nt' and path.stat().st_mode & stat.S_IXUSR else '100644'
        issues.extend(inspect_blob(name, content, mode, secrets))
        files[name] = content
        modes[name] = mode
    issues.extend({'path': name, 'reason': 'missing_publication_document'} for name in sorted(REQUIRED - files.keys()))
    if issues:
        # Only paths and categories are included, never matched credential values.
        raise ReleaseError(json.dumps({'ok': False, 'issues': issues}, ensure_ascii=True))
    manifest = dict(format_version=1, kind='working_tree_source_delivery',
                    implementation_fingerprint=source_fingerprint(root),
                    files=[dict(path=name, size=len(content), sha256=hashlib.sha256(content).hexdigest(), mode=modes[name])
                           for name, content in files.items()])
    output.parent.mkdir(parents=True, exist_ok=True)
    # Write atomically without overwriting an existing delivery.
    fd, temporary = tempfile.mkstemp(prefix='.delivery-', suffix='.zip', dir=output.parent)
    os.close(fd)
    try:
        with zipfile.ZipFile(temporary, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for name, content in {**files, MANIFEST: json.dumps(manifest, ensure_ascii=True, sort_keys=True, indent=2).encode()}.items():
                entry = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
                entry.create_system = 3
                entry.external_attr = (stat.S_IFREG | int(modes.get(name, '100644')[-3:], 8)) << 16
                entry.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(entry, content)
        verify(Path(temporary), secrets=secrets)
        # The exclusive reservation prevents another process's output being overwritten.
        with output.open('xb') as target, open(temporary, 'rb') as source:
            import shutil
            shutil.copyfileobj(source, target)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return dict(ok=True, file_count=len(files), source_bytes=total,
                archive_sha256=hashlib.sha256(output.read_bytes()).hexdigest(),
                implementation_fingerprint=manifest['implementation_fingerprint'],
                git_index_modified=False, published=False)


def verify(archive_path: Path, secrets=None) -> dict:
    secrets = secrets or []
    with zipfile.ZipFile(archive_path) as archive:
        entries = archive.infolist()
        names = [entry.filename for entry in entries]
        if len(entries) > 10000 or len({name.casefold() for name in names}) != len(names) or MANIFEST not in names:
            raise ReleaseError('Missing manifest or duplicate/excessive archive entries.')
        if any(not stat.S_ISREG(entry.external_attr >> 16) for entry in entries):
            raise ReleaseError('Archive contains a non-regular entry.')
        if sum(e.file_size for e in entries) > MAX_TOTAL_BYTES or any(e.file_size > MAX_FILE_BYTES for e in entries):
            raise ReleaseError('Archive exceeds the delivery size limit.')
        try:
            manifest = json.loads(archive.read(MANIFEST))
            if manifest['format_version'] != 1 or manifest['kind'] != 'working_tree_source_delivery':
                raise ValueError()
            if not re.fullmatch('[0-9a-f]{64}', manifest['implementation_fingerprint']):
                raise ValueError()
            records = manifest['files']
            if not isinstance(records, list):
                raise ValueError()
            listed = {r['path']: r for r in records}
            if len(listed) != len(records) or set(names) != set(listed) | {MANIFEST} or not REQUIRED <= listed.keys():
                raise ValueError()
        except (KeyError, TypeError, ValueError) as exc:
            raise ReleaseError('Invalid source manifest.') from exc
        for entry in entries:
            if entry.filename == MANIFEST:
                continue
            name = entry.filename
            mode = entry.external_attr >> 16
            if not allowed_path(name) or not stat.S_ISREG(mode):
                raise ReleaseError('Archive contains an unsafe path or non-regular entry.')
            content = archive.read(entry)
            record = listed[name]
            if record.get('size') != len(content) or record.get('sha256') != hashlib.sha256(content).hexdigest():
                raise ReleaseError('Source content does not match its manifest.')
            if inspect_blob(name, content, record.get('mode'), secrets):
                raise ReleaseError('Source content failed the publication policy.')
    return dict(ok=True, file_count=len(listed),
                archive_sha256=hashlib.sha256(archive_path.read_bytes()).hexdigest(),
                implementation_fingerprint=manifest['implementation_fingerprint'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['build', 'verify'])
    parser.add_argument('--output', type=Path, required=True, help='Delivery ZIP path (must be new for build)')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    try:
        result = build(root, args.output) if args.action == 'build' else verify(args.output, delivery_secrets(root))
    except (ReleaseError, OSError, zipfile.BadZipFile, subprocess.TimeoutExpired) as exc:
        # OS messages can contain local paths; the CLI reports only their category.
        message = str(exc) if isinstance(exc, ReleaseError) else type(exc).__name__
        print(json.dumps(dict(ok=False, error=message), ensure_ascii=True))
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
