import { useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { App, Button, Input, List, Modal, Select, Tag } from 'antd';
import { DeleteOutlined } from '@ant-design/icons';
import { api } from '../../shared/api/client';
import { Blank, date, ErrorNotice, errorMessage, Loading } from '../../shared/ui';
import { MemoryPolicyPanel } from './MemoryPolicyPanel';
export default function Memory() {
  const [role, setRole] = useState('analyst');
  const { message } = App.useApp();
  const client = useQueryClient();
  const [confirm, setConfirm] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [invalidateId, setInvalidateId] = useState<string>();
  const [reason, setReason] = useState('');
  const labels: Record<string, string> = {active:'已生效', candidate:'候选', superseded:'已被新版本替代',
    expired:'已失效', deleted:'已删除'};
  const records = useQuery({ queryKey: ['memory', role], queryFn: () => api.memories(role) });
  async function remove() {
    if (!confirm) return;
    setBusy(true);
    try {
      await api.deleteMemory(role, confirm);
      setConfirm(undefined);
      await client.invalidateQueries({ queryKey: ['memory', role] });
      void message.success('该条记忆已删除。');
    } catch (e) {
      void message.error(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  async function invalidate() {
    if (!invalidateId || !reason.trim()) return;
    setBusy(true);
    try {
      await api.invalidateMemory(role, invalidateId, reason.trim());
      setInvalidateId(undefined); setReason('');
      await client.invalidateQueries({queryKey:['memory',role]});
      void message.success('该记忆已失效，后续检索不再使用。');
    } catch(e) { void message.error(errorMessage(e)); }
    finally { setBusy(false); }
  }
  return (
    <div className="ds-page-content">
      <div className="ds-page-heading">
        <div>
          <h2>Agent 记忆</h2>
          <p>管理个人档案和项目规则，按日期回看 Agent 当时掌握的信息。</p>
        </div>
      </div>
      <MemoryPolicyPanel />
      <div className="ds-page-heading">
        <div>
          <h3>专家经验</h3>
          <p>分析和报告专家各自积累已经验证的经验。</p>
        </div>
        <Select
          aria-label="选择专家记忆"
          value={role}
          onChange={setRole}
          options={[
            { value: 'analyst', label: '数据分析 Agent' },
            { value: 'report_designer', label: '报告生成 Agent' },
          ]}
        />
      </div>
      {records.isPending ? (
        <Loading />
      ) : records.error ? (
        <ErrorNotice error={records.error} />
      ) : records.data?.items.filter((m) => m.status !== 'deleted').length ? (
        <List
          dataSource={records.data.items.filter((m) => m.status !== 'deleted')}
          renderItem={(m) => (
            <List.Item
              actions={[
                ...(m.status === 'active' ? [<Button key="invalidate" onClick={() => {
                  setInvalidateId(m.memory_id); setReason(''); }}>设为失效</Button>] : []),
                <Button
                  key="delete"
                  aria-label="删除这条记忆"
                  icon={<DeleteOutlined />}
                  onClick={() => setConfirm(m.memory_id)}
                />,
              ]}
            >
              <List.Item.Meta
                title={
                  <>
                    <Tag color={m.status === 'active' ? 'green' : undefined}>{labels[m.status] || m.status}</Tag>
                    {m.kind}
                    <small className="ds-hint"> {date(m.created_at)}</small>
                  </>
                }
                description={<>
                  <p className="ds-memory-content">{m.content}</p>
                  {m.expires_at && <p>有效期至 {date(m.expires_at)}</p>}
                  {m.memory_key && <p>主题：{m.memory_key}</p>}
                  {m.source_task_id && <p>来源任务：<code>{m.source_task_id}</code></p>}
                  {!!m.evidence_ids?.length && <p>关联证据：{m.evidence_ids.join('、')}</p>}
                  {m.supersedes_id && <p>替代版本：<code>{m.supersedes_id}</code></p>}
                  {m.invalidation_reason && <p>失效原因：{m.invalidation_reason}</p>}
                </>}
              />
            </List.Item>
          )}
        />
      ) : (
        <Blank title="这位专家还没有记忆记录" />
      )}
      <Modal
        title="将这条记忆设为失效"
        open={!!invalidateId} onCancel={() => setInvalidateId(undefined)}
        onOk={() => void invalidate()} confirmLoading={busy} okText="确认失效" cancelText="取消"
        okButtonProps={{disabled:!reason.trim()}}>
        <p>请记录原因，便于后续核查。</p>
        <Input.TextArea aria-label="记忆失效原因" value={reason} maxLength={1000}
          onChange={e => setReason(e.target.value)} />
      </Modal>
      <Modal
        title="删除这条专家记忆？"
        open={!!confirm}
        onCancel={() => setConfirm(undefined)}
        onOk={remove}
        confirmLoading={busy}
        okText="删除记忆"
        cancelText="保留"
        okButtonProps={{ danger: true }}
      >
        <p>会话、数据和已生成报告不受影响。</p>
      </Modal>
    </div>
  );
}
