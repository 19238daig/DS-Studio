import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { WorkflowDetails } from '../src/features/tasks/WorkflowDetails';
import { api } from '../src/shared/api/client';
import type { components } from '../src/shared/api/generated';

const workflow: components['schemas']['WorkflowResponse'] = {
  graph_version: 'dag-v1',
  task_id: 't1',
  fingerprint: 'fixture',
  status: 'succeeded',
  started_at: '2026-11-14T00:00:00Z',
  plan: {
    schema_version: '1',
    plan_version: 1,
    goal: 'Verify sales',
    nodes: [
      {
        node_id: 'a',
        role: 'sql_analyst',
        instruction: '统计订单数量',
        acceptance: 'registered result',
        timeout_s: 120,
      },
      {
        node_id: 'v',
        role: 'verifier',
        instruction: '核对口径',
        depends_on: ['a'],
        acceptance: 'valid evidence',
        timeout_s: 120,
      },
    ],
  },
  nodes: {
    a: { status: 'succeeded', attempts: [] },
    v: { status: 'succeeded', attempts: [], result: { verification: { passed: true, requires_clarification: false } } },
  },
  budget: { model_calls: 3, accounted_tokens: 100, unknown_usage_calls: 1 },
};
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it('explains node progress and loads evidence only on explicit expansion', async () => {
  const read = vi
    .spyOn(api, 'evidence')
    .mockResolvedValue({ items: [{ analysis_id: 'verified-analysis', metrics: { count: 2 } }] });
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <WorkflowDetails workflow={workflow} taskId="t1" />
    </QueryClientProvider>,
  );
  expect(screen.getByRole('status')).toHaveTextContent('已完成 2 / 2 个节点');
  expect(screen.getByText('SQL 分析 Agent')).toBeVisible();
  expect(screen.getByText(/部分调用未返回用量/)).toBeVisible();
  expect(read).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', { name: '查看指标证据' }));
  expect(await screen.findByText('分析 verified')).toBeVisible();
  expect(read).toHaveBeenCalledTimes(1);
  expect(screen.getByRole('button', { name: '收起证据' })).toHaveAttribute('aria-expanded', 'true');
});

it('keeps an evidence error visible with a retry action', async () => {
  vi.spyOn(api, 'evidence').mockRejectedValue(new Error('来源权限已变化'));
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <WorkflowDetails workflow={workflow} taskId="t1" />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole('button', { name: '查看指标证据' }));
  expect(await screen.findByText('来源权限已变化')).toBeVisible();
  expect(screen.getByRole('button', { name: '重试读取' })).toBeVisible();
});
