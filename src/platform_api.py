"""Cookie authentication and resource ownership at the shared HTTP boundary."""
from __future__ import annotations
import hashlib
import re
import secrets
from urllib.parse import urlsplit
from fastapi import Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb
from src.platform_db import actor_context, workspace_context, password_hash
from src.storage import StoreError

COOKIE = 'ds_session'


def task_sources_visible(record, scope=None):
    scope = workspace_context.get() if scope is None else scope
    return scope is None or set(record['spec'].get('database_source_ids', [])) <= set(scope.get('sources', []))


def trusted_origin(request):
    origin = request.headers.get('origin')
    if not origin:
        return True
    target = urlsplit(str(request.base_url))
    source = urlsplit(origin)
    if (source.scheme, source.hostname, source.port) == (target.scheme, target.hostname, target.port):
        return True
    return target.hostname in {'127.0.0.1','localhost'} and origin in {
        'http://127.0.0.1:5173','http://localhost:5173'}


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=200)


class WorkspaceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    sources: list[str] = Field(default_factory=list, max_length=10)


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=80, pattern=r'^[A-Za-z0-9_.-]+$')
    password: str = Field(min_length=12, max_length=200)
    role: str = Field(pattern=r'^(owner|analyst|viewer)$')


def register_platform(app, store):
    prefix = '/api/v1'
    db = store.platform

    @app.middleware('http')
    async def authenticate(request: Request, call_next):
        path = request.url.path
        public = {prefix + p for p in ('/health', '/ready', '/auth/status', '/auth/login')}
        if not db or not path.startswith(prefix + '/') or path in public or request.method == 'OPTIONS':
            return await call_next(request)
        actor = await __import__('asyncio').to_thread(db.user_for_token, request.cookies.get(COOKIE))
        if actor is None:
            return JSONResponse(status_code=401, content={'code': 'authentication_required', 'message': '请先登录工作台。'})
        workspaces = await __import__('asyncio').to_thread(db.workspaces, actor['id'])
        chosen = request.cookies.get('ds_workspace', 'default')
        scope = next((w for w in workspaces if w['id'] == chosen), None)
        scope = scope or (workspaces[0] if workspaces else None)
        if scope is None:
            return JSONResponse(status_code=403, content={'code': 'workspace_required', 'message': '该账号尚未加入工作空间。'})
        if request.method not in {'GET', 'HEAD', 'OPTIONS'}:
            if not trusted_origin(request):
                return JSONResponse(status_code=403, content={'code':'origin_not_allowed','message':'请求来源不匹配。'})
            if scope['role'] == 'viewer' and path not in {prefix + '/auth/logout', prefix + '/auth/workspace', prefix + '/auth/password', prefix + '/channels/feishu/binding/unbind'}:
                return JSONResponse(status_code=403, content={'code':'read_only_workspace','message':'当前角色为查看者，不能提交或修改任务。'})
        user_token, workspace_token = actor_context.set(actor), workspace_context.set(scope)
        try:
            parts = path[len(prefix):].strip('/').split('/')
            if len(parts) > 1 and parts[0] in {'sessions', 'tasks', 'artifacts'}:
                sid = parts[1]
                record = None
                if parts[0] == 'tasks':
                    record = store.get_task(parts[1])
                elif parts[0] == 'artifacts':
                    record = store.get_task(store.get_artifact(parts[1]).task_id)
                if record is not None:
                    sid = record['session_id']
                    if not task_sources_visible(record, scope):
                        raise StoreError('数据来源授权已撤销。', 403, 'source_not_granted')
                store.get_session(sid)  # Uniform 404 for cross-workspace resources.
            if path == prefix + '/kb/refresh' and not actor['platform_admin']:
                raise StoreError('共享知识库维护需要平台管理员。', 403, 'admin_required')
            return await call_next(request)
        except StoreError as exc:
            return JSONResponse(status_code=exc.status, content={'code':exc.code,'message':str(exc)})
        finally:
            workspace_context.reset(workspace_token)
            actor_context.reset(user_token)

    @app.get(prefix + '/auth/status')
    def status():
        return {'enabled': db is not None}

    @app.post(prefix + '/auth/login')
    def login(request: Request, body: Login, response: Response):
        if not db:
            raise StoreError('账号平台未启用。', 409, 'platform_disabled')
        if not trusted_origin(request):
            raise StoreError('请求来源不匹配。', 403, 'origin_not_allowed')
        token = db.login(body.username, body.password, request.client.host if request.client else '')
        if not token:
            raise StoreError('账号或密码无效，或尝试次数过多。请稍后重试。', 401, 'invalid_credentials')
        response.set_cookie(COOKIE, token, httponly=True, samesite='strict', secure=request.url.scheme == 'https', max_age=604800)
        return {'authenticated': True}

    @app.get(prefix + '/auth/me')
    def me():
        if not db:
            return {'enabled':False}
        actor = actor_context.get()
        return dict(enabled=True, user=actor, workspace=workspace_context.get(), workspaces=db.workspaces(actor['id']))

    @app.post(prefix + '/auth/logout', status_code=204)
    def logout(request: Request, response: Response):
        if db:
            with db.connection() as conn:
                conn.execute('DELETE FROM ds_platform.auth_sessions WHERE token_hash=%s',
                    (hashlib.sha256(request.cookies.get(COOKIE, '').encode()).hexdigest(),))
        response.delete_cookie(COOKIE)
        response.delete_cookie('ds_workspace')

    @app.post(prefix + '/auth/password', status_code=204)
    def change_password(body: dict, request: Request):
        from src.platform_db import password_matches
        old, new = body.get('current_password', ''), body.get('new_password', '')
        if not isinstance(new, str) or not 12 <= len(new) <= 200:
            raise StoreError('新密码须为 12–200 位。',422,'invalid_password')
        with db.connection() as conn:
            uid = actor_context.get()['id']
            encoded = conn.execute('SELECT password_hash FROM ds_platform.users WHERE id=%s',(uid,)).fetchone()[0]
            if not isinstance(old,str) or not password_matches(old, encoded):
                raise StoreError('当前密码不正确。',403,'invalid_credentials')
            conn.execute('UPDATE ds_platform.users SET password_hash=%s WHERE id=%s',(password_hash(new),uid))
            keep = hashlib.sha256(request.cookies.get(COOKIE,'').encode()).hexdigest()
            conn.execute('DELETE FROM ds_platform.auth_sessions WHERE user_id=%s AND token_hash<>%s',(uid,keep))

    @app.post(prefix + '/auth/workspace')
    def choose_workspace(body: dict, response: Response):
        actor = actor_context.get()
        allowed = db.workspaces(actor['id'])
        if body.get('workspace_id') not in {w['id'] for w in allowed}:
            raise StoreError('工作空间不存在。', 404, 'not_found')
        response.set_cookie('ds_workspace', body['workspace_id'], httponly=True, samesite='strict')
        return {'selected': body['workspace_id']}

    @app.post(prefix + '/auth/workspaces', status_code=201)
    def create_workspace(body: WorkspaceCreate):
        actor, current = actor_context.get(), workspace_context.get()
        if current['role'] != 'owner':
            raise StoreError('仅空间所有者可创建空间。',403,'owner_required')
        if set(body.sources) - set(current['sources']):
            raise StoreError('新空间不能获得超出当前空间的数据来源权限。',403,'source_not_granted')
        wid = secrets.token_hex(16)
        with db.connection() as conn:
            conn.execute('INSERT INTO ds_platform.workspaces VALUES (%s,%s,%s)', (wid,body.name,Jsonb(body.sources)))
            conn.execute('INSERT INTO ds_platform.memberships VALUES (%s,%s,\'owner\')', (wid,actor['id']))
        return {'workspace_id':wid}

    @app.get(prefix + '/auth/members')
    def members():
        scope = workspace_context.get()
        if scope['role'] != 'owner':
            raise StoreError('需要空间所有者权限。',403,'owner_required')
        with db.connection() as conn:
            return {'items':[dict(id=r[0],username=r[1],role=r[2]) for r in conn.execute(
                'SELECT u.id,u.username,m.role FROM ds_platform.memberships m JOIN ds_platform.users u ON u.id=m.user_id WHERE workspace_id=%s', (scope['id'],))]}

    @app.post(prefix + '/auth/members', status_code=201)
    def create_member(body: UserCreate):
        scope = workspace_context.get()
        if scope['role'] != 'owner':
            raise StoreError('需要空间所有者权限。',403,'owner_required')
        uid = secrets.token_hex(16)
        with db.connection() as conn:
            if conn.execute('SELECT 1 FROM ds_platform.users WHERE username=%s',(body.username,)).fetchone():
                raise StoreError('用户名已被使用。',409,'username_exists')
            conn.execute('INSERT INTO ds_platform.users(id,username,password_hash) VALUES (%s,%s,%s)',
                         (uid,body.username,password_hash(body.password)))
            conn.execute('INSERT INTO ds_platform.memberships VALUES (%s,%s,%s)', (scope['id'],uid,body.role))
        return {'user_id':uid,'username':body.username,'role':body.role}
