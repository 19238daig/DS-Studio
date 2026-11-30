"""LLM-as-judge: score answer dimensions that string matching cannot.

judged dimensions
- faithfulness (0-10): answer consistency with the known expected facts;
  fabricated numbers, wrong metric definitions or dodging the question lower
  the score
- fabrication (bool): answer states numbers/conclusions without support
- issues (list[str]): concrete problems, at most 3, each <=80 chars

The judge is only invoked explicitly by evaluation scripts, never inside
request handling. A parse failure degrades to {'parse_ok': False} instead of
raising - a broken judge must never fail the task it scores.
"""
from __future__ import annotations

import json
import re

from src.config import Settings

_PROMPT = """你是严格的数据分析答案评审，只依据给出的材料评分，不引入外部假设。

【用户问题】{question}
【助手答案】{answer}
【已知正确线索】{hints}

评分规则：
1. faithfulness 为 0-10 整数：答案与线索一致且直接回答问题得高分；数值错误、口径错误、回避问题得低分。
2. fabrication 为 true/false：答案中是否存在无依据的数值或结论。
3. issues 列出具体问题，最多 3 条，每条不超过 80 字。

只输出一个 JSON 对象，格式：
{{"faithfulness": 0, "fabrication": false, "issues": ["..."]}}"""


def build_judge_model(settings: Settings):
    """Judge reuses the OpenAI-compatible model service; empty falls back to main."""
    from langchain_openai import ChatOpenAI
    return ChatOpenAI(model=settings.judge_model or settings.main_model,
                      api_key=settings.api_key, base_url=settings.base_url,
                      use_responses_api=False, max_tokens=512, timeout=60,
                      max_retries=1, temperature=0.0)


def _extract_json(text: str) -> dict | None:
    match = re.search(r'\{.*\}', str(text or ''), re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
        return data if isinstance(data, dict) else None
    except (ValueError, TypeError):
        return None


def judge_answer(model, question: str, answer: str, expect_hints: list[str] | None = None) -> dict:
    """Score one answer. `model` is any object with .invoke(prompt) -> content."""
    prompt = _PROMPT.format(question=question[:2000], answer=answer[:4000],
                            hints='；'.join(expect_hints or [])[:2000] or '（无）')
    try:
        response = model.invoke(prompt)
        content = getattr(response, 'content', response)
        data = _extract_json(content)
        if data is None:
            return {'parse_ok': False, 'faithfulness': None, 'fabrication': None, 'issues': ['judge output not valid JSON']}
        faithfulness = data.get('faithfulness')
        if not isinstance(faithfulness, (int, float)) or not 0 <= faithfulness <= 10:
            faithfulness = None
        fabrication = data.get('fabrication')
        if not isinstance(fabrication, bool):
            fabrication = None
        issues = [str(x)[:80] for x in data.get('issues', []) if str(x).strip()][:3] \
            if isinstance(data.get('issues'), list) else []
        return {'parse_ok': True, 'faithfulness': faithfulness, 'fabrication': fabrication, 'issues': issues}
    except Exception as exc:  # network/timeout: degrade, never fail scoring run
        return {'parse_ok': False, 'faithfulness': None, 'fabrication': None,
                'issues': [f'judge call failed: {type(exc).__name__}']}


def render_judge_summary(verdicts: list[dict]) -> str:
    scored = [v for v in verdicts if v.get('parse_ok') and v.get('faithfulness') is not None]
    if not scored:
        return 'judge: 无有效评分'
    mean = sum(v['faithfulness'] for v in scored) / len(scored)
    fabricated = sum(1 for v in scored if v.get('fabrication') is True)
    return (f"judge: 均值 faithfulness={mean:.1f}/10，有效评分 {len(scored)}/{len(verdicts)} 例，"
            f'疑似编造 {fabricated} 例')
