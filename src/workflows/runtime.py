"""Seven-role adapter reusing existing authorization, tools and report delivery."""
import json
import time
from pathlib import Path

from langchain.agents import create_agent
from langchain_core.messages import HumanMessage
from langchain_core.tools import tool

from src.roles.registry import select_tools
from src.storage import StoreError
from .contracts import NodeResult, PlanSpec, VerificationResult, validate_plan
from .persistence import GRAPH_VERSION, evidence, fingerprint, load_parent
from .scheduler import WorkflowScheduler
from .verification import check_evidence

PROMPTS = Path(__file__).resolve().parents[2] / 'config' / 'prompts'


def isolated_runtime(parent, role, analysis_ids=(), *, node=None):
    from src.agents import TaskRuntime
    parent.check()
    deadline = time.monotonic() + (node.timeout_s if node else 120)

    def check_cancel():
        if parent.cancel_check():
            return True
        if time.monotonic() > deadline:
            raise TimeoutError('节点超过配置时限')
        return False

    def event(kind='progress', message='', **details):
        if details.get('role') in {'analyst', 'main'}:
            details['role'] = role
        if node:
            details['node_id'] = node.node_id
        return parent.event(kind, message, **details)

    # Same task owns durable artifacts, separate runtimes own all mutable
    # role/tool state. The selected sources are never expanded by the plan.
    spec = parent.task.model_copy(update={'analysis_ids': list(dict.fromkeys(analysis_ids))})
    child = TaskRuntime(spec, parent.store, event, check_cancel)
    child.workflow_budget = parent.workflow_budget
    child.workflow_deadline = getattr(parent, 'workflow_deadline', None)
    child.allowed_analysis_ids = list(dict.fromkeys(analysis_ids))
    child.prior_reports = []
    child.workflow_node_role = role
    child.workflow_active = True
    child.model_factory = parent.model_factory
    child.node_payload = None
    return child


def invoke_role(runtime, role, text, extra_tools=()):
    from src.agents import BoundaryMiddleware, analyst_tools, build_agents, common_tools, _invoke_agent
    if role in {'analyst', 'report_designer'}:
        runtime.agents = build_agents(runtime, model_factory=runtime.model_factory)
    else:
        candidates = common_tools(runtime, role)
        if role == 'sql_analyst':
            candidates += analyst_tools(runtime)
        candidates += list(extra_tools)
        graph = create_agent(model=runtime.model_factory(runtime.store.settings, role),
            tools=select_tools(role, candidates), system_prompt=(PROMPTS / (role + '.txt')).read_text(encoding='utf-8'),
            middleware=[BoundaryMiddleware(runtime, role)], name=role)
        runtime.agents = {role: graph}
    state = _invoke_agent(runtime, role, {'messages': [HumanMessage(content=text)]})
    if (role in {'planner', 'retriever', 'verifier'} and runtime.node_payload is None
            and not runtime.clarification):
        required = {'planner': 'submit_plan', 'retriever': 'finish_retrieval',
                    'verifier': 'submit_verification'}[role]
        # One bounded continuation preserves the observations already obtained.
        # A prose answer never substitutes for a validated structured result.
        _invoke_agent(runtime, role, {'messages': [*state['messages'], HumanMessage(content=
            f'No structured node result was saved. Call {required} now using the evidence already read. '
            'Do not repeat your analysis in prose. If necessary information is missing, call ask_user.')]})
    runtime.check()


