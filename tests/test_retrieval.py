"""Unit tests for BM25 / RRF fusion and long-paragraph chunking."""
from src.backends import _split_long_paragraph
from src.retrieval import bm25_scores, reciprocal_rank_fusion, tokenize


def test_tokenize_latin_words_and_cjk_chars():
    tokens = tokenize('Inventory周转率 KPI 2026')
    assert 'inventory' in tokens and '周' in tokens and '转' in tokens and '率' in tokens
    assert '2026' in tokens


def test_bm25_prefers_rare_term_over_common_filler():
    docs = ['库存 库存 库存 库存 库存', '库存周转率优化']
    scores = bm25_scores('库存周转率', docs)
    assert scores[1] > scores[0] > 0


def test_bm25_zero_for_empty_query_and_empty_docs():
    assert bm25_scores('', ['a']) == [0.0]
    assert bm25_scores('a', []) == []


def test_rrf_fuses_disjoint_and_overlapping_rankings():
    fused = reciprocal_rank_fusion([['a', 'b'], ['b', 'c']])
    assert fused['b'] > fused['a'] and fused['b'] > fused['c']
    assert set(fused) == {'a', 'b', 'c'}


def test_split_long_paragraph_keeps_tail_and_overlaps():
    paragraph = '甲' * 1500 + '终点标识' + '乙' * 300
    parts = _split_long_paragraph(paragraph)
    assert len(parts) == 2
    assert any('终点标识' in part for part in parts), 'tail content must survive'
    assert '终点标识' in ''.join(parts)
    # overlap: first window's tail reappears at the start of the second.
    assert parts[0][-50:] in parts[1]


def test_split_short_paragraph_is_identity():
    assert _split_long_paragraph('短段落') == ['短段落']
