import { StopOutlined } from '@ant-design/icons';
import { useMutation, useMutationState, useQueryClient } from '@tanstack/react-query';
import { App, Button } from 'antd';
import { api } from '../../shared/api/client';
import { terminal } from '../../shared/api/types';
import { errorMessage } from '../../shared/ui';

export function CancelTaskButton({
  taskId,
  sessionId,
  requested = false,
  block = false,
  onStopping,
}: {
  taskId: string;
  sessionId: string;
  requested?: boolean;
  block?: boolean;
  onStopping?: () => void;
}) {
  const client = useQueryClient();
  const { message } = App.useApp();
  const mutationKey = ['cancel-task', taskId];
  const latest = useMutationState({
    filters: { mutationKey, exact: true },
    select: ({ state }) => ({
      pending: state.status === 'pending',
      accepted: state.status === 'success',
    }),
  }).at(-1);
  const cancelling = requested || !!latest?.pending || !!latest?.accepted;
  const cancel = useMutation({
    mutationKey,
    mutationFn: () => api.cancel(taskId),
    onSuccess: (task) => {
      if (!terminal.has(task.status)) onStopping?.();
    },
    onError: (error) => {
      void message.error(`取消请求未确认。 ${errorMessage(error)}`);
    },
    onSettled: () => Promise.all([
      client.invalidateQueries({ queryKey: ['task', taskId], exact: true }),
      client.invalidateQueries({ queryKey: ['session', sessionId], exact: true }),
    ]),
  });
  return (
    <Button
      block={block}
      icon={<StopOutlined aria-hidden="true" />}
      disabled={cancelling}
      onClick={() => {
        if (!cancelling && !client.isMutating({ mutationKey, exact: true })) cancel.mutate();
      }}
    >
      {cancelling ? '正在取消…' : '取消任务'}
    </Button>
  );
}
