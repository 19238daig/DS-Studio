import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, Button, Form, Input, Select, Space, Table } from 'antd';
import { ErrorNotice, Loading } from '../../shared/ui';
import { Feishu } from './Feishu';
import { StudioMark } from '../../shared/StudioMark';
import './engineering.css';

type Identity = { enabled: boolean; user?: {username: string; platform_admin: boolean};
  workspace?: {id: string; name: string; role: string; sources: string[]};
  workspaces?: {id: string; name: string; role: string}[] };
async function auth<T>(path: string, body?: unknown): Promise<T> {
  const response = await fetch((import.meta.env.VITE_API_BASE || '/api/v1') + path, body === undefined ? { credentials: 'include' } : {
    credentials: 'include',
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify(body),
  });
  if (response.status === 204) return undefined as T;
  const data = await response.json();
  if (!response.ok) throw new Error(data.message || '操作失败');
  return data;
}
function useIdentity() {
  return useQuery({ queryKey: ['identity'], queryFn: () => auth<Identity>('/auth/me'), retry: false });
}
export function AuthGate({children}: {children: ReactNode}) {
  const status = useQuery({ queryKey:['auth-status'], queryFn:() => auth<{enabled:boolean}>('/auth/status'), retry:false });
  if (status.isPending) return <Loading />;
  if (status.error) return <ErrorNotice error={status.error} retry={() => void status.refetch()} />;
  return status.data.enabled ? <Authenticated>{children}</Authenticated> : children;
}
function Authenticated({children}: {children: ReactNode}) {
  const identity = useIdentity(), cache = useQueryClient();
  const [busy,setBusy] = useState(false), [error,setError] = useState<Error>();
  useEffect(() => {
    const expire = () => { void cache.invalidateQueries({queryKey:['identity']}); };
    window.addEventListener('ds-auth-required', expire);
    return () => window.removeEventListener('ds-auth-required', expire);
  }, [cache]);
  async function login(values: {username: string; password: string}) {
    setBusy(true); setError(undefined);
    try { await auth('/auth/login',values); cache.clear(); }
    catch(e) { setError(e as Error); } finally { setBusy(false); }
  }
  if (identity.isPending) return <Loading />;
  if (!identity.data?.user) return <main className="ds-login">
    <div>
      <header className="ds-login-header">
        <span className="ds-brand-mark"><StudioMark /></span>
        <div><h1>DS Studio</h1><p>登录数据分析工作台</p></div>
      </header>
      <Form layout="vertical" onFinish={values => void login(values)} initialValues={{username:'dell'}}>
        <Form.Item name="username" label="账号" rules={[{required:true,message:'请输入账号'}]}><Input autoComplete="username" /></Form.Item>
        <Form.Item name="password" label="密码" rules={[{required:true,message:'请输入密码'}]}><Input.Password autoComplete="current-password" /></Form.Item>
        {error && <Alert type="error" title={error.message} />}
        <Button htmlType="submit" type="primary" block loading={busy}>登录</Button>
      </Form>
      <p>首次管理员凭据保存在本机 .runtime/project-upgrade-20261104/local-owner-credentials.txt。</p>
    </div></main>;
  return children;
}
export function AccountControl() {
  const identity=useIdentity();
  if (!identity.data?.enabled || !identity.data.workspace) return null;
  const info=identity.data;
  async function change(id: string) {
    await auth('/auth/workspace',{workspace_id:id}); location.assign('/');
  }
  async function logout() {
    await auth('/auth/logout',{}); localStorage.removeItem('ds-workbench-ui'); location.assign('/');
  }
  return <div className="ds-account-control">
    <label>工作空间<Select aria-label="工作空间" value={info.workspace!.id} onChange={id => void change(id)}
      options={info.workspaces?.map(w => ({value:w.id,label:w.name}))} /></label>
    <Space><small>{info.user?.username} · {info.workspace!.role}</small><Button type="link" size="small" onClick={() => void logout()}>退出</Button></Space>
  </div>;
}
export function Accounts() {
  const identity=useIdentity(), cache=useQueryClient();
  const [error,setError]=useState<Error>(), [notice,setNotice]=useState(''),[busy,setBusy]=useState(false);
  const owner=identity.data?.workspace?.role==='owner';
  const members=useQuery({queryKey:['members',identity.data?.workspace?.id],enabled:owner,
    queryFn:() => auth<{items:{id:string;username:string;role:string}[]}>('/auth/members')});
  async function createMember(values: {username:string;password:string;role:string}) {
    setBusy(true);setError(undefined);setNotice('');
    try {await auth('/auth/members',values); await members.refetch(); setNotice('成员已创建，可用新账号登录验证权限。');}
    catch(e){setError(e as Error);}finally{setBusy(false);}
  }
  async function createWorkspace(values: {name:string;sources:string[]}) {
    setBusy(true);setError(undefined);setNotice('');
    try {await auth('/auth/workspaces',values); await cache.invalidateQueries({queryKey:['identity']}); setNotice('空间已创建，可从左侧工作空间菜单切换。');}
    catch(e){setError(e as Error);}finally{setBusy(false);}
  }
  if (!identity.data?.enabled) return <Alert type="info" title="当前为本地单用户模式" description="运行 scripts/setup_platform.py 完成 PostgreSQL 平台迁移后启用账号与工作空间。" />;
  return <>
    <h3>用户与工作空间</h3><p>会话、任务和报告按空间授权。查看者可查看已有结果；分析者可提交任务；所有者可创建成员。知识库是平台共享资料，角色记忆按工作空间隔离。</p>
    <Alert showIcon type="success" title={`当前空间：${identity.data.workspace?.name} · 角色：${identity.data.workspace?.role}`} />
    {error && <ErrorNotice error={error} />}{notice && <Alert type="success" title={notice} />}
    <Feishu key={identity.data.workspace?.id} workspace={identity.data.workspace?.id ?? ''} admin={!!identity.data.user?.platform_admin} viewer={identity.data.workspace?.role==='viewer'} />
    <h3>修改自己的密码</h3>
    <Form layout="vertical" className="ds-account-form" onFinish={async values => {
      setError(undefined);setNotice('');
      try { await auth('/auth/password',values);setNotice('密码已更新，其他登录已失效。'); }
      catch(e){setError(e as Error);}
    }}>
      <Form.Item name="current_password" label="当前密码" rules={[{required:true}]}><Input.Password autoComplete="current-password" /></Form.Item>
      <Form.Item name="new_password" label="新密码" rules={[{required:true,min:12,message:'至少 12 位'}]}><Input.Password autoComplete="new-password" /></Form.Item>
      <Button htmlType="submit">更新密码</Button>
    </Form>
    {owner && <>
      <Table rowKey="id" size="small" dataSource={members.data?.items} pagination={false}
        columns={[{title:'账号',dataIndex:'username'},{title:'角色',dataIndex:'role'}]} />
      <h3>创建成员</h3>
      <Form layout="vertical" onFinish={v => void createMember(v)} initialValues={{role:'analyst'}} className="ds-account-form">
        <Form.Item name="username" label="用户名" rules={[{required:true,pattern:/^[A-Za-z0-9_.-]{3,80}$/,message:'使用 3–80 位字母、数字、点、横线或下划线'}]}><Input autoComplete="off" /></Form.Item>
        <Form.Item name="password" label="初始密码" rules={[{required:true,min:12,message:'至少 12 位'}]}><Input.Password autoComplete="new-password" /></Form.Item>
        <Form.Item name="role" label="角色"><Select options={[{value:'analyst',label:'分析者'},{value:'viewer',label:'查看者'},{value:'owner',label:'所有者'}]} /></Form.Item>
        <Button htmlType="submit" loading={busy}>创建成员</Button>
      </Form>
      <h3>创建独立空间</h3>
      <Form layout="vertical" onFinish={v => void createWorkspace(v)} initialValues={{sources:[]}} className="ds-account-form">
        <Form.Item name="name" label="空间名称" rules={[{required:true}]}><Input /></Form.Item>
        <Form.Item name="sources" label="授权数据来源"><Select mode="multiple" options={identity.data.workspace?.sources.map(s => ({value:s,label:s}))} /></Form.Item>
        <Button htmlType="submit" loading={busy}>创建工作空间</Button>
      </Form>
    </>}
  </>;
}