def create_plan(parent, kind, request, analysis_ids):
    child = isolated_runtime(parent, 'planner', analysis_ids)

    @tool
    def submit_plan(plan: PlanSpec) -> dict:
        """Submit the complete bounded DAG; only authorized refs and registered roles are accepted."""
        def submit():
            validate_plan(plan, child.task, kind=kind, max_nodes=parent.store.settings.workflow_max_nodes,
                          profile=parent.store.settings.workflow_role_profile)
            child.node_payload = plan.model_dump()
            return {'status': 'plan_accepted'}
        return child.safe(submit)

    context = dict(original_request=parent.task.request, delegated_request=request, kind=kind,
        allowed_roles=(['analyst', 'verifier', 'report_designer'] if parent.store.settings.workflow_role_profile == 'five'
                       else ['retriever', 'sql_analyst', 'analyst', 'verifier', 'report_designer']),
        selected_file_refs=[f'file:{x}' for x in parent.task.file_ids],
        selected_database_refs=[f'source:{x}' for x in parent.task.database_source_ids],
        selected_database_tables=parent.task.database_tables,
        available_analysis_refs=[f'analysis:{x}' for x in analysis_ids],
        expected_outputs=parent.task.expected_outputs)
    parent.event('agent_assigned', '复杂任务交任务规划专家拆解', role='main', target='planner')
    invoke_role(child, 'planner', json.dumps(context, ensure_ascii=False), [submit_plan])
    if child.clarification:
        parent.clarification = child.clarification
        return None
    if child.node_payload is None:
        raise StoreError('规划专家未提交有效任务图。', 422, 'missing_plan')
    return PlanSpec.model_validate(child.node_payload)


def execute_node(parent, node, inputs, feedback):
    from src.agents import _validation_boundary
    ids = list(dict.fromkeys([*parent.task.analysis_ids, *getattr(parent, 'workflow_input_analysis_ids', []),
        *(aid for value in inputs.values() for aid in value.analysis_ids)]))
    child = isolated_runtime(parent, node.role, ids, node=node)
    context = dict(original_request=parent.task.request, node=node.model_dump(),
                   upstream={key: value.model_dump() for key, value in inputs.items()},
                   repair_feedback=feedback, expected_outputs=parent.task.expected_outputs)
    extra = []
    if node.role == 'retriever':
        found = {}

        @tool
        def kb_semantic_search(query: str) -> dict:
            """Search authorized KB chunks; returned chunk IDs may be submitted as citations."""
            def search():
                items = child.kb.semantic_search(child.task.session_id, query, limit=6)
                safe = []
                for item in items:
                    key = item['chunk_id']
                    ref = dict(chunk_id=key, file_id=item['file_id'], source_hash=item['hash'],
                               location=item['location'], text=item['text'][:1000])
                    found[key] = ref
                    safe.append(ref)
                return {'items': safe}
            return child.safe(search)

        @tool
        def finish_retrieval(chunk_ids: list[str]) -> dict:
            """Finish retrieval with only chunk IDs actually returned by this node; empty means no support."""
            def finish():
                if len(chunk_ids) > 20 or any(key not in found for key in chunk_ids):
                    raise StoreError('引用必须来自本节点实际检索结果。', 422, 'invalid_reference')
                child.node_payload = NodeResult(references=[found[key] for key in dict.fromkeys(chunk_ids)]).model_dump()
                return {'status': 'references_saved'}
            return child.safe(finish)

        extra = [kb_semantic_search, finish_retrieval]
    if node.role == 'verifier':
        hard = check_evidence(child, ids)

        @tool
        def read_workflow_evidence() -> dict:
            """Read actual registered metrics, definitions, source hashes and hard-rule results."""
            return child.safe(lambda: dict(evidence=evidence(child, ids), hard_checks=hard.model_dump(),
                                          original_request=parent.task.request,
                                          upstream={key: value.model_dump() for key, value in inputs.items()}))

        @tool
        def submit_verification(result: VerificationResult) -> dict:
            """Submit evidence-based review. Failed hard rules cannot be overridden."""
            def finish():
                if result.passed and not hard.passed:
                    raise StoreError('应用硬校验未通过，不能发布通过结论。', 422, 'hard_verification_failed')
                if not set(result.repair_targets) <= set(inputs):
                    raise StoreError('只能修复本节点的合法上游。', 422, 'invalid_repair_target')
                if any(issue.node_id is not None and issue.node_id not in inputs for issue in result.issues):
                    raise StoreError('问题节点不在合法上游。', 422, 'invalid_issue_target')
                child.node_payload = NodeResult(verification=result).model_dump()
                return {'status': 'verification_saved'}
            return child.safe(finish)

        extra = [read_workflow_evidence, submit_verification]
        context['hard_checks'] = hard.model_dump()
    if node.role == 'report_designer':
        # Check again immediately before any publication, not just at the
        # previous verifier node. The model cannot bypass this boundary.
        hard = check_evidence(child, ids)
        reviews = [value.verification for value in inputs.values() if value.verification]
        if not hard.passed or not reviews or not all(r.passed for r in reviews):
            raise StoreError('报告发布前校验未通过。', 422, 'hard_verification_failed')
    from src.tracing import current_span
    with current_span(child.store.settings, 'workflow.node', attributes={
            'node_id': node.node_id, 'role': node.role, 'task_id': parent.task.task_id}), \
            _validation_boundary(child.store, child.task):
        invoke_role(child, node.role, json.dumps(context, ensure_ascii=False), extra)
    if child.clarification:
        return NodeResult(question=child.clarification)
    if child.node_payload is not None:
        return NodeResult.model_validate(child.node_payload)
    if child.analysis_failure:
        raise StoreError(child.analysis_failure, 422, 'analysis_failed')
    if node.role in {'retriever', 'verifier'}:
        raise StoreError('专家未提交类型化节点结果。', 422, 'missing_node_output')
    # Only IDs registered through application tools are accepted; model prose
    # is never interpreted as an analysis or a report filename.
    return NodeResult(analysis_ids=child.analyses, report_ids=child.reports, references=child.retrieved_references)


