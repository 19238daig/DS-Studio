import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, Button, Input, Select, Space, Tag } from 'antd';
import { Link } from 'react-router-dom';
import { ErrorNotice } from '../../shared/ui';
import { engineeringAPI } from './api';

type Node = { id: string; kind: string; name: string };
type Graph = { release_id: string; nodes: Node[]; edges: { source: string; target: string; relation: string }[] };
type Impact = { items: { artifact_id: string; name: string; release_ids: string[]; previewable: boolean }[];
  scanned: number; complete: boolean; projected: number };
type Reviewer = 'business_owner' | 'data_steward';
type Release = { id: string; approved_roles: Reviewer[]; published_at?: string; revoked_at?: string };
type Releases = { active: string | null; enforced: boolean; review_role: Reviewer | null;
  can_administer: boolean; releases: Release[]; audit: { action: string; at: string; release_id?: string }[] };
const graphURL = '/engineering/semantic/graph';
const releasesURL = '/engineering/semantic/releases';
const relations: Record<string, string> = {
  physical_mapping: '映射到', calculation_input: '计算依赖', allowed_dimension: '支持维度',
  join_dependency: '连接依赖', base_grain: '基于', definition_source: '口径依据', order_customer: '归属客户',
  order_items: '包含商品行', order_payments: '包含支付记录', customer_identity: '对应独立身份',
  item_product: '对应商品', item_seller: '由卖家提供',
};
const reviewNames = { business_owner: '业务所有者', data_steward: '数据管理员' };

export function SemanticAcceptance() {
  const checks = useQuery({ queryKey: ['semantic-evaluations'], queryFn: () =>
    engineeringAPI<{items: { session_id: string; samples: { metric: string }[]; metric_p95_seconds: number;
      report: { elapsed_seconds: number; artifact_id: string } }[]}>('/engineering/semantic/evaluations') });
  const latest = checks.data?.items[0];
  if (!latest) return null;
  return <section aria-label="语义层真实业务验收">
    <h3>语义层真实业务验收</h3>
    <p>{new Set(latest.samples.map(sample => sample.metric)).size} 项 Olist 指标与独立 SQL 对照通过，
      已记录 {latest.samples.length} 次问答。最近一批 P95 为 {latest.metric_p95_seconds} 秒。</p>
    <p>州排名和支付额对照报告通过，耗时 {latest.report.elapsed_seconds} 秒。</p>
    <Link to={'/sessions/' + latest.session_id + '/chat'}>打开语义验收会话</Link>
  </section>;
}

