"""LLM-as-judge unit tests with a scripted model; no live model calls."""
from langchain_core.messages import AIMessage

from src.llm_judge import judge_answer, render_judge_summary


class FakeModel:
    def __init__(self, content):
        self.content = content
        self.prompts = []

    def invoke(self, prompt):
        self.prompts.append(prompt)
        return AIMessage(content=self.content)


def test_judge_parses_valid_verdict():
    model = FakeModel('{"faithfulness": 8, "fabrication": false, "issues": ["口径未注明是否去重"]}')
    verdict = judge_answer(model, '均值是多少？', '均值为 20。', ['20'])
    assert verdict['parse_ok'] and verdict['faithfulness'] == 8
    assert verdict['fabrication'] is False and len(verdict['issues']) == 1


def test_judge_rejects_out_of_range_scores():
    model = FakeModel('{"faithfulness": 99, "fabrication": "yes", "issues": []}')
    verdict = judge_answer(model, 'q', 'a')
    assert verdict['parse_ok'] and verdict['faithfulness'] is None and verdict['fabrication'] is None


def test_judge_degrades_gracefully_on_garbage():
    verdict = judge_answer(FakeModel('评分很高，但不是 JSON'), 'q', 'a')
    assert verdict['parse_ok'] is False and verdict['faithfulness'] is None


def test_judge_degrades_gracefully_on_error():
    class ExplodingModel:
        def invoke(self, prompt):
            raise TimeoutError('model timeout')

    verdict = judge_answer(ExplodingModel(), 'q', 'a')
    assert verdict['parse_ok'] is False and 'judge call failed' in verdict['issues'][0]


def test_prompt_carries_question_answer_and_hints():
    model = FakeModel('{"faithfulness": 1, "fabrication": true, "issues": []}')
    judge_answer(model, '行数？', '3 行', ['3'])
    prompt = model.prompts[0]
    assert '行数？' in prompt and '3 行' in prompt and '已知正确线索' in prompt


def test_render_judge_summary():
    verdicts = [
        {'parse_ok': True, 'faithfulness': 8, 'fabrication': False, 'issues': []},
        {'parse_ok': True, 'faithfulness': 6, 'fabrication': True, 'issues': []},
        {'parse_ok': False, 'faithfulness': None, 'fabrication': None, 'issues': []},
    ]
    summary = render_judge_summary(verdicts)
    assert '7.0/10' in summary and '疑似编造 1 例' in summary and '2/3' in summary
