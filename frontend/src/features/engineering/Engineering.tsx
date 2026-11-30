import { useQuery } from '@tanstack/react-query';
import { Alert, Button, Descriptions, Input, Select, Space, Table, Tabs, Tag, Typography } from 'antd';
import { useParams } from 'react-router-dom';
import { useState } from 'react';
import { ErrorNotice, Loading, roleName } from '../../shared/ui';
import './engineering.css';
import { Accounts } from './Accounts';
import { BusinessAcceptance } from './BusinessAcceptance';
import { engineeringAPI } from './api';
import { api } from '../../shared/api/client';
import {WorkflowEvaluations} from './WorkflowEvaluations';
import { SemanticAcceptance, SemanticRelations, SemanticRun } from './Semantics';
type Capabilities = {
  retrieval: { backend: string; semantic: boolean; note: string };
  fallback: { configured: boolean }; worker: { ready: boolean; concurrency: number };
  context: { policy: string; fast_paths: boolean };
  workflow?: { enabled: boolean; roles: string[]; max_parallel: number; recovery: string };
};
export default function Engineering() {
  const { sessionId } = useParams();
  const [tab, setTab] = useState('capabilities');
  const query = useQuery({ queryKey: ['engineering-capabilities'], queryFn: () =>
    engineeringAPI<Capabilities>('/engineering/capabilities') });
  if (query.isPending) return <Loading />;
  if (query.error) return <ErrorNotice error={query.error} retry={() => void query.refetch()} />;
  const data = query.data;
  return <div className="ds-engineering">
    <header><div><h2>运行证据</h2><p>检查能力、质量与交付状态。</p></div>
      <Button onClick={() => void query.refetch()}>刷新状态</Button></header>
    <Tabs activeKey={tab} onChange={setTab} items={[
      { key: 'capabilities', label: '能力状态', children: <>
        <Alert type={data.worker.ready ? 'success' : 'warning'} showIcon
          title={data.worker.ready ? '分析 Worker 已就绪' : '分析 Worker 尚未就绪'} />
        <Descriptions column={1} bordered size="small" items={[
          { key: 'retrieval', label: '知识检索', children: <Space wrap><Tag color={data.retrieval.semantic ? 'green' : 'orange'}>{data.retrieval.backend}</Tag>{data.retrieval.note}</Space> },
          { key: 'memory', label: '独立记忆', children: '分析与报告角色隔离；向量增量同步' },
          { key: 'namespace', label: '会话隔离', children: '向量写入、查询和删除均按命名空间隔离' },
          { key: 'fallback', label: '备用模型', children: data.fallback.configured ? '已配置；部分流输出后停止，避免混合答案' : '未配置；当前使用主提供商' },
          { key: 'mcp', label: 'MCP 分析', children: '统一提交 Worker 队列，可通过 get_analysis_task 查询结果' },
          { key: 'workflow', label: '任务编排', children: data.workflow?.enabled
            ? `已启用按需 DAG；最多 ${data.workflow.max_parallel} 个专家节点并行`
            : '三角色兼容模式；七角色 DAG 可通过工作流配置启用' },
          { key: 'roles', label: '角色能力', children: <Space wrap>{(data.workflow?.roles ?? ['main', 'analyst', 'report_designer'])
            .map(role => <Tag key={role}>{roleName(role)}</Tag>)}</Space> },
          { key: 'context', label: '上下文策略', children: data.context.policy },
        ]} />
        <Typography.Paragraph type="secondary">诊断页显示配置与探测结果。具体任务的调用与耗时请查看“提问日志”。</Typography.Paragraph>
      </> },
      { key: 'evaluations', label: '质量评测', children: <Evaluations /> },
      { key: 'metrics', label: '指标口径', children: <Metrics /> },
      ...(sessionId ? [{ key: 'semantic-relations', label: '业务关系与血缘', children: <SemanticRelations sessionId={sessionId} /> }] : []),
      { key: 'accounts', label: '用户与空间', children: <Accounts /> },
      { key: 'operations', label: '部署与观测', children: <Operations /> },
      { key: 'knowledge-index', label: '知识索引', children: <KnowledgeIndex /> },
    ]} />
  </div>;
}

