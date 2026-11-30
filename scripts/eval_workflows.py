"""Isolated file-task comparison. Default: scripted contract checks, NOT LLM accuracy.

Use --live explicitly for real providers. It uses synthetic data in a private
workspace, never the configured business DB, and caps task/call/Token budgets.
"""
import argparse
import hashlib
import json
from pathlib import Path
import statistics
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.config import Settings, get_settings
from src.schemas import TaskSpec, new_id, utcnow
from src.storage import Store


CASES = [
    dict(id='mean', family='average', request='计算amount均值，只返回所需指标。', op='mean'),
    dict(id='sum', family='total', request='计算amount合计，只返回所需指标。', op='sum'),
    dict(id='count', family='count', request='计算amount非空记录数量，只返回所需指标。', op='count'),
    dict(id='median', family='median', request='计算amount中位数，只返回所需指标。', op='median'),
    dict(id='std', family='dispersion', request='计算amount样本标准差，只返回所需指标。', op='std'),
]
VALUES = [10, 20, 30, 50, 90]
ORACLES = dict(mean=statistics.mean, sum=sum, count=len, median=statistics.median, std=statistics.stdev)


def scripted_factory(store, task, fid, operation, variant):
    from langchain_core.language_models.chat_models import BaseChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult
    from pydantic import PrivateAttr
    from src.workflows.contracts import PlanSpec, PlanNode

    def call(name, args):
        return AIMessage(content='', tool_calls=[dict(name=name, args=args, id=new_id())])

    class Scripted(BaseChatModel):
        responses: list
        model_name: str = 'workflow-contract-model'
        _index: int = PrivateAttr(default=0)

        @property
        def _llm_type(self):
            return 'offline-contract'

        def _get_ls_params(self, **_kwargs):
            return {'ls_provider': 'openai', 'ls_model_name': self.model_name}

        def bind_tools(self, *_args, **_kwargs):
            return self

        def _generate(self, messages, **_kwargs):
            if self._index >= len(self.responses):
                raise RuntimeError('Unexpected contract model call')
            response = self.responses[self._index]
            self._index += 1
            return ChatResult(generations=[ChatGeneration(message=response(messages) if callable(response) else response)])

    def finish(_):
        return call('finish_task', dict(intent='analysis', metric_refs=[dict(
            analysis_id=next(iter(store._index('analyses'))), metric_key='amount_' + operation)]))

    plan = PlanSpec(goal=task.request, nodes=[
        PlanNode(node_id='compute', role='analyst', instruction=task.request, acceptance='Registered requested metric'),
        PlanNode(node_id='verify', role='verifier', instruction='Check input and metric evidence',
                 depends_on=['compute'], acceptance='Hard rules and requested scope pass')])
    main = [call('perform_task', dict(kind='analysis', request=task.request)), finish]
    agents = {
        'main': Scripted(responses=main),
        'planner': Scripted(responses=[call('submit_plan', {'plan': plan.model_dump()})]),
        'analyst': Scripted(responses=[call('analyze_dataset', dict(file_id=fid, operation='aggregate',
            aggregations={'amount': operation})), call('finish_analysis', {})]),
        'verifier': Scripted(responses=[call('read_workflow_evidence', {}),
            call('submit_verification', {'result': {'passed': True}})]),
    }
    return lambda _, role: agents[role]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true')
    parser.add_argument('--variant', choices=['legacy', 'dag'], default='dag')
    parser.add_argument('--max-cases', type=int, default=5)
    parser.add_argument('--repetitions', type=int, default=1)
    parser.add_argument('--max-calls', type=int, default=12, help='Per-task provider/application attempt cap')
    parser.add_argument('--max-token-budget', type=int, default=160000, help='Per-task actual/estimated Token budget')
    args = parser.parse_args()
    if not 1 <= args.max_cases <= len(CASES) or not 1 <= args.repetitions <= 3 or args.max_calls < 1:
        parser.error('Use 1..5 cases, 1..3 repetitions and a positive call budget')
    from src.agents import run_task
    from src.workflows.budget import WorkflowBudget
    from src.build_info import source_fingerprint
    from src.telemetry import summarize_task
    run_id = new_id()
    destination = ROOT / '.runtime' / 'workflow-evaluations' / run_id
    destination.mkdir(parents=True)
    source = get_settings() if args.live else Settings(workspace=destination / 'config', _env_file=None)
    if args.live and not source.api_key.get_secret_value():
        parser.error('Configure a provider API key before --live')
    manifest = dict(run_id=run_id, created_at=utcnow(), variant=args.variant,
        scope='live_synthetic_file_tasks' if args.live else 'scripted_component_contracts_not_llm_accuracy',
        implementation_fingerprint=source_fingerprint(),
        dataset_fingerprint=hashlib.sha256(json.dumps(VALUES).encode()).hexdigest(),
        model_names={p: getattr(source, p + '_model') for p in ('main', 'analyst', 'report')},
        max_calls_per_task=args.max_calls, token_budget_per_task=args.max_token_budget,
        case_ids=[case['id'] for case in CASES[:args.max_cases]], repetitions=args.repetitions)
    (destination / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    results = []
    for repetition in range(args.repetitions):
        for case in CASES[:args.max_cases]:
            workspace = destination / f'{repetition}-{case["id"]}'
            config = source.model_dump()
            config.update(workspace=workspace, platform_enabled=False, db_enabled=False, embedding_backend='local',
                          workflow_v2_enabled=args.variant == 'dag', model_streaming_enabled=False,
                          workflow_max_model_calls=args.max_calls, workflow_token_budget=args.max_token_budget)
            store = Store(Settings(**config, _env_file=None))
            sid = store.new_session('Isolated workflow comparison')['session_id']
            data = workspace / 'KB' / 'sales.csv'
            data.write_text('amount\n' + '\n'.join(map(str, VALUES)) + '\n', encoding='utf-8')
            fid = store.register_file(data, data.name, None, source='kb')['file_id']
            task = TaskSpec(session_id=sid, request=case['request'], file_ids=[fid])
            store.create_task(task)
            store.update_task(task.task_id, status='running', started_at=utcnow())
            factory = None if args.live else scripted_factory(store, task, fid, case['op'], args.variant)
            started = time.perf_counter()
            # Both variants receive the same task budget, including all roles.
            result = run_task(task, store, lambda kind, message='', **kw: store.add_event(task.task_id, kind, message, **kw),
                              lambda: time.perf_counter() - started > 300, model_factory=factory,
                              budget=WorkflowBudget(args.max_calls, args.max_token_budget, store.settings.max_tool_calls))
            actual = [store.get_analysis(aid, sid).metrics.get('amount_' + case['op'])
                      for aid in result.get('analysis_ids', [])]
            expected = ORACLES[case['op']](VALUES)
            passed = result['status'] == 'completed' and any(
                value is not None and abs(float(value) - expected) <= max(1e-8, abs(expected) * 1e-8) for value in actual)
            store.update_task(task.task_id, status='succeeded' if result['status'] == 'completed' else 'failed',
                              result=result, final_response=result.get('final_response'), finished_at=utcnow())
            row = dict(case_id=case['id'], repetition=repetition, family=case['family'], passed=passed,
                status=result['status'], expected=expected, actual=actual, latency_seconds=time.perf_counter()-started,
                telemetry=summarize_task(store.get_task(task.task_id), store.list_events(task.task_id), settings=store.settings))
            results.append(row)
            with (destination / 'case_results.jsonl').open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(row, ensure_ascii=False) + '\n')
            print(f'{case["id"]} #{repetition + 1}: {"PASS" if passed else "FAIL"}', flush=True)
    summary = dict(scope=manifest['scope'], variant=args.variant, cases=len(results),
                   passed=sum(x['passed'] for x in results), failed=sum(not x['passed'] for x in results))
    (destination / 'summary.json').write_text(json.dumps(summary, indent=2), encoding='utf-8')
    print(json.dumps(summary, indent=2))
    print('Evidence directory:', destination)
    raise SystemExit(0 if all(x['passed'] for x in results) else 1)


if __name__ == '__main__':
    main()
