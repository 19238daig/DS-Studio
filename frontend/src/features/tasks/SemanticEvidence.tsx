import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Tag } from 'antd';
import { engineeringAPI } from '../engineering/api';
import { ErrorNotice } from '../../shared/ui';

type Evidence = {
  analysis_id: string; release_id: string; release_sha256: string; certified: boolean; revoked: boolean;
  metrics: { id: string; name: string; version: string; unit: string; definition: string }[];
  start_date?: string; end_date?: string; columns: string[]; result_sha256?: string; query_id?: string;
  source_file?: { name: string; sha256: string };
  limit?: number;
};

export function SemanticEvidence({ taskId }: { taskId: string }) {
  const [opened, setOpened] = useState(false);
  const evidence = useQuery({
    queryKey: ['semantic-evidence', taskId], enabled: opened,
    queryFn: () => engineeringAPI<{ items: Evidence[] }>('/tasks/' + taskId + '/semantic-evidence'),
  });
  return <details className="ds-workflow" onToggle={event => setOpened(event.currentTarget.open)}>
    <summary>采用的口径与证据</summary>
    {evidence.isLoading && <p role="status">正在核对证据…</p>}
    {evidence.error && <ErrorNotice error={evidence.error} retry={() => void evidence.refetch()} />}
    {evidence.data?.items.length === 0 && <p>旧版或探索分析没有结构化口径证据。</p>}
    {evidence.data?.items.map(item => <section key={item.analysis_id + item.query_id}>
      <p><Tag color={item.revoked ? 'red' : item.certified ? 'green' : 'blue'}>
        {item.revoked ? '已撤回' : item.certified ? '已认证' : '标准口径'}
      </Tag>{item.release_id}</p>
      <ul>{item.metrics.map(metric => <li key={metric.id}><strong>{metric.name}</strong> · {metric.version}
        <p>{metric.definition}</p></li>)}</ul>
      {(item.start_date || item.end_date) && <p>购买时间 {item.start_date || '不限起始'} 至 {item.end_date || '不限结束'}（结束日不含）</p>}
      {item.limit && <p>查询结果最多包含 {item.limit} 组。</p>}
      <details>
        <summary>查询来源</summary>
        <p>{item.columns.join('、')}</p>
        {item.query_id && <p>验证查询编号 <code>{item.query_id.slice(0, 12)}</code> · 结果哈希 <code title={item.result_sha256}>
          {item.result_sha256?.slice(0, 12)}</code></p>}
        {item.source_file && <p>{item.source_file.name} · 文件哈希 <code title={item.source_file.sha256}>
          {item.source_file.sha256.slice(0, 12)}</code></p>}
      </details>
    </section>)}
  </details>;
}