function KnowledgeIndex() {
  const {sessionId} = useParams();
  const [busy,setBusy] = useState(false), [error,setError] = useState<Error>();
  const [taskId,setTaskId] = useState<string>();
  const status = useQuery({queryKey:['knowledge-index',sessionId], enabled:!!sessionId,
    queryFn:() => api.knowledgeIndex(sessionId!), refetchInterval:5000});
  async function rebuild() {
    setBusy(true); setError(undefined);
    try { setTaskId((await api.rebuildKnowledgeIndex(sessionId!)).task_id); await status.refetch(); }
    catch(e) {setError(e as Error);} finally {setBusy(false);}
  }
  return <>
    <h3>知识库索引</h3><p>后台构建索引并原子切换版本。资料变更后重新构建，查询时校验当前访问权限与源文件版本。</p>
    {status.error && <ErrorNotice error={status.error} />}
    {error && <ErrorNotice error={error} />}
    <Descriptions column={1} bordered items={[
      {key:'ready',label:'当前版本',children:status.data?.ready ? '已就绪' : '待构建或有资料变更'},
      {key:'chunks',label:'索引片段',children:status.data?.chunks ?? 0},
      {key:'time',label:'构建时间',children:status.data?.built_at || '尚未构建'},
      {key:'embedder',label:'检索引擎',children:status.data?.embedder || '尚未构建'},
    ]} />
    <Button loading={busy} disabled={!sessionId} onClick={() => void rebuild()}>后台重建索引</Button>
    {taskId && <p>已提交索引任务：<code>{taskId}</code>，可在任务页查看进度。</p>}
  </>;
}

type Observation = {sample_count:number; completed:number; p50_seconds:number|null; p95_seconds:number|null;
  success_count:number; phases:{name:string;calls:number;seconds:number}[];
  items:{task_id:string;session_id?:string;category?:string;stage_seconds?:Record<string,number>;queue_seconds?:number;execution_seconds?:number;
    first_progress_seconds?:number;first_content_seconds?:number;status:string;elapsed_seconds:number|null;total_tokens:number|null;
    cost_usd:number|null;cost_status:string;checkpoint_count:number;usage_status:string;route?: string}[]};
