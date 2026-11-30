"""The seven logical roles. Tool lists are enforced, not prompt suggestions."""
from dataclasses import dataclass


@dataclass(frozen=True)
class RoleSpec:
    name: str
    label: str
    model_prefix: str
    tools: frozenset[str]


_READ = {'ask_user', 'metric_catalog', 'semantic_graph'}
_SQL = {'search_database_schema', 'database_catalog', 'run_sql', 'run_sql_batch', 'run_business_metric', 'run_business_query',
        'read_result_table', 'finish_analysis', 'answer_sql'}
_PYTHON = {'authorized_files', 'profile_dataset', 'analyze_dataset', 'read_result_table',
           'python_inputs', 'run_python', 'chart_from_result', 'answer_metric',
           'finish_analysis', 'read_source_text', 'prepare_material'}
ROLES = {
    'main': RoleSpec('main', '主控', 'main', frozenset()),
    'planner': RoleSpec('planner', '任务规划', 'main', frozenset(_READ | {'submit_plan'})),
    'retriever': RoleSpec('retriever', '知识检索', 'main', frozenset(
        _READ | {'search_kb', 'kb_semantic_search', 'read_source_text', 'finish_retrieval'})),
    'sql_analyst': RoleSpec('sql_analyst', 'SQL 分析', 'analyst', frozenset(_READ | _SQL)),
    'analyst': RoleSpec('analyst', 'Python / 统计分析', 'analyst', frozenset(_READ | _PYTHON)),
    'verifier': RoleSpec('verifier', '结果校验', 'main', frozenset(
        _READ | {'read_workflow_evidence', 'submit_verification'})),
    'report_designer': RoleSpec('report_designer', '报告生成', 'report', frozenset()),
}


def role_spec(role: str) -> RoleSpec:
    try:
        return ROLES[role]
    except KeyError as exc:
        raise ValueError('Unknown Agent role') from exc


def select_tools(role: str, tools: list) -> list:
    allowed = role_spec(role).tools
    return [tool for tool in tools if tool.name in allowed]