export function SemanticRelations({ sessionId }: { sessionId: string }) {
  const [focus, setFocus] = useState<string>();
  const [definition, setDefinition] = useState<string>();
  const [rebuildError, setRebuildError] = useState<Error>();
  const [projectionTask, setProjectionTask] = useState<string>();
  const state = useQuery({ queryKey: ['semantic-releases'], queryFn: () => engineeringAPI<Releases>(releasesURL) });
  const version = definition ? '&release_id=' + encodeURIComponent(definition) : '';
  const metrics = useQuery({ queryKey: ['semantic-graph-metrics', definition],
    queryFn: () => engineeringAPI<Graph>(graphURL + (definition ? '?' + version.slice(1) : '')) });
  const detail = useQuery({ queryKey: ['semantic-graph', focus, definition], enabled: !!focus,
    queryFn: () => engineeringAPI<Graph>(graphURL + '?depth=2&focus=' + encodeURIComponent(focus!) + version) });
  const impact = useQuery({ queryKey: ['semantic-impact', sessionId, focus, definition],
    enabled: !!focus?.startsWith('metric:'),
    queryFn: () => engineeringAPI<Impact>('/sessions/' + sessionId + '/semantic/impact?metric_id=' +
      encodeURIComponent(focus!.slice(7)) + version) });
  const names = new Map(detail.data?.nodes.map(node => [node.id, node.name]));
  async function rebuild() {
    setRebuildError(undefined);
    try {
      const task = await engineeringAPI<{task_id: string}>('/sessions/' + sessionId + '/semantic/lineage/rebuild', {});
      setProjectionTask(task.task_id);
    } catch (error) { setRebuildError(error as Error); }
  }
  return <section aria-label="业务关系与血缘">
    <h3>业务关系与血缘</h3>
    <p>从已发布定义查看指标依赖、业务关系和本会话中引用该口径的报告。</p>
    {(metrics.error || detail.error || impact.error) && <ErrorNotice error={metrics.error || detail.error || impact.error} />}
    <Space wrap>
      <Select aria-label="选择口径发布版本" value={definition} allowClear placeholder="当前口径"
        onChange={value => { setDefinition(value); setFocus(undefined); }}
        options={state.data?.releases.filter(r => r.published_at).map(r => ({ value: r.id,
          label: r.id + (r.revoked_at ? '（已撤回）' : '') }))} />
      <Select aria-label="查看指标关系" placeholder="选择一个业务指标" value={focus} virtual={false}
        onChange={setFocus} style={{ minWidth: 210 }}
        options={metrics.data?.nodes.map(node => ({ value: node.id, label: node.name }))} />
    </Space>
    {detail.data && <>
      <p><Tag>{detail.data.release_id}</Tag></p>
      <ul aria-label="已授权关系">
        {detail.data.edges.map(edge => <li key={edge.source + edge.relation + edge.target}>
          {names.get(edge.source)} · {relations[edge.relation] || edge.relation} · {names.get(edge.target)}
        </li>)}
      </ul>
    </>}
    {impact.data && <>
      <h4>报告引用</h4>
      <p>已检查本会话最近 {impact.data.scanned} 个有报告的任务，{impact.data.projected} 个已登记索引
        {!impact.data.complete && '，较早版本超出本次查看范围'}。</p>
      {impact.data.items.length === 0 ? <p>当前范围内未找到带有该指标证据的报告。</p> :
        <ul>{impact.data.items.map(item => <li key={item.artifact_id}>
          {item.previewable ? <Link to={'/sessions/' + sessionId + '/reports/' + item.artifact_id}>{item.name}</Link> : item.name}
          {' · '}{item.release_ids.join('、')}
        </li>)}</ul>}
    </>}
    {state.data?.can_administer && <Space wrap>
      <Button onClick={() => void rebuild()}>后台重建本会话血缘</Button>
      {projectionTask && <span role="status">已提交重建任务 <code>{projectionTask.slice(0, 12)}</code></span>}
    </Space>}
    {rebuildError && <ErrorNotice error={rebuildError} />}
    {state.data && <ReleaseReview state={state.data} />}
  </section>;
}

export function SemanticRun({ sessionId, options }: {
  sessionId: string; options: { value: string; label: string }[];
}) {
  const cache = useQueryClient();
  const [metrics, setMetrics] = useState<string[]>([]);
  const [dimension, setDimension] = useState<string>();
  const [sort, setSort] = useState<string>();
  const [start, setStart] = useState('');
  const [end, setEnd] = useState('');
  const [limit, setLimit] = useState(5);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<Error>();
  const [task, setTask] = useState<string>();
  async function submit(htmlReport: boolean) {
    setBusy(true);
    setError(undefined);
    setTask(undefined);
    try {
      const response = await engineeringAPI<{task_id: string}>('/sessions/' + sessionId + '/semantic/query', {
        query: { metric_ids: metrics, dimensions: dimension ? [dimension] : [], start_date: start || null,
          end_date: end || null, order_by: sort || null, limit },
        html_report: htmlReport,
      });
      setTask(response.task_id);
      await cache.invalidateQueries();
    } catch (err) { setError(err as Error); }
    finally { setBusy(false); }
  }
  const ready = metrics.length > 0 && limit >= 1 && limit <= 50 && (!start || !end || end > start);
  return <section aria-label="组合查询">
    <h3>组合查询</h3>
    <p>选择指标、分组和购买时间。查询会记录所用口径与结果证据。</p>
    <Space wrap className="engineering-toolbar">
      <Select mode="multiple" aria-label="组合查询指标" placeholder="选择指标" value={metrics}
        style={{ minWidth: 230 }} onChange={value => { setMetrics(value); if (sort && !value.includes(sort)) setSort(undefined); }}
        options={options} />
      <Select aria-label="分组维度" allowClear placeholder="不分组" value={dimension} onChange={setDimension}
        options={[{ value: 'customer_state', label: '客户所在州' }, { value: 'purchase_month', label: '购买月份' }]} />
      <Select aria-label="排名指标" allowClear placeholder="选择排名指标" value={sort}
        onChange={setSort} options={options.filter(option => metrics.includes(option.value))} />
    </Space>
    <Space wrap className="engineering-toolbar">
      <label>起始日期<Input type="date" value={start} onChange={event => setStart(event.target.value)} /></label>
      <label>结束日期（不含）<Input type="date" value={end} onChange={event => setEnd(event.target.value)} /></label>
      <label>最多分组数<Input type="number" min={1} max={50} value={limit}
        onChange={event => setLimit(Number(event.target.value))} /></label>
    </Space>
    <Space wrap>
      <Button type="primary" disabled={!ready || busy} onClick={() => void submit(false)}>运行组合查询</Button>
      <Button disabled={!ready || busy || !dimension || !sort}
        onClick={() => void submit(true)}>生成 HTML 排名报告</Button>
    </Space>
    {task && <p role="status">已提交任务。<Link to={'/sessions/' + sessionId + '/chat'}>回到对话查看结果</Link></p>}
    {error && <ErrorNotice error={error} />}
  </section>;
}

