"""VectorIndex core, memory hybrid retrieval and KB semantic search."""
from unittest.mock import Mock

import pytest

from src.config import Settings
from src.data import DataService
from src.memory import MemoryService
from src.schemas import TaskSpec
from src.storage import Store
from src.vector_index import VectorIndex


def test_vector_index_upsert_search_and_namespace_isolation(tmp_path):
    index = VectorIndex(tmp_path / 'v.sqlite')
    index.upsert('ns:a', 'doc1', '红葡萄酒 pH 平均值的分析方法与口径', 'ref1')
    index.upsert('ns:a', 'doc2', '报告章节结构与文案绑定的通过做法', 'ref2')
    index.upsert('ns:b', 'doc3', '另一个命名空间的数据', 'ref3')

    hits = index.search('ns:a', 'pH 平均值怎么算', k=3)
    assert hits and hits[0][0] == 'doc1'
    assert all(doc_id != 'doc3' for doc_id, _, _ in hits), 'namespace must isolate rows'

    # Upsert replaces the stored text; remove drops the document entirely.
    index.upsert('ns:a', 'doc1', '更新后的口径说明', 'ref1b')
    hits = index.search('ns:a', '更新后的口径说明', k=3)
    assert hits[0][0] == 'doc1' and '更新后' in hits[0][1]
    index.remove('ns:a', 'doc1')
    assert all(doc_id != 'doc1' for doc_id, _, _ in index.search('ns:a', '更新后的口径说明', k=3))


def test_memory_search_blends_keyword_and_vector_scores(tmp_path):
    store = Store(Settings(workspace=tmp_path, _env_file=None))
    memory = MemoryService(store)
    sid = store.new_session()['session_id']
    task = store.create_task(TaskSpec(session_id=sid, request='x'))
    store.update_task(task['task_id'], status='succeeded')

    entry = memory.propose('analyst', '红葡萄酒 pH 平均值使用 aggregate mean 计算', task['task_id'])
    store.update_task(task['task_id'], status='succeeded')  # already terminal; finalize promotes below
    memory.finalize(task['task_id'], success=True, verified=True)

    hits = memory.search('analyst', 'pH 平均值怎么算')
    assert any(h['memory_id'] == entry['memory_id'] for h in hits)

    # Deleting the entry removes it from retrieval and the vector mirror.
    memory.delete('analyst', entry['memory_id'])
    assert all(h['memory_id'] != entry['memory_id'] for h in memory.search('analyst', 'pH 平均值怎么算'))