function Operations() {
  const observations=useQuery({queryKey:['engineering-observations'],queryFn:() =>
    engineeringAPI<Observation>('/engineering/observations')});
  const deployment=useQuery({queryKey:['engineering-deployment'],queryFn:() =>
    engineeringAPI<{metadata_backend:string;worker_topology:string;disk_free_gib:number;
      checks:Record<string,boolean>;tracing:{configured:boolean}}>('/engineering/deployment')});
  const stats=observations.data, info=deployment.data;
  if (observations.isPending || deployment.isPending) return <Loading />;
  return <>
    <h3>运行与交付</h3><p>最近 200 个当前空间问答任务。历史请求复杂度不同，P50/P95 用于运行观察；性能前后对比应使用相同数据、问题和模型配置。</p>
    <Button onClick={() => {void observations.refetch();void deployment.refetch();}}>刷新观测</Button>
    {observations.error && <ErrorNotice error={observations.error} />}
    {deployment.error && <ErrorNotice error={deployment.error} />}
    <Descriptions bordered size="small" column={{xs:1,sm:2}} items={[
      {key:'count',label:'问答样本',children:stats?.sample_count ?? '—'},
      {key:'success',label:'成功 / 已结束',children:`${stats?.success_count ?? '—'} / ${stats?.completed ?? '—'}`},
      {key:'p50',label:'P50 响应',children:stats?.p50_seconds == null ? '暂无样本' : `${stats.p50_seconds} 秒`},
      {key:'p95',label:'P95 响应',children:stats?.p95_seconds == null ? '暂无样本' : `${stats.p95_seconds} 秒`},
      {key:'metadata',label:'平台记录',children:info?.metadata_backend ?? '—'},
      {key:'trace',label:'OTLP 导出',children:info?.tracing.configured ? '已配置，任务结束刷新' : '未配置；本地阶段日志仍记录'},
    ]} />
    <Space wrap>{info && Object.entries(info.checks).map(([key,ok]) =>
      <Tag key={key} color={ok ? 'green' : 'red'}>{key}：{ok?'就绪':'未就绪'}</Tag>)}</Space>
    <h3>阶段耗时</h3><p>阶段可能嵌套或并行，不能将下表直接相加作为总响应时间。</p>
    <Table size="small" rowKey="name" dataSource={stats?.phases} pagination={{pageSize:8}} scroll={{x:480}}
      columns={[{title:'阶段',dataIndex:'name'},{title:'次数',dataIndex:'calls'},{title:'累计秒',dataIndex:'seconds'}]} />
    <h3>问答记录</h3>
    <Table size="small" rowKey="task_id" dataSource={[...(stats?.items || [])].reverse()} pagination={{pageSize:10}} scroll={{x:700}}
      expandable={{rowExpandable:r=>!!Object.keys(r.stage_seconds??{}).length,
        expandedRowRender:r=><ul>{Object.entries(r.stage_seconds??{}).sort((a,b)=>b[1]-a[1]).map(([phase,seconds])=><li key={phase}>{phase} · {seconds} 秒</li>)}</ul>}}
      columns={[{title:'任务',dataIndex:'task_id',render:(v:string,r)=><a href={'/sessions/'+r.session_id+'/chat'} title={v}>{v.slice(0,10)}</a>},
        {title:'类型',dataIndex:'category',filters:['指标快查','开放分析','生成报告','报告修订'].map(text=>({text,value:text})),onFilter:(v,r)=>r.category===v},
        ...[['排队秒','queue_seconds'],['首进度秒','first_progress_seconds'],['首个结果秒','first_content_seconds'],['执行秒','execution_seconds']].map(([title,dataIndex])=>({title,dataIndex,render:(v:number|null)=>v??'—'})),
        {title:'执行路径',dataIndex:'route',render:(v:string) => ({
          catalog_metric: '指标快查', semantic_query: '结构化查询', semantic_file: '文件指标',
          verified_report: '证据排版',
        } as Record<string,string>)[v] || 'Agent'},
        {title:'状态',dataIndex:'status'},{title:'响应秒',dataIndex:'elapsed_seconds'},
        {title:'Token',dataIndex:'total_tokens',render:(v:number|null)=>v??'未知'},
        {title:'成本 USD',render:(_,r)=>r.cost_usd==null?'未定价':`${r.cost_usd}（${r.cost_status}）`},
        {title:'已验证检查点',dataIndex:'checkpoint_count'}]} />
    <p>缺少供应商计价配置时显示“未定价”，缺少用量时显示“未知”。本地质量门禁：<code>powershell -ExecutionPolicy Bypass -File scripts/ci.ps1</code>。</p>
  </>;
}

type BusinessMetric = { id: string; name: string; version: string; unit: string; grain: string;
  definition: string; null_policy: string; tables: string[]; owner: string; dimensions?: string[] };