function ReleaseReview({ state }: { state: Releases }) {
  const cache = useQueryClient();
  const [releaseId, setReleaseId] = useState('');
  const [reviewRole, setReviewRole] = useState<Reviewer>('business_owner');
  const [member, setMember] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<Error>();
  const accounts = useQuery({ queryKey: ['semantic-review-members'], enabled: state.can_administer,
    queryFn: () => engineeringAPI<{ items: { id: string; username: string; role: string }[] }>('/auth/members') });
  async function act(body: object) {
    setBusy(true);
    setError(undefined);
    try {
      await engineeringAPI<Releases>(releasesURL, body);
      await Promise.all(['semantic-releases', 'semantic-graph-metrics', 'semantic-graph', 'engineering-metrics']
        .map(key => cache.invalidateQueries({ queryKey: [key] })));
    } catch (err) { setError(err as Error); }
    finally { setBusy(false); }
  }
  return <>
    <h4>口径发布</h4>
    <Alert showIcon type={state.active ? 'success' : 'info'} title={state.active ?
      '认证查询已启用 · ' + state.active : state.enforced ? '认证查询已暂停' : '内置标准口径 · 等待正式审批启用'} />
    {error && <ErrorNotice error={error} />}
    {state.can_administer && <Space wrap className="engineering-toolbar">
      <Select aria-label="选择审核成员" value={member} onChange={setMember} placeholder="选择审核成员"
        options={accounts.data?.items.filter(account => account.role !== 'viewer')
          .map(account => ({ value: account.id, label: account.username }))} />
      <Select aria-label="审核角色" value={reviewRole} onChange={setReviewRole}
        options={Object.entries(reviewNames).map(([value, label]) => ({ value, label }))} />
      <Button disabled={!member || busy} onClick={() => void act({ action: 'assign', user_id: member, review_role: reviewRole })}>
        分配审核角色</Button>
    </Space>}
    {state.review_role && <Space wrap className="engineering-toolbar">
      <Input aria-label="新口径版本编号" placeholder="如 olist-pilot-v1" value={releaseId}
        onChange={event => setReleaseId(event.target.value)} />
      <Button disabled={!releaseId.trim() || busy}
        onClick={() => void act({ action: 'draft', release_id: releaseId.trim() })}>提交当前定义草稿</Button>
    </Space>}
    {state.releases.length > 0 && <ul>
      {state.releases.map(release => <li key={release.id}><Space wrap>
        <strong>{release.id}</strong>
        <Tag>{release.revoked_at ? '已撤回' : release.published_at ? '已发布' : '待发布'}</Tag>
        <span>{release.approved_roles.map(role => reviewNames[role]).join('、') || '尚无审批'}</span>
        {state.review_role && !release.published_at && <Button size="small" disabled={busy}
          onClick={() => void act({ action: 'approve', release_id: release.id })}>批准</Button>}
        {state.can_administer && !release.revoked_at && release.approved_roles.length === 2 &&
          state.active !== release.id && <Button size="small" disabled={busy}
            onClick={() => void act({ action: 'activate', release_id: release.id })}>
            {release.published_at ? '切换到此版本' : '发布并启用'}</Button>}
        {state.can_administer && release.published_at && !release.revoked_at && <Button danger size="small" disabled={busy}
          onClick={() => {
            if (window.confirm('撤回会阻止此版本继续用于认证查询和报告重算。确认撤回？')) {
              void act({ action: 'revoke', release_id: release.id });
            }
          }}>撤回</Button>}
      </Space></li>)}
    </ul>}
    {state.audit.length > 0 && <details>
      <summary>审批审计</summary>
      <ul>{[...state.audit].reverse().map((event, index) => <li key={event.at + index}>
        {new Date(event.at).toLocaleString('zh-CN')} · {event.action} {event.release_id}
      </li>)}</ul>
    </details>}
  </>;
}
