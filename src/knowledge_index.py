"""Atomic immutable KB generations built by Worker, not the query hot path."""
import hashlib
import json
from pathlib import Path
from contextlib import nullcontext
from filelock import FileLock
from src.schemas import TaskSpec, new_id, utcnow
from src.storage import StoreError


class KnowledgeIndex:
    def __init__(self, store):
        self.store = store

    def scope(self):
        from src.platform_db import workspace_context
        scope = (workspace_context.get() or {}).get('id', 'default')
        return hashlib.sha256(scope.encode()).hexdigest()[:24]

    def manifest_path(self):
        return f'state/indexes/kb/{self.scope()}.json'

    def files(self, session_id):
        return {x['file_id']: x['hash'] for x in self.store.list_files(session_id) if x['source'] == 'kb'}

    def signature(self, session_id):
        s = self.store.settings
        data = dict(files=self.files(session_id), backend=s.embedding_backend, model=s.ollama_embed_model,
                    endpoint=s.ollama_url, chunker='paragraph-v1')
        return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()

    def status(self, session_id):
        self.store.get_session(session_id)
        manifest = self.store.read_json(self.manifest_path(), {})
        return dict(ready=manifest.get('signature') == self.signature(session_id),
                    generation=manifest.get('generation'), built_at=manifest.get('built_at'),
                    chunks=len(manifest.get('chunks', [])), embedder=manifest.get('embedder'))

    def enqueue(self, session_id, *, force=False):
        self.store.get_session(session_id)
        signature = self.signature(session_id)
        if not force and self.status(session_id)['ready']:
            return None
        with self.store.lock:
            for task in self.store.list_tasks():
                if (task.get('kind') == 'kb_index' and task['status'] in {'queued', 'running'}
                        and task['spec'].get('constraints', {}).get('index_scope') == self.scope()
                        and task['spec'].get('constraints', {}).get('index_signature') == signature):
                    return task
            spec = TaskSpec(session_id=session_id, request='后台构建知识库检索索引', intent='kb_index',
                constraints={'index_scope': self.scope(), 'index_signature': signature})
            return self.store.create_task(spec, kind='kb_index')

    def refresh(self, session_id, cancel_check=lambda: False):
        from src.backends import KnowledgeService
        from src.vector_index import VectorIndex, build_embedder
        self.store.get_session(session_id)
        directory = self.store.safe_path(f'state/kb-index/{self.scope()}')
        directory.mkdir(parents=True, exist_ok=True)
        leased = getattr(self.store.settings, 'worker_mode', 'single') == 'leased'
        with (nullcontext() if leased else FileLock(str(directory / 'build.lock'), timeout=120)):
            signature = self.signature(session_id)
            chunks = KnowledgeService(self.store).snippets(session_id)
            embedder = build_embedder(self.store.settings)
            generation = new_id()
            relative = f'state/kb-index/{self.scope()}/{generation}.sqlite'
            with VectorIndex(self.store.safe_path(relative), embedder) as index:
                for chunk in chunks:
                    if cancel_check():
                        raise InterruptedError('KB indexing cancelled')
                    chunk['chunk_id'] = hashlib.md5(f"{chunk['file_id']}::{chunk['location']}".encode()).hexdigest()
                    index.upsert('kb', chunk['chunk_id'], chunk['text'], json.dumps(
                        {'file_id': chunk['file_id'], 'hash': chunk['hash']}))
            if cancel_check():
                raise InterruptedError('KB indexing cancelled')
            if signature != self.signature(session_id):
                raise StoreError('知识库在索引期间改变，旧索引保留，请重新构建。', 409, 'index_source_changed')
            from src.storage import file_hash
            manifest = dict(generation=generation, signature=signature, path=relative,
                index_hash=file_hash(self.store.safe_path(relative)),
                embedder=embedder[0], dimension=embedder[1], built_at=utcnow(), chunks=chunks)
            self.store.write_json(self.manifest_path(), manifest)
            return {key: value for key, value in manifest.items() if key not in {'chunks', 'path'}} | {'chunk_count': len(chunks)}

    def candidates(self, session_id, query, limit):
        from src.backends import KnowledgeService
        from src.vector_index import VectorIndex, build_embedder
        manifest = self.store.read_json(self.manifest_path(), {})
        visible = self.files(session_id)
        if not manifest:
            self.enqueue(session_id)
            # First-query fallback has no document embedding calls. Subsequent
            # requests consume the background generation after atomic commit.
            return KnowledgeService(self.store).snippets(session_id), {}
        chunks = [c for c in manifest['chunks'] if visible.get(c['file_id']) == c['hash']]
        if manifest['signature'] != self.signature(session_id):
            self.enqueue(session_id)
        embedder = build_embedder(self.store.settings)
        if manifest['embedder'] != embedder[0]:
            self.enqueue(session_id, force=True)
            return chunks, {}
        path = self.store.safe_path(manifest['path'])
        if getattr(self.store.settings, 'worker_mode', 'single') == 'leased':
            import shutil
            from src.storage import file_hash
            local = self.store.cache_path('kb-' + manifest['generation'] + '.sqlite')
            expected = manifest.get('index_hash') or file_hash(path)
            if not local.is_file() or file_hash(local) != expected:
                temporary = local.with_name(local.name + '.' + new_id() + '.tmp')
                try:
                    shutil.copyfile(path, temporary)
                    if file_hash(temporary) != expected:
                        raise StoreError('KB generation checksum differs', 409)
                    temporary.replace(local)
                finally:
                    temporary.unlink(missing_ok=True)
            path = local
        with VectorIndex(path, embedder) as index:
            hits = index.search('kb', query, k=max(limit * 2, 10),
                                allowed_ids=[c['chunk_id'] for c in chunks])
        return chunks, {key: max(0., value) for key, _, value in hits}
