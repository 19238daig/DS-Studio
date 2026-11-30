"""Deterministic evidence checks; a model cannot override these failures."""
from .contracts import VerificationIssue, VerificationResult
from .persistence import evidence
from src.storage import StoreError


def check_evidence(runtime, ids):
    issues = []
    if not ids:
        issues.append(VerificationIssue(code='MISSING_EVIDENCE', message='没有已登记分析结果。'))
    for aid in dict.fromkeys(ids):
        try:
            items = evidence(runtime, [aid])
            item = items[0]
            if not item['metrics'] or not (item['input_versions'] or item['db_refs']):
                raise StoreError('分析缺少计算指标或来源。', 422, 'invalid_analysis')
            if set(item['metrics']) - set(item['metric_definitions']):
                issues.append(VerificationIssue(code='MISSING_DEFINITION', message='分析存在缺少定义的指标。'))
        except (StoreError, OSError, ValueError) as exc:
            from src.secrets_text import redact_text
            issues.append(VerificationIssue(code='INVALID_EVIDENCE',
                message=redact_text(exc, runtime.store.settings, limit=500)))
    return VerificationResult(passed=not issues, issues=issues)