function Metrics() {
  const { sessionId } = useParams();
  const metrics = useQuery({ queryKey: ['engineering-metrics'], queryFn: () =>
    engineeringAPI<{ items: BusinessMetric[] }>('/engineering/metrics') });
  const [selected, setSelected] = useState<string>(), [start, setStart] = useState(''), [end, setEnd] = useState('');
  const [taskId, setTaskId] = useState<string>(), [busy, setBusy] = useState(false), [error, setError] = useState<Error>();
  const detail = metrics.data?.items.find(m => m.id === selected);
  const task = useQuery({ queryKey: ['metric-query', taskId], enabled: !!taskId,
    queryFn: () => engineeringAPI<{status: string; error?: string; result?: {final_response?: string;
      semantic_metric?: {version: string; source_id: string; definition_sha256: string}}}>(`/tasks/${taskId}`),
    refetchInterval: q => ['succeeded', 'failed', 'cancelled', 'interrupted', 'waiting_user'].includes(q.state.data?.status || '') ? false : 1500 });
  async function run() {
    setBusy(true); setError(undefined);
    try { const result = await engineeringAPI<{task_id: string}>(`/sessions/${sessionId}/metrics/query`, {
      metric_id: selected, start_date: start || null, end_date: end || null, source_id: 'olist' }); setTaskId(result.task_id); }
    catch(e) { setError(e as Error); } finally { setBusy(false); }
  }
  return <>
    <h3>业务指标目录</h3><p>先确认订单状态、统计粒度和金额含义，再查询。以下是 Olist 的显式示例口径；成交额、支付额和运费分别定义，避免多表连接导致重复计算。</p>
    {metrics.error && <ErrorNotice error={metrics.error} retry={() => void metrics.refetch()} />}
    <label>选择指标 <Select aria-label="选择业务指标" value={selected} placeholder="查看口径后运行" onChange={setSelected}
      style={{ minWidth: 240, maxWidth: '100%' }} options={metrics.data?.items.map(m => ({ value: m.id, label: m.name }))} /></label>
    {detail && <>
      <Descriptions column={1} size="small" bordered items={[
        {key:'definition',label:'计算口径',children:detail.definition},
        {key:'version',label:'版本',children:detail.version},
        {key:'grain',label:'统计粒度',children:detail.grain},
        {key:'unit',label:'单位',children:detail.unit},
        {key:'null',label:'空值处理',children:detail.null_policy},
        {key:'source',label:'数据来源',children:detail.tables.join('、')},
        {key:'dimensions',label:'可用维度',children:detail.dimensions?.map(
          dimension => dimension === 'customer_state' ? '客户所在州' : '购买月份').join('、')},
      ]} />
      <div className="engineering-toolbar">
        <label>开始日期<Input type="date" value={start} onChange={e => setStart(e.target.value)} /></label>
        <label>结束日期（不包含）<Input type="date" value={end} onChange={e => setEnd(e.target.value)} /></label>
        <Button type="primary" loading={busy} onClick={() => void run()}
          disabled={['queued','running'].includes(task.data?.status || '')}>按此口径查询</Button>
      </div>
    </>}
    {error && <ErrorNotice error={error} retry={() => void run()} />}
    {taskId && <p>任务 {taskId} · {task.data?.status || '已提交'} · 通过 Worker 执行，不调用模型</p>}
    {task.error && <ErrorNotice error={task.error} retry={() => void task.refetch()} />}
    {task.data?.error && <Alert type="error" title={task.data.error} />}
    {task.data?.result?.final_response && <Alert type={task.data.status === 'waiting_user' ? 'info' : 'success'}
      title={task.data.result.final_response}
      description={task.data.result.semantic_metric && `来源 ${task.data.result.semantic_metric.source_id} · 口径版本 ${task.data.result.semantic_metric.version}`} />}
    <Table rowKey="id" size="small" dataSource={metrics.data?.items} pagination={false} scroll={{ x: 700 }}
      columns={[{ title:'指标',dataIndex:'name' },{ title:'粒度',dataIndex:'grain' },
        { title:'单位',dataIndex:'unit' },{ title:'口径',dataIndex:'definition' }]} />
    {sessionId && !!metrics.data?.items.length && <SemanticRun sessionId={sessionId}
      options={metrics.data.items.map(item => ({ value: item.id, label: item.name }))} />}
  </>;
}