def perform_workflow(parent, kind, request, analysis_ids=None):
    # A coordinator may delegate the analysis phase first. The DAG still owns
    # the original task's complete report delivery, including its verifier.
    if parent.report_required():
        kind = 'report'
    if getattr(parent, 'workflow_v2_outcome', None) is not None:
        return parent.workflow_v2_outcome
    parent.workflow_active = True
    ids = list(dict.fromkeys([*parent.task.analysis_ids, *(analysis_ids or []), *parent.analyses]))
    parent.workflow_input_analysis_ids = ids
    for aid in ids:
        parent.authorize_analysis(aid)
    try:
        previous = load_parent(parent, fingerprint(parent))
        plan = PlanSpec.model_validate(previous['plan']) if previous else create_plan(parent, kind, request, ids)
        if plan is None:
            return {'status': 'waiting_user', 'question': parent.clarification}
        parent.event('workflow_planned', '任务图已通过权限、依赖和预算检查', role='planner',
                     graph_version=GRAPH_VERSION, node_count=len(plan.nodes))
        scheduler = WorkflowScheduler(parent, plan,
            lambda node, inputs, feedback: execute_node(parent, node, inputs, feedback), kind=kind)
        ledger = scheduler.run()
        if ledger['status'] == 'waiting_user':
            result = {'status': 'waiting_user', 'question': parent.clarification}
        else:
            produced, reports = [], []
            for state in ledger['nodes'].values():
                output = NodeResult.model_validate(state['result'])
                produced.extend(output.analysis_ids)
                reports.extend(output.report_ids)
            evidence(parent, produced)
            parent.analyses = list(dict.fromkeys([*parent.analyses, *produced]))
            parent.reports = list(dict.fromkeys([*parent.reports, *reports]))
            parent.retrieved_references = [ref for state in ledger['nodes'].values()
                for ref in state['result'].get('references', [])][:20]
            parent.report_analysis_ids = list(dict.fromkeys([*ids, *produced])) if reports else []
            result = {'status': 'completed' if reports else 'analysis_ready',
                      'analysis_ids': parent.analyses, 'report_ids': parent.reports,
                      'message': 'All planned analyses passed verification; bind requested metrics to finish.'}
        parent.workflow_v2_outcome = result
        return result
    except InterruptedError:
        raise
    except Exception as exc:
        from src.secrets_text import redact_text
        reason = redact_text(exc, parent.store.settings, limit=1000)
        parent.analysis_failure = reason
        parent.workflow_v2_outcome = {'status': 'failed', 'message': reason}
        raise
