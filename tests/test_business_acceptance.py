import pytest
from src.business_evals import score_scalar,business_runs
from src.build_info import source_fingerprint
from src.config import Settings
from src.storage import Store


def test_truth_checks_reject_empty_wrong_and_failed_answers():
    success={'status':'succeeded','final_response':'已交付订单数：96,478 单。'}
    assert not score_scalar(success,[96478])
    assert score_scalar(success,[96479])
    assert score_scalar(success,[])
    assert score_scalar({**success,'status':'failed'},[96478])
    assert score_scalar({**success,'final_response':''},[96478])


def test_money_uses_display_tolerance_without_accepting_wrong_grain():
    task={'status':'succeeded','final_response':'商品客单价：137.75 BRL/单。'}
    assert not score_scalar(task,['137.749999'])
    assert score_scalar(task,['137.76'])


def test_version_fingerprint_tracks_implementation_and_excludes_local_secrets(tmp_path):
    (tmp_path/'src').mkdir()
    code=tmp_path/'src'/'app.py'
    code.write_text('version=1')
    before=source_fingerprint(tmp_path)
    (tmp_path/'.env').write_text('API_KEY=private-value')
    assert source_fingerprint(tmp_path)==before
    code.write_text('version=2')
    assert source_fingerprint(tmp_path)!=before


def test_published_runs_require_a_matching_completed_evidence_task(tmp_path):
    from src.business_evals import publish
    store=Store(Settings(workspace=tmp_path))
    sid=store.new_session()['session_id']
    task_id=publish(store,sid,{'passed':1,'total':1,'cases':[{'id':'actual'}]})
    runs=business_runs(store)
    assert len(runs)==1 and runs[0]['task_id']==task_id
    assert runs[0]['session_id']==sid
