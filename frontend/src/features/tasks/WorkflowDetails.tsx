import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Button, Collapse, Tag } from 'antd';
import type { components } from '../../shared/api/generated';
import { api } from '../../shared/api/client';
import { ErrorNotice, roleName, stateName, tokens } from '../../shared/ui';

type Workflow = components['schemas']['WorkflowResponse'];
const labels: Record<string, string> = {
  pending: '等待依赖',
  running: '执行中',
  succeeded: '已完成',
  failed: '失败',
};

export function WorkflowDetails({ workflow, taskId }: { workflow: Workflow; taskId: string }) {
  const [showEvidence, setShowEvidence] = useState(false);
  const evidence = useQuery({
    queryKey: ['workflow-evidence', taskId],
    queryFn: ({ signal }) => api.evidence(taskId, signal),
    enabled: showEvidence,
  });
  const completed = Object.values(workflow.nodes).filter((n) => n.status === 'succeeded').length;
  const budget = workflow.budget ?? {};
  return (
    <section className="ds-workflow" aria-label="任务编排与证据">
      <h4>任务编排</h4>
      <p role="status" aria-atomic="true">
        {stateName(workflow.status)} · 已完成 {completed} / {workflow.plan.nodes.length} 个节点
      </p>
      <ol className="ds-workflow-nodes">
        {workflow.plan.nodes.map((node) => {
          const state = workflow.nodes[node.node_id];
          return (
            <li key={node.node_id}>
              <div>
                <strong>{roleName(node.role)}</strong>{' '}
                <Tag>{state ? (labels[state.status] ?? state.status) : '等待依赖'}</Tag>
              </div>
              <p>{node.instruction}</p>
              <small>
                节点 {node.node_id} ·{' '}
                {node.depends_on?.length ? `依赖 ${node.depends_on.join('、')}` : '无上游依赖'}
              </small>
              {state?.reused_from && <p className="ds-hint">已复核并复用原任务的节点结果</p>}
              {!!state?.attempts?.length && <small>执行尝试 {state.attempts.length} 次</small>}
              {state?.error && <ErrorNotice error={state.error} />}
              {state?.result?.verification && (
                <p>校验结论：{state.result.verification.passed ? '通过' : '发现待处理问题'}</p>
              )}
            </li>
          );
        })}
      </ol>
      <p className="ds-hint">
        模型调用 {tokens(budget.model_calls as number | undefined)} 次 · 用量记账{' '}
        {tokens(budget.accounted_tokens as number | undefined)} Token
      </p>
      {!!budget.unknown_usage_calls && (
        <p className="ds-hint">部分调用未返回用量，预算保留估算值，实际账单以服务商为准。</p>
      )}
      <Button
        size="small"
        onClick={() => setShowEvidence((value) => !value)}
        aria-expanded={showEvidence}
      >
        {showEvidence ? '收起证据' : '查看指标证据'}
      </Button>
      {showEvidence && (
        <div>
          {evidence.isLoading && <p role="status">正在读取已授权证据…</p>}
          {evidence.error && (
            <ErrorNotice error={evidence.error} retry={() => void evidence.refetch()} />
          )}
          {evidence.data && !evidence.data.items.length && (
            <p className="ds-hint">尚无已完成节点的指标证据。</p>
          )}
          <Collapse
            ghost
            items={
              evidence.data?.items.map((item) => ({
                key: item.analysis_id,
                label: `分析 ${item.analysis_id.slice(0, 8)}`,
                children: (
                  <pre className="ds-workflow-evidence">{JSON.stringify(item, null, 2)}</pre>
                ),
              })) ?? []
            }
          />
        </div>
      )}
    </section>
  );
}