type BenchmarkReport = { version: string; suite_sha256: string; total: number; passed: number;
  elapsed_seconds: number; split: string; cases: { id: string; category: string; passed: boolean;
    detail: string; expected: unknown; actual: unknown; latency_ms: number }[] };
function Evaluations() {
  const { sessionId } = useParams();
  const [split, setSplit] = useState('all'), [busy, setBusy] = useState(false);
  const [error, setError] = useState<Error>();
  const [chosenRun, setChosenRun] = useState<string>();
  const runs = useQuery({ queryKey: ['engineering-evaluations'], queryFn: () =>
    engineeringAPI<{ items: { task_id: string; status: string; report: BenchmarkReport | null }[] }>('/engineering/evaluations'),
    refetchInterval: 2500 });
  const latest = runs.data?.items[0];
  const selectedRun = runs.data?.items.find(r => r.task_id === chosenRun) || latest;
  const report = selectedRun?.report;
  async function run() {
    setBusy(true); setError(undefined);
    try { const submitted = await engineeringAPI<{task_id:string}>(`/sessions/${sessionId}/evaluations?split=${split}`, {});
      setChosenRun(submitted.task_id); await runs.refetch(); }
    catch (e) { setError(e as Error); } finally { setBusy(false); }
  }
  return <>
    <SemanticAcceptance />
    <BusinessAcceptance />
    <WorkflowEvaluations />
    <h3>回归基准</h3><p>100 条合成数据用例，覆盖文件指标、SQL 权限、报告局部修改和检索。80 条开发集、20 条保留集。此处成绩用于组件回归，不代表真实模型问答准确率。</p>
    <div className="engineering-toolbar">
      <label>评测范围 <Select aria-label="评测范围" value={split} onChange={setSplit} options={[
        { value: 'all', label: '全部 100 条' }, { value: 'development', label: '开发集 80 条' },
        { value: 'heldout', label: '保留集 20 条' }]} style={{ minWidth: 160 }} /></label>
      <Button type="primary" onClick={() => void run()} loading={busy}
        disabled={latest?.status === 'queued' || latest?.status === 'running'}>运行离线评测</Button>
      {latest && <Tag>{latest.status}</Tag>}
    </div>
    {error && <ErrorNotice error={error} retry={() => void run()} />}
    {runs.error && <ErrorNotice error={runs.error} retry={() => void runs.refetch()} />}
    {!!runs.data?.items.length && <label>查看历史结果 <Select aria-label="查看历史评测" value={selectedRun?.task_id}
      onChange={setChosenRun} style={{minWidth:250,maxWidth:'100%'}} options={runs.data.items.map(r => ({value:r.task_id,
        label:`${r.report?.split || '执行中'} · ${r.report ? `${r.report.passed}/${r.report.total}` : r.status} · ${r.task_id.slice(0,8)}`}))} /></label>}
    {report && <>
      <Alert showIcon type={report.passed === report.total ? 'success' : 'warning'}
        title={`${report.passed}/${report.total} 通过 · ${report.elapsed_seconds} 秒 · 无模型调用`} />
      <p>基准 {report.version} · {report.split} · 指纹 {report.suite_sha256.slice(0, 16)}</p>
      <Table rowKey="id" size="small" scroll={{ x: 600 }} dataSource={report.cases} pagination={{ pageSize: 10 }}
        columns={[{ title: '用例', dataIndex: 'id' }, { title: '分类', dataIndex: 'category' },
          { title: '结果', dataIndex: 'passed', render: (value: boolean) => <Tag color={value ? 'green' : 'red'}>{value ? '通过' : '失败'}</Tag> },
          { title: '耗时 ms', dataIndex: 'latency_ms' }, { title: '原因', dataIndex: 'detail' }]} />
    </>}
    <h3>真实问答基线</h3><p>真实模型的耗时与用量在“部署与观测”中汇总。带标准答案的线上评测可通过 scripts/eval_live.py --cases 执行；失败任务、空答案和缺少正向标准的用例均不能通过。</p>
  </>;
}
