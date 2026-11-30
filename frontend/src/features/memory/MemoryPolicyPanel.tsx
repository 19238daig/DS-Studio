import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Alert, Button, Card, Collapse, Form, Input, Select, Space, Tag } from 'antd';
import { Link } from 'react-router-dom';
import { engineeringAPI } from '../engineering/api';
import { ErrorNotice, Loading } from '../../shared/ui';

type Scope = 'profile' | 'project';
type FactEvent = {
  event_id: string;
  revision: number;
  effective_from: string;
  recorded_at: string;
  value: string | number | null;
  reason: string;
};
type Field = { current: FactEvent | null; revision: number; history: FactEvent[] };
type View = {
  can_edit_profile: boolean;
  can_edit_project: boolean;
  valid_on: string;
  layers: Record<Scope, Record<string, Field>>;
  summaries: { event_id: string; session_id: string; category: string; status: string; recorded_at: string }[];
};
const fields = [
  { scope: 'profile', key: 'report_format', label: '默认报告格式', options: { html: 'HTML', xlsx: 'Excel', both: 'HTML 和 Excel' } },
  { scope: 'profile', key: 'answer_style', label: '回答详略', options: { concise: '简洁', detailed: '详细' } },
  { scope: 'project', key: 'report_top_n', label: 'Olist 报告排名', options: Object.fromEntries(
    Array.from({ length: 27 }, (_, index) => [index + 1, 'Top ' + (index + 1)])) },
] as const;

export function MemoryPolicyPanel() {
  const cache = useQueryClient();
  const [asOf, setAsOf] = useState('');
  const [knownAt, setKnownAt] = useState('');
  const [selected, select] = useState('report_format');
  const [form] = Form.useForm();
  const params = new URLSearchParams();
  if (asOf) params.set('valid_on', asOf);
  if (knownAt) params.set('known_at', new Date(knownAt).toISOString());
  const query = useQuery({
    queryKey: ['memory-policy', asOf, knownAt],
    queryFn: () => engineeringAPI<View>('/memory/v2?' + params),
  });
  const field = fields.find((f) => f.key === selected) ?? fields[0];
  const view = query.data;
  const versions = view?.layers[field.scope][field.key];
  const update = useMutation({
    mutationFn: (input: Record<string, unknown>) => engineeringAPI('/memory/v2/facts', input),
    onSuccess: async () => {
      form.resetFields();
      await cache.invalidateQueries({ queryKey: ['memory-policy'] });
    },
    onError: () => void cache.invalidateQueries({ queryKey: ['memory-policy'] }),
  });
  const rebuild = useMutation({
    mutationFn: () => engineeringAPI('/memory/v2/rebuild', {}),
    onSuccess: () => cache.invalidateQueries({ queryKey: ['memory-policy'] }),
  });
  if (query.isPending) return <Loading />;
  if (query.error) return <ErrorNotice error={query.error} retry={() => void query.refetch()} />;
  if (!view || !versions) return null;
  const label = (value: FactEvent['value']) => value == null
    ? '已撤回' : (field.options as Record<string, string>)[String(value)] ?? String(value);
  const editAllowed = field.scope === 'profile' ? view.can_edit_profile : view.can_edit_project;
  const filters = !!(asOf || knownAt);
  return (
    <Space orientation="vertical" size="middle" style={{ display: 'flex', marginBottom: 24 }}>
      <Card size="small" title="个人档案与项目规则">
        <Space wrap>
          <Select aria-label="记忆字段" value={field.key} onChange={(value) => {
            select(value); form.resetFields(); update.reset();
          }} options={fields.map((f) => ({ value: f.key, label: f.label }))} />
          <label>生效日期 <Input type="date" value={asOf} onChange={(e) => setAsOf(e.target.value)} /></label>
          <label>当时已知（本地时间） <Input type="datetime-local" value={knownAt} onChange={(e) => setKnownAt(e.target.value)} /></label>
          {filters && <Button onClick={() => { setAsOf(''); setKnownAt(''); }}>回到当前</Button>}
        </Space>
        <p aria-live="polite">{view.valid_on} · {view.layers[field.scope][field.key].current
          ? <Tag color="blue">{label(versions.current?.value ?? null)}</Tag> : '未设置或已撤回'}</p>
        <Collapse items={[
          { key: 'history', label: '查看变更记录', children: versions.history.length ? <ol>
            {[...versions.history].reverse().map((row) => <li key={row.event_id}>
              第 {row.revision} 版：{label(row.value)}，自 {row.effective_from} 生效。{row.reason}
              <small> · {new Date(row.recorded_at).toLocaleString()}</small>
            </li>)}
          </ol> : <p>暂无记录。</p> },
          ...(editAllowed && !filters ? [{
            key: 'edit', label: '设置或更正', children:
              <Form form={form} layout="vertical" onFinish={(values) => update.mutate({
                scope: field.scope, key: field.key,
                value: values.value === 'withdraw' ? null : field.scope === 'project' ? Number(values.value) : values.value,
                effective_from: values.effective_from || view.valid_on,
                expected_revision: versions.revision,
                reason: values.reason, corrects: values.corrects ?? null, request_id: crypto.randomUUID(),
              })}>
                <Form.Item name="value" label="新值" rules={[{ required: true, message: '请选择新值' }]}>
                  <Select options={[...Object.entries(field.options).map(([value, label]) => ({ value, label })),
                    { value: 'withdraw', label: '撤回此设置' }]} />
                </Form.Item>
                <Form.Item name="effective_from" label="从哪天生效（留空为业务当天）"><Input type="date" /></Form.Item>
                <Form.Item name="corrects" label="更正的历史版本（可选）">
                  <Select allowClear options={versions.history.map((row) => ({
                    value: row.event_id, label: '第 ' + row.revision + ' 版',
                  }))} />
                </Form.Item>
                <Form.Item name="reason" label="变更原因" rules={[{ required: true, whitespace: true, message: '请填写原因' }]}>
                  <Input maxLength={200} />
                </Form.Item>
                {update.error && <ErrorNotice error={update.error} />}
                {update.isSuccess && <Alert type="success" title="记忆已更新" showIcon />}
                <Button type="primary" htmlType="submit" loading={update.isPending}>保存记忆</Button>
              </Form>,
          }] : []),
        ]} />
      </Card>
      <Card size="small" title="我的近期任务摘要" extra={view.can_edit_profile && (
        <Button size="small" loading={rebuild.isPending} onClick={() => rebuild.mutate()}>从任务记录重建</Button>
      )}>
        {rebuild.error && <ErrorNotice error={rebuild.error} />}
        {view.summaries.length ? <ul>{view.summaries.map((item) => <li key={item.event_id}>
          <Link to={'/sessions/' + item.session_id + '/chat'}>{item.category}</Link>
          {' · '}{item.recorded_at.slice(0, 10)}{' · '}{item.status === 'succeeded' ? '已完成' : '待确认'}
        </li>)}</ul> : <p>完成任务后可从这里查看历史线索与来源会话。</p>}
      </Card>
    </Space>
  );
}

