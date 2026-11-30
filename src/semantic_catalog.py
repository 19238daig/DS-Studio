"""Business definitions shipped with the application. Database drafts copy this trusted bundle."""
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path

from src.storage import StoreError


DIRECTORY = Path(__file__).resolve().parents[1] / 'config/metrics'


def digest(value) -> str:
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


@lru_cache(maxsize=1)
def _builtin():
    manifest = json.loads((DIRECTORY / 'olist-v1.json').read_text(encoding='utf-8'))
    ontology = json.loads((DIRECTORY / 'olist-ontology-v1.json').read_text(encoding='utf-8'))
    entities, relationships = ontology['entities'], ontology['relationships']
    assert all(r['from'] in entities and r['to'] in entities for r in relationships.values())
    metrics = {}
    for metric in manifest['metrics']:
        mid = metric['id']
        measure = ontology['measures'][mid]
        metrics[mid] = {**metric, 'dimensions': list(ontology['dimensions']),
                        'time_role': ontology['time_role'], 'additivity': measure['additivity']}
    return {'id': manifest['version'], 'ontology': ontology, 'metrics': metrics, 'policy_version': 'olist-policy-v1'}


def builtin_bundle():
    from copy import deepcopy
    return deepcopy(_builtin())


def metric_definitions(bundle=None, query=''):
    bundle = bundle or builtin_bundle()
    words = query.casefold().split()
    return [metric for metric in bundle['metrics'].values() if not words or any(
        word in json.dumps(metric, ensure_ascii=False).casefold() for word in words)]


def require_source(source_id):
    if source_id != 'olist':
        raise StoreError('该数据源没有 Olist 标准口径。请选择 Olist 电商分析。', 422, 'semantic_source_not_supported')
