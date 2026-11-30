import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Alert, Button, Popconfirm, Space, Typography } from 'antd';
import { engineeringAPI } from './api';
import { ErrorNotice, Loading, errorMessage } from '../../shared/ui';

type Binding = {
  available: boolean;
  online: boolean;
  bound: boolean;
  pending: boolean;
  subject_hint?: string;
};
type Health = {
  connected: boolean;
  heartbeat?: number;
  last_received?: number;
  inbound: Record<string, number>;
  last_elapsed_ms: Partial<Record<'submit' | 'queue' | 'execute' | 'deliver', number>>;
  deliveries: Record<string, number>;
  review: { id: string; error: string; purpose: string }[];
};
const path = '/channels/feishu';

export function Feishu({
  workspace,
  admin,
  viewer,
}: {
  workspace: string;
  admin: boolean;
  viewer: boolean;
}) {
  const [code, setCode] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const binding = useQuery({
    queryKey: ['feishu-binding', workspace],
    queryFn: () => engineeringAPI<Binding>(path + '/binding'),
    refetchInterval: code ? 4000 : false,
  });
  const health = useQuery({
    queryKey: ['feishu-channel', workspace],
    enabled: admin,
    queryFn: () => engineeringAPI<Health>(path + '/diagnostics'),
  });
  async function action(name: 'code' | 'confirm' | 'unbind') {
    setBusy(true);
    setError('');
    try {
      const result = await engineeringAPI<{ code?: string }>(path + '/binding/' + name, {});
      setCode(result.code ?? '');
      await binding.refetch();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  if (binding.isPending) return <Loading />;
  if (binding.error)
    return <ErrorNotice error={binding.error} retry={() => void binding.refetch()} />;
  const value = binding.data;
  return (
    <section aria-label="飞书机器人">
      <h3>飞书机器人</h3>
      <p>
        {value.bound
          ? '当前账号已绑定飞书，可以向机器人提问或引用报告继续修改。'
          : value.available
            ? '生成绑定码，在机器人单聊中发送，再回到这里确认身份。'
            : '尚未接入飞书。管理员配置并启动连接器后，可在此绑定账号。'}
      </p>
      {error && <Alert type="error" title={error} />}
      {code && !value.pending && (
        <p>
          请在 10 分钟内私聊发送{' '}
          <Typography.Text code copyable>
            {'绑定 ' + code}
          </Typography.Text>
        </p>
      )}
      {value.pending && (
        <p>
          待绑定的飞书身份尾号为 <strong>{value.subject_hint}</strong>。请与机器人发给你的尾号核对。
        </p>
      )}
      <Space wrap>
        {value.pending && !viewer && (
          <Button type="primary" loading={busy} onClick={() => void action('confirm')}>
            确认飞书身份
          </Button>
        )}
        {!viewer && value.available && !value.bound && (
          <Button loading={busy} onClick={() => void action('code')}>
            {code ? '重新生成绑定码' : '生成飞书绑定码'}
          </Button>
        )}
        {(value.bound || value.pending || code) && (
          <Button loading={busy} onClick={() => void action('unbind')}>
            {value.bound ? '解除飞书绑定' : '取消绑定'}
          </Button>
        )}
        <Button
          type="link"
          onClick={() => {
            void binding.refetch();
            if (admin) void health.refetch();
          }}
        >
          刷新渠道状态
        </Button>
      </Space>
      {admin && health.data && (
        <p>
          长连接{health.data.connected ? '在线' : '离线'} · 待投递{' '}
          {health.data.deliveries.ready ?? 0} · 待核对 {health.data.deliveries.review ?? 0}
          {health.data.heartbeat
            ? ' · 最近心跳 ' + new Date(health.data.heartbeat * 1000).toLocaleTimeString()
            : ''}
        </p>
      )}
      {admin && health.data?.last_received && (
        <p>
          最近收件 {new Date(health.data.last_received * 1000).toLocaleString()} · 待提交{' '}
          {health.data.inbound.new ?? 0} · 跟踪中 {health.data.inbound.watch ?? 0}
        </p>
      )}
      {admin && health.data && Object.keys(health.data.last_elapsed_ms ?? {}).length > 0 && (
        <p>
          最近一次交付（秒） ·{' '}
          {(['submit', 'queue', 'execute', 'deliver'] as const)
            .map((phase, i) => {
              const value = health.data.last_elapsed_ms[phase];
              return (
                ['受理', '排队', '执行', '送达'][i] +
                ' ' +
                (value === undefined ? '—' : (value / 1000).toFixed(2))
              );
            })
            .join(' · ')}
        </p>
      )}
      {admin &&
        health.data?.review.map((item) => (
          <p key={item.id}>
            {item.purpose} · {item.error}{' '}
            <Popconfirm
              title="已核对飞书记录，确认重新投递？"
              description="如上次已送达，可能收到重复消息。"
              onConfirm={async () => {
                try {
                  await engineeringAPI(path + '/deliveries/' + item.id + '/redeliver', {});
                  await health.refetch();
                } catch (e) {
                  setError(errorMessage(e));
                }
              }}
            >
              <Button size="small">重投已有结果</Button>
            </Popconfirm>
          </p>
        ))}
    </section>
  );
}
