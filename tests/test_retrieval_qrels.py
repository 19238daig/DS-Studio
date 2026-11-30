import math
import pytest
from src.retrieval_evals import evaluate_case


def test_graded_document_ndcg_has_fixed_ideal_and_deduplicates():
    case=dict(id='q',query='q',k=3,qrels={'a':3,'b':1,'c':0})
    ideal=evaluate_case(case,lambda *a:[{'chunk_id':'a'},{'chunk_id':'a'},{'chunk_id':'b'}])
    assert ideal['ndcg']==1 and ideal['recall']==1 and ideal['retrieved']==2
    wrong_order=evaluate_case(case,lambda *a:[{'chunk_id':'b'},{'chunk_id':'a'}])
    assert 0 < wrong_order['ndcg'] < 1
    assert wrong_order['ranking_metric']=='graded_document_ndcg'


def test_missing_chunk_identity_is_rejected():
    with pytest.raises(ValueError,match='stable'):
        evaluate_case(dict(id='q',query='q',qrels={'a':1}),lambda *a:[{'text':'anonymous'}])
