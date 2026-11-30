"""Workspace release lifecycle and authorization shared by API and Worker."""
from datetime import datetime
from zoneinfo import ZoneInfo

from src.platform_db import actor_context, workspace_context
from src.schemas import utcnow
from src.semantic_catalog import builtin_bundle, digest
from src.storage import StoreError, identifier


REVIEW_ROLES = {'business_owner', 'data_steward'}


def workspace_id():
    return (workspace_context.get() or {}).get('id', 'default')


class SemanticGovernance:
    def __init__(self, store):
        self.store = store
        self.path = f'state/indexes/semantic/{identifier(workspace_id())}.json'

    def state(self):
        return self.store.read_json(self.path, {'active': None, 'roles': {}, 'releases': {}, 'audit': []})

    def require_visible(self):
        scope = workspace_context.get()
        if self.store.platform and (not scope or 'olist' not in scope.get('sources', [])):
            raise StoreError('当前工作空间未获准查看 Olist 业务口径。', 403, 'source_not_granted')

    def active(self):
        state = self.state()
        return self._release(state, state['active']) if state['active'] else builtin_bundle()

    def _release(self, state, rid, *, for_execution=True):
        record = state['releases'].get(rid)
        if not record or not record.get('published_at'):
            raise StoreError('口径版本未发布。', 409, 'semantic_release_unavailable')
        if for_execution and record.get('revoked_at'):
            raise StoreError('该口径版本已撤回，请重新选择当前有效版本。', 409, 'semantic_release_revoked')
        bundle = record['bundle']
        if digest(bundle) != record['sha256']:
            raise StoreError('口径发布包校验失败。', 409, 'semantic_release_changed')
        return bundle

    def task_bundle(self, task, *, check_actor=False):
        pinned = task.constraints.get('semantic_release')
        state = self.state()
        if not pinned:
            if state.get('enforced') and 'olist' in task.database_source_ids:
                raise StoreError('此任务早于口径启用，请重新提交以固定版本。', 409, 'semantic_release_required')
            return builtin_bundle()
        if pinned['workspace_id'] != workspace_id():
            raise StoreError('口径计划不属于本工作空间。', 403, 'semantic_workspace_mismatch')
        bundle = builtin_bundle() if pinned['id'] == builtin_bundle()['id'] else self._release(state, pinned['id'])
        if digest(bundle) != pinned['sha256']:
            raise StoreError('提交时的口径版本不可用。', 409, 'semantic_release_changed')
        if check_actor and pinned.get('actor_id'):
            self.check_membership(pinned['actor_id'], writable=True)
        return bundle

    def check_membership(self, user_id, *, writable=False):
        if not self.store.platform:
            return
        membership = next((w for w in self.store.platform.workspaces(user_id) if w['id'] == workspace_id()), None)
        if not membership or 'olist' not in membership['sources'] or (writable and membership['role'] == 'viewer'):
            raise StoreError('当前成员已无 Olist 查询授权。', 403, 'semantic_source_revoked')

    def pin(self, task, *, submitter_id=None):
        if 'olist' not in task.database_source_ids:
            return task
        state = self.state()
        rid = state['active']
        if not rid and not state.get('enforced'):
            return task
        if not rid:
            # Permit a display-only revision to reuse unaffected history.
            if task.constraints.get('report_revision'):
                return task
            raise StoreError('认证查询已暂停，等待有效口径发布。', 409, 'semantic_release_unavailable')
        self.require_visible()
        bundle = self._release(state, rid)
        who = submitter_id or (actor_context.get() or {}).get('id')
        if self.store.platform and not who:
            raise StoreError('认证查询需可追踪的提交身份。', 403, 'semantic_actor_required')
        if submitter_id:
            self.check_membership(submitter_id, writable=True)
        basis = datetime.now(ZoneInfo(bundle['ontology']['timezone'])).date().isoformat()
        return task.model_copy(update={'constraints': {**task.constraints, 'semantic_release': dict(
            id=rid, sha256=digest(bundle), workspace_id=workspace_id(), actor_id=who, reference_date=basis)}})

    def require_compiled(self, task, source_id, semantic):
        if source_id != 'olist':
            return
        pinned = task.constraints.get('semantic_release')
        state = self.state()
        if pinned:
            bundle = self.task_bundle(task, check_actor=True)
            if not semantic or semantic['release_sha256'] != digest(bundle):
                raise StoreError('认证数据源只能通过指标口径查询。', 403, 'semantic_query_required')
        elif state.get('enforced'):
            raise StoreError('请在有效口径下重新提交查询。', 409, 'semantic_release_required')

    def change(self, action, *, release_id=None, user_id=None, review_role=None, session_id=None, document_references=None):
        self.require_visible()
        actor = actor_context.get()
        if not self.store.platform or not actor:
            raise StoreError('口径维护需要已认证的平台账号。', 403, 'semantic_reviewer_required')
        uid = actor['id']
        self.check_membership(uid, writable=True)
        with self.store.lock:
            state = self.state()
            if action == 'assign':
                if not actor.get('platform_admin') or review_role not in REVIEW_ROLES or not user_id:
                    raise StoreError('需要平台管理员分配明确的审核角色。', 403, 'semantic_reviewer_required')
                self.check_membership(user_id, writable=True)
                other = state['roles'].get(user_id)
                if other and other != review_role:
                    raise StoreError('同一账号不可兼任两个审核角色。', 409, 'semantic_separation_required')
                state['roles'][user_id] = review_role
            elif action == 'draft':
                if state['roles'].get(uid) not in REVIEW_ROLES:
                    raise StoreError('仅口径审核角色可提交发布草稿。', 403, 'semantic_reviewer_required')
                release_id = identifier(release_id or '')
                if release_id == builtin_bundle()['id'] or release_id in state['releases']:
                    raise StoreError('该口径版本标识已使用。', 409, 'semantic_release_conflict')
                from src.file_domains import packaged_contracts
                bundle = {**builtin_bundle(), 'id': release_id, 'file_domains': packaged_contracts()}
                if document_references:
                    from src.semantic_graph import bind_documents
                    bundle['documents'] = bind_documents(self.store, bundle, session_id, document_references)
                state['releases'][release_id] = dict(bundle=bundle, sha256=digest(bundle),
                    author=uid, approvals={}, created_at=utcnow())
            else:
                release_id = identifier(release_id or '')
                record = state['releases'].get(release_id)
                if not record or record.get('revoked_at'):
                    raise StoreError('找不到可操作的口径版本。', 404, 'semantic_release_unavailable')
                role = state['roles'].get(uid)
                if action == 'approve':
                    if role not in REVIEW_ROLES or uid == record['author'] or record.get('published_at'):
                        raise StoreError('需要独立审核者批准尚未发布的版本。', 403, 'semantic_separation_required')
                    record['approvals'][role] = {'user_id': uid, 'sha256': record['sha256'], 'at': utcnow()}
                elif action in {'activate', 'revoke'}:
                    if not actor.get('platform_admin') or uid == record['author']:
                        raise StoreError('需要独立于草稿作者的平台管理员。', 403, 'semantic_separation_required')
                    if action == 'activate':
                        approvals = record['approvals']
                        if (set(approvals) != REVIEW_ROLES or len({a['user_id'] for a in approvals.values()}) != 2
                            or any(state['roles'].get(a['user_id']) != r or a['sha256'] != record['sha256']
                                   for r, a in approvals.items())):
                            raise StoreError('需要两个独立角色审核同一发布包。', 409, 'semantic_approval_required')
                        for approval in approvals.values():
                            self.check_membership(approval['user_id'], writable=True)
                        from src.semantic_graph import definition_graph, document_available
                        from src.database import DatabaseService
                        from src.database.query import check_semantic_mapping
                        from src.semantic_query import SemanticQuery, compile_query
                        bundle = record['bundle']
                        if digest(bundle) != record['sha256']:
                            raise StoreError('草稿内容已改变，请提交新版本。', 409, 'semantic_release_changed')
                        if not record.get('published_at') and any(
                            not document_available(self.store, document) for document in bundle.get('documents', [])
                        ):
                            raise StoreError('口径依据已变化，请重新绑定文档并审核。', 409, 'semantic_document_changed')
                        compiled = compile_query(SemanticQuery(metric_ids=list(bundle['metrics']),
                            dimensions=list(bundle['ontology']['dimensions'])), bundle)
                        check_semantic_mapping(DatabaseService(self.store).catalog('olist'), compiled)
                        record['graph'] = definition_graph(bundle)
                        record.setdefault('published_at', utcnow())
                        state['active'] = release_id
                        state['enforced'] = True
                        if 'file_domains' in bundle:
                            state['file_domains_enforced'] = True
                    elif not record.get('published_at'):
                        raise StoreError('草稿无需撤回。', 409, 'semantic_release_unavailable')
                    else:
                        record['revoked_at'] = utcnow()
                        if state['active'] == release_id:
                            state['active'] = None
                else:
                    raise StoreError('未知口径维护操作。', 422, 'invalid_semantic_action')
            state['audit'].append(dict(action=action, actor_id=uid, release_id=release_id,
                                       user_id=user_id, review_role=review_role, at=utcnow()))
            self.store.write_json(self.path, state)
        return self.overview()

    def overview(self):
        self.require_visible()
        state = self.state()
        actor = actor_context.get() or {}
        role = state['roles'].get(actor.get('id'))
        return dict(active=state['active'], enforced=state.get('enforced', False),
            review_role=role, can_administer=bool(actor.get('platform_admin')),
            releases=[dict(id=rid, sha256=r['sha256'], published_at=r.get('published_at'),
                           revoked_at=r.get('revoked_at'), approved_roles=sorted(r['approvals']))
                      for rid, r in state['releases'].items() if r.get('published_at') or role or actor.get('platform_admin')],
            audit=state['audit'][-100:] if role or actor.get('platform_admin') else [])
