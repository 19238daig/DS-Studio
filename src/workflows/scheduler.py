"""Bounded DAG execution with isolated callbacks and durable node boundaries."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
import copy
import time

from src.schemas import new_id, utcnow
from src.storage import StoreError
from .contracts import NodeResult, PlanSpec, validate_plan
from .persistence import GRAPH_VERSION, evidence, fingerprint, load_parent, save


class WorkflowScheduler:
    def __init__(self, runtime, plan: PlanSpec, runner, *, kind='analysis'):
        self.runtime, self.plan, self.runner = runtime, plan, runner
        self.kind = kind
        settings = runtime.store.settings
        self.parallel = getattr(settings, 'workflow_max_parallel', 2)
        self.max_attempts = getattr(settings, 'workflow_node_attempts', 2)
        effective_task = runtime.task.model_copy(update={'analysis_ids': list(dict.fromkeys(
            [*runtime.task.analysis_ids, *getattr(runtime, 'workflow_input_analysis_ids', [])]))})
        validate_plan(plan, effective_task, kind=kind,
                      max_nodes=getattr(settings, 'workflow_max_nodes', 8),
                      profile=getattr(settings, 'workflow_role_profile', 'seven'))
        digest = fingerprint(runtime)
        self.ledger = dict(graph_version=GRAPH_VERSION, task_id=runtime.task.task_id,
                           fingerprint=digest, plan=plan.model_dump(), status='running',
                           started_at=utcnow(), nodes={n.node_id: dict(status='pending', attempts=[])
                                                     for n in plan.nodes})
        parent = load_parent(runtime, digest)
        from .checkpoints import thread_key
        self.ledger['checkpoint_thread'] = thread_key(runtime, digest, parent)
        self.ledger['checkpoint_backend'] = getattr(settings, 'workflow_checkpoint_backend', 'sqlite')
        if parent and parent['plan'] == self.ledger['plan']:
            # Verification and publication always re-run. Reuse only evidence
            # that remains authorized under the new task and current hashes.
            ordered = sorted(plan.nodes, key=lambda n: len(plan.ancestors(n.node_id)))
            for node in ordered:
                old = parent['nodes'].get(node.node_id, {})
                if parent['task_id'] == runtime.task.task_id:
                    previous_attempts = copy.deepcopy(old.get('attempts', []))
                    for attempt in previous_attempts:
                        if attempt.get('status') == 'running':
                            attempt.update(status='interrupted', finished_at=utcnow())
                    self.ledger['nodes'][node.node_id]['attempts'] = previous_attempts
                if old.get('status') != 'succeeded' or node.role in {'verifier', 'report_designer'}:
                    continue
                if not all(self.ledger['nodes'][dep]['status'] == 'succeeded'
                           for dep in plan.ancestors(node.node_id)):
                    continue
                try:
                    result = NodeResult.model_validate(old['result'])
                    evidence(runtime, result.analysis_ids)
                    self._references(result.references)
                except (StoreError, ValueError, OSError):
                    continue
                self.ledger['nodes'][node.node_id] = dict(status='succeeded', result=result.model_dump(),
                    attempts=copy.deepcopy(old.get('attempts', [])), reused_from=parent['task_id'])
        save(runtime, self.ledger)

    def _references(self, references):
        for ref in references:
            record = self.runtime.store.get_file(ref['file_id'], self.runtime.task.session_id)
            self.runtime.store.resolve_file(ref['file_id'], self.runtime.task.session_id)
            if record['hash'] != ref['source_hash']:
                raise StoreError('检索引用版本已变化。', 409, 'stale_reference')
            legal = {x['file_id'] for x in self.runtime.store.list_files(self.runtime.task.session_id)}
            if ref['file_id'] not in legal:
                raise StoreError('检索引用不在当前授权范围。', 403, 'reference_not_authorized')

    def _attempts(self, node_id):
        return sum(a.get('task_id') == self.runtime.task.task_id
                   for a in self.ledger['nodes'][node_id]['attempts'])

    def _inputs(self, node):
        return {key: NodeResult.model_validate(self.ledger['nodes'][key]['result'])
                for key in self.plan.ancestors(node.node_id)}

    def _repair(self, node, result):
        review = result.verification
        if review is None or review.passed:
            return False
        if review.requires_clarification:
            self.runtime.clarification = '\n'.join(i.message for i in review.issues)[:2000]
            self.ledger['status'] = 'waiting_user'
            return False
        targets = set(review.repair_targets)
        if not targets or not targets <= self.plan.ancestors(node.node_id):
            raise StoreError('校验失败且没有合法的定点修复目标。', 422, 'verification_failed')
        for target in targets:
            if self._attempts(target) >= self.max_attempts:
                raise StoreError('节点修复次数已达上限。', 422, 'workflow_repair_limit')
        for candidate in self.plan.nodes:
            if candidate.node_id in targets or self.plan.ancestors(candidate.node_id) & targets:
                state = self.ledger['nodes'][candidate.node_id]
                state.update(status='pending', repair_feedback=review.model_dump())
                state.pop('result', None)
        self.runtime.event('repair_requested', '校验未通过，仅重试目标及受影响后继',
                           node_id=node.node_id, target_nodes=sorted(targets))
        return True

    def wave(self):
        self.runtime.check()
        ready = [n for n in self.plan.nodes if self.ledger['nodes'][n.node_id]['status'] == 'pending'
                 and all(self.ledger['nodes'][d]['status'] == 'succeeded' for d in n.depends_on)]
        if not ready:
            if all(x['status'] == 'succeeded' for x in self.ledger['nodes'].values()):
                self.ledger['status'] = 'succeeded'
                return
            raise StoreError('工作流没有可执行节点。', 409, 'workflow_blocked')
        ready = ready[:self.parallel]
        with ThreadPoolExecutor(max_workers=self.parallel, thread_name_prefix='ds-node') as pool:
            futures = {}
            for node in ready:
                if self._attempts(node.node_id) >= self.max_attempts:
                    raise StoreError('节点尝试次数已达上限。', 422, 'workflow_attempt_limit')
                state = self.ledger['nodes'][node.node_id]
                attempt = dict(attempt_id=new_id(), task_id=self.runtime.task.task_id,
                               started_at=utcnow(), status='running')
                if self.runtime.store.lease:
                    attempt.update(lease_owner=self.runtime.store.lease.owner,
                                   fencing_token=self.runtime.store.lease.token)
                state.update(status='running')
                state['attempts'].append(attempt)
                save(self.runtime, self.ledger)
                self.runtime.event('node_started', '开始执行工作流节点', node_id=node.node_id,
                                   role=node.role, attempt_id=attempt['attempt_id'])
                inputs = self._inputs(node)
                feedback = copy.deepcopy(state.get('repair_feedback'))
                context = copy_context()  # one Context per concurrently running thread
                futures[pool.submit(context.run, self.runner, node, inputs, feedback)] = (node, attempt, time.monotonic())
            first_error = None
            for future in as_completed(futures):
                node, attempt, started = futures[future]
                state = self.ledger['nodes'][node.node_id]
                try:
                    result = NodeResult.model_validate(future.result())
                    self.runtime.check()
                    if time.monotonic() - started > node.timeout_s:
                        raise TimeoutError('节点超过配置时限')
                    evidence(self.runtime, result.analysis_ids)
                    self._references(result.references)
                    if node.role == 'verifier' and result.verification is None:
                        raise StoreError('校验节点缺少类型化结论。', 422, 'missing_verification')
                    if node.role in {'sql_analyst', 'analyst'} and not result.analysis_ids and not result.question:
                        raise StoreError('分析节点未登记有效结果。', 422, 'missing_node_output')
                    if node.role == 'report_designer' and not result.report_ids and not result.question:
                        raise StoreError('报告节点未登记产物。', 422, 'missing_node_output')
                    state.update(status='succeeded', result=result.model_dump())
                    attempt.update(status='succeeded', finished_at=utcnow())
                    if result.question:
                        self.runtime.clarification = result.question
                        self.ledger['status'] = 'waiting_user'
                    if node.role == 'verifier':
                        self._repair(node, result)
                    self.runtime.event('node_finished', '工作流节点已保存', node_id=node.node_id,
                                       role=node.role, attempt_id=attempt['attempt_id'],
                                       duration_seconds=round(time.monotonic() - started, 3))
                except Exception as exc:
                    from src.secrets_text import redact_text
                    reason = redact_text(exc, self.runtime.store.settings, limit=1000)
                    state.update(status='failed', error=reason)
                    attempt.update(status='failed', error=reason, finished_at=utcnow())
                    self.runtime.event('node_failed', reason, node_id=node.node_id, role=node.role,
                                       attempt_id=attempt['attempt_id'], code=getattr(exc, 'code', type(exc).__name__))
                    first_error = first_error or exc
                finally:
                    save(self.runtime, self.ledger)
            if first_error:
                raise first_error

    def run(self):
        # LangGraph owns the bounded outer loop; the application ledger owns
        # immutable business outputs and recovery across linked task attempts.
        from langgraph.graph import END, START, StateGraph
        from typing import TypedDict

        class Cursor(TypedDict):
            done: bool
            ledger: dict

        def advance(state):
            self.wave()
            return {'done': self.ledger['status'] != 'running', 'ledger': copy.deepcopy(self.ledger)}

        graph = StateGraph(Cursor)
        graph.add_node('schedule_wave', advance)
        graph.add_edge(START, 'schedule_wave')
        graph.add_conditional_edges('schedule_wave', lambda s: END if s['done'] else 'schedule_wave')
        try:
            from .checkpoints import open_saver
            with open_saver(self.runtime) as saver:
                compiled = graph.compile(checkpointer=saver)
                config = {'recursion_limit': 64, 'configurable': {'thread_id': self.ledger['checkpoint_thread']}}
                snapshot = compiled.get_state(config) if saver else None
                # An interrupted native graph resumes its pending scheduler
                # step. The freshly authorized application ledger is still the
                # authority for reusable outputs and invalidated descendants.
                inputs = None if snapshot and snapshot.next else {'done': False, 'ledger': self.ledger}
                compiled.invoke(inputs, config)
        except BaseException:
            self.ledger['status'] = 'interrupted' if self.runtime.cancel_check() else 'failed'
            for state in self.ledger['nodes'].values():
                if state['status'] == 'running':
                    state['status'] = self.ledger['status']
                    state['attempts'][-1].update(status=self.ledger['status'], finished_at=utcnow())
            save(self.runtime, self.ledger)
            raise
        save(self.runtime, self.ledger)
        return copy.deepcopy(self.ledger)
