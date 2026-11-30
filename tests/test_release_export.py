"""Exercise real ZIP and Git boundaries; no generated-code/model execution."""
import hashlib
import json
from pathlib import Path
import stat
import subprocess
import zipfile

import pytest

from scripts.export_release import MANIFEST, ReleaseError, build, verify


def repo(root):
    subprocess.run(['git', 'init', str(root)], check=True, capture_output=True)
    for name in ['README.md', 'LICENSE', 'THIRD_PARTY_NOTICES.md', '.env.example']:
        (root / name).write_text('Public delivery template\n', encoding='utf-8')
    (root / 'src').mkdir()
    (root / 'src/app.py').write_text('VALUE = 1\n', encoding='utf-8')
    subprocess.run(['git', '-C', str(root), 'add', '.'], check=True, capture_output=True)
    return root


def zip_rewrite(original, target, change):
    with zipfile.ZipFile(original) as source, zipfile.ZipFile(target, 'w') as output:
        entries = {item.filename: (item, source.read(item)) for item in source.infolist()}
        change(entries)
        for item, content in entries.values():
            output.writestr(item, content)


def test_delivery_uses_current_source_includes_new_files_and_preserves_index(tmp_path):
    root = repo(tmp_path / 'repo')
    before = (root / '.git/index').read_bytes()
    (root / 'src/app.py').write_text('VALUE = 2\n', encoding='utf-8')
    (root / 'src/new.py').write_text('NEW = True\n', encoding='utf-8')
    (root / '.runtime').mkdir()
    (root / '.runtime/private.json').write_text('{"private": true}')
    (root / 'frontend/node_modules').mkdir(parents=True)
    (root / 'frontend/node_modules/private.js').write_text('local=1')
    (root / 'frontend/src/features/memory').mkdir(parents=True)
    (root / 'frontend/src/features/memory/Memory.tsx').write_text('export const Memory = () => null;')
    (root / 'src/data').mkdir()
    (root / 'src/data/users.csv').write_text('private user data')
    first, second = tmp_path / 'a.zip', tmp_path / 'b.zip'
    result = build(root, first)
    build(root, second)
    assert first.read_bytes() == second.read_bytes()
    assert result['ok'] and not result['git_index_modified'] and not result['published']
    assert (root / '.git/index').read_bytes() == before
    with zipfile.ZipFile(first) as archive:
        assert archive.read('src/app.py') == (root / 'src/app.py').read_bytes()
        assert archive.read('src/new.py') == (root / 'src/new.py').read_bytes()
        assert 'frontend/src/features/memory/Memory.tsx' in archive.namelist()
        assert not any('private' in name or 'users.csv' in name for name in archive.namelist())
    assert verify(first)['archive_sha256'] == hashlib.sha256(first.read_bytes()).hexdigest()
    with pytest.raises(ReleaseError, match='already exists'):
        build(root, first)


@pytest.mark.parametrize('secret_source', ['root', 'demo', 'provider'])
def test_delivery_refuses_copied_credentials_before_creating_output(tmp_path, secret_source):
    root = repo(tmp_path / 'repo')
    secret = 'private-generated-evaluation-credential'
    if secret_source == 'provider':
        secret = 'sk-' + '1' * 32
    elif secret_source == 'root':
        (root / '.env').write_text('API_KEY=' + secret, encoding='utf-8')
    else:
        folder = root / '.runtime/demo-stack'
        folder.mkdir(parents=True)
        (folder / 'demo.env').write_text('DEMO_OWNER_PASSWORD=' + secret, encoding='utf-8')
    (root / 'src/new.py').write_text('credential=' + repr(secret), encoding='utf-8')
    target = tmp_path / 'source.zip'
    with pytest.raises(ReleaseError) as caught:
        build(root, target)
    assert secret not in str(caught.value)
    assert not target.exists()


@pytest.mark.parametrize('attack', ['tamper', 'unlisted', 'traversal', 'symlink', 'missing', 'case_collision'])
def test_verify_rejects_tampering_and_nonportable_archive_entries(tmp_path, attack):
    root = repo(tmp_path / 'repo')
    original, changed = tmp_path / 'source.zip', tmp_path / 'changed.zip'
    build(root, original)

    def change(entries):
        if attack == 'tamper':
            item, _ = entries['src/app.py']
            entries['src/app.py'] = item, b'VALUE = 7\n'
        elif attack == 'missing':
            del entries['src/app.py']
        else:
            name = {'unlisted': 'src/extra.py', 'traversal': '../outside.py',
                    'symlink': 'src/link.py', 'case_collision': 'src/APP.py'}[attack]
            item = zipfile.ZipInfo(name)
            item.external_attr = (stat.S_IFLNK if attack == 'symlink' else stat.S_IFREG) << 16
            entries[name] = item, b'new bytes'
            if attack != 'unlisted':
                manifest_item, payload = entries[MANIFEST]
                manifest = json.loads(payload)
                manifest['files'].append(dict(path=name, size=9, sha256=hashlib.sha256(b'new bytes').hexdigest(), mode='100644'))
                entries[MANIFEST] = manifest_item, json.dumps(manifest).encode()

    zip_rewrite(original, changed, change)
    with pytest.raises(ReleaseError):
        verify(changed)
