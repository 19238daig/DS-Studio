import { useEffect, useRef, useState } from 'react';
import { useVirtualizer } from '@tanstack/react-virtual';
import { App, Button, Input, Select, Tag } from 'antd';
import {
  ArrowDownOutlined,
  ArrowUpOutlined,
  CloseOutlined,
  CopyOutlined,
  FileTextOutlined,
  ArrowRightOutlined,
  DotChartOutlined,
  PaperClipOutlined,
  ReloadOutlined,
} from '@ant-design/icons';
import ReactMarkdown from 'react-markdown';
import { DeliveryReview } from './DeliveryReview';
import { engineeringAPI } from '../engineering/api';
import remarkGfm from 'remark-gfm';
import { useQueryClient } from '@tanstack/react-query';
import { api } from '../../shared/api/client';
import type {
  Dataset,
  Health,
  Session,
  SessionMessage,
  SourceResolution,
  Task,
  Version,
} from '../../shared/api/types';
import { terminal } from '../../shared/api/types';
import { useUI, emptyDraft, draftSourceMode } from '../../shared/state';
import { date, errorMessage, stageLabels } from '../../shared/ui';
import { StudioMark } from '../../shared/StudioMark';
import { ReportAttachment } from '../reports/Reports';
import { CancelTaskButton } from '../tasks/CancelTaskButton';

export function conversationMessages(session: Session, task?: Task): SessionMessage[] {
  const messages = [...(session.messages ?? [])];
  for (const version of session.report_versions ?? []) {
    if (!messages.some((m) => m.role === 'assistant' && m.task_id === version.task_id)) {
      const position = messages.findLastIndex((m) => m.task_id === version.task_id);
      const reply = {
        message_id: `report-${version.task_id}`,
        role: 'assistant',
        content: '报告已生成。',
        task_id: version.task_id,
      };
      if (position >= 0) messages.splice(position + 1, 0, reply);
      else messages.push(reply);
    }
  }
  const answer =
    task?.final_response ||
    task?.result?.final_response ||
    (task?.status === 'failed'
      ? `本次任务未完成：${errorMessage(task.error)}`
      : task?.status === 'interrupted'
        ? '任务执行中断，可在任务面板重新运行。'
        : '');
  if (task && answer && !messages.some((m) => m.role === 'assistant' && m.task_id === task.task_id))
    messages.push({
      message_id: `final-${task.task_id}`,
      role: 'assistant',
      content: answer,
      task_id: task.task_id,
    });
  return messages;
}
function Message({
  item,
  versions,
  sid,
  failedTaskId,
  resolution,
  originalQuestion,
  delivered,
  taskStatus,
  showCancel,
}: {
  item: SessionMessage;
  versions: Version[];
  sid: string;
  failedTaskId?: string;
  resolution?: SourceResolution | null;
  originalQuestion?: string;
  delivered: boolean;
  taskStatus?: string;
  showCancel?: boolean;
}) {
  const user = item.role === 'user';
  const { message } = App.useApp();
  const query = useQueryClient();
  const [retrying, setRetrying] = useState(false);
  async function retry() {
    if (!failedTaskId) return;
    setRetrying(true);
    try {
      const next = await api.retry(failedTaskId, crypto.randomUUID());
      useUI.getState().choose(sid, next.task_id);
      await query.invalidateQueries({ queryKey: ['session', sid] });
    } catch (e) {
      void message.error(errorMessage(e));
    } finally {
      setRetrying(false);
    }
  }
  return (
    <article
      className={'ds-message ' + (user ? 'ds-message-user' : 'ds-message-assistant')}
      data-task-id={item.task_id ?? ''}
    >
      <div className="ds-message-author">
        {user ? (
          '你的问题'
        ) : (
          <>
            <span className="ds-assistant-mark">
              <StudioMark />
            </span>{' '}
            DS 助手
          </>
        )}
        {item.created_at && <span className="ds-message-time">{date(item.created_at)}</span>}
        {!user && item.content && (
          <Button
            aria-label="复制回答"
            type="text"
            size="small"
            icon={<CopyOutlined />}
            onClick={() => {
              navigator.clipboard.writeText(item.content);
              void message.success('回答已复制。');
            }}
          />
        )}
      </div>
      <div className="ds-prose">
        <ReactMarkdown remarkPlugins={[remarkGfm]}>{item.content}</ReactMarkdown>
      </div>
      {user && item.task_id && (showCancel || taskStatus === 'cancelled') && (
        <div className="ds-message-task-action">
          {taskStatus === 'cancelled' ? (
            <span>任务已取消</span>
          ) : (
            <CancelTaskButton
              taskId={item.task_id}
              sessionId={sid}
              onStopping={() => useUI.getState().choose(sid, item.task_id!)}
            />
          )}
        </div>
      )}
      {!user && resolution?.status === 'selected' && !!resolution.sources?.length && (
        <div className="ds-source-proof" aria-label="本轮使用的来源">
          <span>本轮来源</span>
          {resolution.sources.map((source) => (
            <Tag key={source.id}>{source.name}</Tag>
          ))}
          {originalQuestion && (
            <Button
              size="small"
              type="link"
              onClick={() => {
                useUI.getState().patch(sid, {
                  sourceMode: 'manual',
                  content: originalQuestion,
                  fileIds: [],
                  sourceIds: [],
                  tables: {},
                  base: undefined,
                  replyTo: undefined,
                });
                document
                  .querySelector<HTMLTextAreaElement>('textarea[aria-label="你的问题"]')
                  ?.focus();
              }}
            >
              改用其他来源
            </Button>
          )}
        </div>
      )}
      {failedTaskId && (
        <Button
          aria-label="重新运行本任务"
          size="small"
          icon={<ReloadOutlined />}
          loading={retrying}
          onClick={retry}
        >
          重新运行
        </Button>
      )}
      {!user &&
        versions.map((v) => (
          <ReportAttachment key={v.version ?? v.task_id} sid={sid} version={v} />
        ))}
      {!user && item.task_id && delivered && (
        <DeliveryReview
          taskId={item.task_id}
          artifactId={versions.flatMap((v) => v.artifacts ?? [])[0]?.artifact_id}
        />
      )}
    </article>
  );
}
export function Conversation({
  session,
  task,
  stream,
  health,
  files,
  onChooseData,
}: {
  session: Session;
  task?: Task;
  stream: { answer: string; progress: string; fallback: boolean; stage?: string };
  health?: Health;
  files: Dataset[];
  onChooseData: () => void;
}) {
  const live = !!task && !terminal.has(task.status);
  const canCancel = task?.status === 'queued' || task?.status === 'running';
  const [choosing, setChoosing] = useState(false);
  const cache = useQueryClient();
  const { message } = App.useApp();
  async function chooseSource(id: string, label: string) {
    if (!task || choosing) return;
    setChoosing(true);
    try {
      const next = await api.submit(
        session.session_id,
        {
          schema_version: '1.0',
          content: label,
          source_mode: 'auto',
          reply_to_task_id: task.task_id,
          source_choice_id: id,
        },
        ['source', task.task_id, id].join(':'),
      );
      useUI.getState().choose(session.session_id, next.task_id);
      await cache.invalidateQueries({ queryKey: ['session', session.session_id] });
    } catch (error) {
      void message.error(errorMessage(error));
    } finally {
      setChoosing(false);
    }
  }
  // Stage from the live stream when it is authoritative, else from the polled
  // task record; a per-second local timer keeps elapsed time visibly moving.
  const stageKey =
    stream.stage === 'analysis' || stream.stage === 'report' ? stream.stage : (task?.stage ?? '');
  const stageText = stageLabels[stageKey] ?? '';
  const [elapsed, setElapsed] = useState<number | null>(null);
  useEffect(() => {
    if (!live || !task?.created_at) return;
    const started = Date.parse(task.created_at);
    if (!Number.isFinite(started)) return;
    const update = () => setElapsed(Math.max(0, Math.round((Date.now() - started) / 1000)));
    update();
    const timer = setInterval(update, 1000);
    return () => clearInterval(timer);
  }, [live, task?.created_at]);
  const liveElapsed =
    elapsed == null
      ? ''
      : elapsed >= 60
        ? `${Math.floor(elapsed / 60)} 分 ${elapsed % 60} 秒`
        : `${elapsed} 秒`;
  const messages = conversationMessages(session, task);
  const logsByTask = new Map((session.question_logs ?? []).map((log) => [log.task_id, log]));
  const root = useRef<HTMLDivElement>(null);
  const bottom = useRef(true);
  const [newContent, setNewContent] = useState(false);
  const virtual = messages.length > 100;
  const list = useVirtualizer({
    count: virtual ? messages.length : 0,
    getScrollElement: () => root.current,
    estimateSize: () => 190,
    overscan: 6,
    getItemKey: (i) => messages[i]?.message_id ?? i,
  });
  const versionsByTask = new Map<string, Version[]>();
  session.report_versions?.forEach((v) =>
    versionsByTask.set(v.task_id, [...(versionsByTask.get(v.task_id) ?? []), v]),
  );
  const lastReply = new Map<string, number>();
  messages.forEach((m, i) => {
    if (m.role === 'assistant' && m.task_id) lastReply.set(m.task_id, i);
  });
  const scroll = () => {
    const node = root.current;
    if (!node) return;
    if (virtual) list.scrollToIndex(messages.length - 1, { align: 'end' });
    else node.scrollTop = node.scrollHeight;
    setNewContent(false);
    bottom.current = true;
  };
  useEffect(() => {
    bottom.current = true;
    setNewContent(false);
    const id = requestAnimationFrame(scroll);
    return () => cancelAnimationFrame(id);
  }, [session.session_id]);
  useEffect(() => {
    if (bottom.current) {
      const id = requestAnimationFrame(scroll);
      return () => cancelAnimationFrame(id);
    } else setNewContent(true);
  }, [messages.length, task?.status, stream.answer, stream.progress]);
  useEffect(() => {
    const viewport = root.current;
    if (!viewport || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(() => {
      if (bottom.current) {
        viewport.scrollTop = viewport.scrollHeight;
      }
    });
    observer.observe(viewport);
    return () => observer.disconnect();
  }, []);
  const render = (i: number) => {
    const m = messages[i];
    const currentTask = m.task_id && m.task_id === task?.task_id;
    const taskStatus = currentTask ? task?.status : logsByTask.get(m.task_id ?? '')?.status;
    const failedTaskId =
      task?.status === 'failed' && m.message_id === `final-${task.task_id}`
        ? task.task_id
        : undefined;
    return (
      <Message
        item={m}
        taskStatus={taskStatus}
        showCancel={!currentTask && (taskStatus === 'queued' || taskStatus === 'running')}
        delivered={
          lastReply.get(m.task_id ?? '') === i &&
          (m.task_id === task?.task_id ? task?.status : logsByTask.get(m.task_id ?? '')?.status) ===
            'succeeded'
        }
        failedTaskId={failedTaskId}
        resolution={
          m.task_id === task?.task_id
            ? task?.source_resolution
            : logsByTask.get(m.task_id ?? '')?.source_resolution
        }
        originalQuestion={logsByTask.get(m.task_id ?? '')?.question}
        sid={session.session_id}
        versions={
          lastReply.get(m.task_id ?? '') === i ? (versionsByTask.get(m.task_id ?? '') ?? []) : []
        }
      />
    );
  };
  return (
    <div className="ds-conversation">
      <div
        className="ds-chat-scroll"
        ref={root}
        onScroll={() => {
          const el = root.current;
          if (el) bottom.current = el.scrollHeight - el.scrollTop - el.clientHeight < 100;
        }}
      >
        {!messages.length ? (
          <Welcome sid={session.session_id} />
        ) : virtual ? (
          <div style={{ height: list.getTotalSize(), position: 'relative' }}>
            {list.getVirtualItems().map((v) => (
              <div
                key={v.key}
                data-index={v.index}
                ref={list.measureElement}
                style={{
                  position: 'absolute',
                  top: 0,
                  left: 0,
                  width: '100%',
                  transform: `translateY(${v.start}px)`,
                }}
              >
                {render(v.index)}
              </div>
            ))}
          </div>
        ) : (
          messages.map((m, i) => <div key={m.message_id}>{render(i)}</div>)
        )}
        {live && (
          <div className="ds-live-message" role="status">
            <span className="ds-live-dot" />
            {stageText && <Tag color="processing">{stageText}</Tag>}
            {liveElapsed && <span>已进行 {liveElapsed}</span>}
            {(task?.stages?.length ?? 0) > 0 && (
              <div className="ds-pipeline" aria-label="任务进度流程">
                {(() => {
                  const stages = task!.stages ?? [];
                  const currentIdx = stages.indexOf(stageKey);
                  return stages.map((s, i) => (
                    <span
                      key={s}
                      className={
                        i === currentIdx
                          ? 'ds-pipeline-active'
                          : i < currentIdx
                            ? 'ds-pipeline-done'
                            : 'ds-pipeline-todo'
                      }
                    >
                      {i > 0 && ' → '}
                      {i < currentIdx ? '✓ ' : ''}
                      {stageLabels[s] ?? s}
                    </span>
                  ));
                })()}
              </div>
            )}
            {task?.cancel_requested === true
              ? '已请求取消，正在等待任务停止。'
              : stream.progress ||
                (task!.status === 'queued' ? '问题已受理，正在排队。' : '正在分析，请稍候…')}
            {stream.answer && (
              <div className="ds-prose">
                <ReactMarkdown remarkPlugins={[remarkGfm]}>{stream.answer}</ReactMarkdown>
              </div>
            )}
            {stream.fallback && <small>实时连接暂不可用，已通过任务状态继续跟踪。</small>}
          </div>
        )}
        {task?.status === 'waiting_user' && (
          <div className="ds-clarification">
            <strong>需要补充信息</strong>
            {!!task.source_resolution?.choices?.length && (
              <div className="ds-source-choices" aria-label="可选来源或口径">
                {task.source_resolution.choices.map((option) => (
                  <Button
                    key={option.id}
                    disabled={choosing}
                    onClick={() => void chooseSource(option.id, option.label)}
                  >
                    {option.label}
                  </Button>
                ))}
              </div>
            )}
            <p>填写下方输入区继续；将关联原任务和来源。</p>
            <Button
              onClick={() => {
                useUI.getState().patch(session.session_id, {
                  sourceMode: task.source_resolution?.mode ?? 'manual',
                  replyTo: task.task_id,
                  base: undefined,
                  fileIds: task.spec.file_ids ?? [],
                  sourceIds: task.spec.database_source_ids ?? [],
                  tables: task.spec.database_tables ?? {},
                  outputs: task.spec.expected_outputs ?? [],
                });
                setTimeout(
                  () =>
                    document
                      .querySelector<HTMLTextAreaElement>('textarea[aria-label="你的问题"]')
                      ?.focus(),
                  80,
                );
              }}
            >
              补充说明
            </Button>
          </div>
        )}
      </div>
      {newContent && (
        <Button className="ds-new-content" icon={<ArrowDownOutlined />} onClick={scroll}>
          有新内容
        </Button>
      )}
      {canCancel && (
        <div className="ds-current-task-action" role="group" aria-label="当前问题的任务操作">
          <span>{task.status === 'queued' ? '任务正在排队' : stageText || '任务正在执行'}</span>
          <CancelTaskButton
            taskId={task.task_id}
            sessionId={session.session_id}
            requested={task.cancel_requested === true}
          />
        </div>
      )}
      <Composer
        sid={session.session_id}
        health={health}
        files={files}
        onChooseData={onChooseData}
      />
    </div>
  );
}
function Welcome({ sid }: { sid: string }) {
  const patch = useUI((s) => s.patch);
  const [loading, setLoading] = useState(false);
  const { message } = App.useApp();
  async function loadExample() {
    setLoading(true);
    try {
      const { file_ids } = await engineeringAPI<{ file_ids: string[] }>(
        '/sessions/' + sid + '/after-sales-example',
        {},
      );
      patch(sid, {
        content: '按2025-08-31生效的售后制度，计算售后工单超时率',
        sourceMode: 'auto',
        fileIds: [],
        sourceIds: undefined,
        tables: undefined,
        base: undefined,
        replyTo: undefined,
        outputs: [],
      });
      void message.success('本会话已有 ' + file_ids.length + ' 份合成示例资料');
    } catch (error) {
      void message.error(errorMessage(error));
    } finally {
      setLoading(false);
    }
  }
  return (
    <section className="ds-welcome" aria-labelledby="welcome-title">
      <div className="ds-welcome-intro">
        <div>
          <h2 id="welcome-title">从一个数据问题开始</h2>
          <p>直接提问，助手会从可用文件、知识库和数据库中匹配来源。</p>
        </div>
        <div className="ds-welcome-art" aria-hidden="true">
          <StudioMark />
        </div>
      </div>
      <div className="ds-prompt-list">
        {[
          {
            icon: <DotChartOutlined />,
            label: '查询指标',
            question: '白葡萄酒的平均 pH 值是多少？',
          },
          {
            icon: <FileTextOutlined />,
            label: '生成报告',
            question: '生成2017年Olist区域经营复盘报告',
          },
        ].map(({ icon, label, question }) => (
          <button
            key={label}
            type="button"
            onClick={() => {
              patch(sid, { content: question });
              document
                .querySelector<HTMLTextAreaElement>('textarea[aria-label="你的问题"]')
                ?.focus({ preventScroll: true });
            }}
          >
            <span className="ds-prompt-icon" aria-hidden="true">
              {icon}
            </span>
            <span>
              <strong>{label}</strong>
              <small>{question}</small>
            </span>
            <ArrowRightOutlined aria-hidden="true" />
          </button>
        ))}
      </div>
      <Button type="link" size="small" loading={loading} onClick={loadExample}>
        载入售后工单与制度示例
      </Button>
    </section>
  );
}
export function Composer({
  sid,
  health,
  files,
  onChooseData,
}: {
  sid: string;
  health?: Health;
  files: Dataset[];
  onChooseData?: () => void;
}) {
  const draft = useUI((s) => s.drafts[sid] ?? emptyDraft);
  const patch = useUI((s) => s.patch),
    choose = useUI((s) => s.choose);
  const query = useQueryClient();
  const { message } = App.useApp();
  const [busy, setBusy] = useState(false),
    [uncertain, setUncertain] = useState(false);
  const key = useRef<{ body: string; id: string } | null>(null);
  const composing = useRef(false);
  const inFlight = useRef(false);
  const sourceMode = draftSourceMode(draft);
  async function send() {
    if (inFlight.current || !draft.content.trim() || !health?.worker.ready) return;
    const payload = {
      schema_version: '1.0',
      content: draft.content,
      source_mode: sourceMode,
      ...(sourceMode === 'manual' ? { file_ids: draft.fileIds } : {}),
      expected_outputs: draft.outputs,
      ...(sourceMode === 'manual'
        ? { database_source_ids: draft.sourceIds ?? [], database_tables: draft.tables ?? {} }
        : {}),
      ...(draft.base ? { base_report_id: draft.base.id } : {}),
      ...(draft.replyTo ? { reply_to_task_id: draft.replyTo } : {}),
    };
    const body = JSON.stringify(payload);
    if (!key.current || key.current.body !== body) key.current = { body, id: crypto.randomUUID() };
    inFlight.current = true;
    setBusy(true);
    try {
      const result = await api.submit(sid, payload, key.current.id);
      choose(sid, result.task_id);
      if (useUI.getState().drafts[sid]?.content === draft.content)
        patch(sid, {
          content: '',
          base: undefined,
          replyTo: undefined,
          outputs: [],
          ...(sourceMode !== 'none'
            ? { sourceMode: 'auto', fileIds: [], sourceIds: undefined, tables: undefined }
            : {}),
        });
      key.current = null;
      setUncertain(false);
      void query.invalidateQueries({ queryKey: ['session', sid] });
      void query.invalidateQueries({ queryKey: ['sessions'] });
    } catch (e) {
      setUncertain(true);
      void message.error(errorMessage(e));
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }
  return (
    <div className="ds-composer">
      <label className="ds-question-label" htmlFor={`question-${sid}`}>
        你的问题
      </label>
      {draft.base && (
        <div className="ds-revision-banner">
          <Tag color="blue">修改报告</Tag>
          <span>{draft.base.label}</span>
          <Button
            type="text"
            size="small"
            icon={<CloseOutlined />}
            aria-label="退出报告修改"
            onClick={() => patch(sid, { base: undefined })}
          />
        </div>
      )}
      {draft.replyTo && (
        <div className="ds-revision-banner">
          <Tag>补充说明</Tag>关联原任务
          <Button
            type="text"
            size="small"
            aria-label="退出补充说明"
            icon={<CloseOutlined />}
            onClick={() => patch(sid, { replyTo: undefined })}
          />
        </div>
      )}
      {sourceMode === 'manual' && !!draft.fileIds.length && (
        <div className="ds-selected-files">
          {draft.fileIds.map((id) => (
            <Tag
              key={id}
              closable
              onClose={() => patch(sid, { fileIds: draft.fileIds.filter((x) => x !== id) })}
            >
              {files.find((f) => f.file_id === id)?.name || '已登记文件'}
            </Tag>
          ))}
        </div>
      )}
      <div className="ds-input-box">
        <Input.TextArea
          id={`question-${sid}`}
          aria-label="你的问题"
          placeholder={
            draft.base ? '说明要修改的部分，其余内容将保留…' : '问一个指标，或描述你需要的分析报告…'
          }
          value={draft.content}
          maxLength={20000}
          autoSize={{ minRows: 2, maxRows: 7 }}
          onChange={(e) => patch(sid, { content: e.target.value })}
          onCompositionStart={() => (composing.current = true)}
          onCompositionEnd={() => (composing.current = false)}
          onKeyDown={(e) => {
            if (
              e.key === 'Enter' &&
              !e.shiftKey &&
              !composing.current &&
              !e.nativeEvent.isComposing &&
              e.nativeEvent.keyCode !== 229
            ) {
              e.preventDefault();
              void send();
            }
          }}
        />
        <Button
          type="primary"
          aria-label="发送问题"
          icon={<ArrowUpOutlined />}
          loading={busy}
          disabled={!draft.content.trim() || !health?.worker.ready}
          onClick={send}
        >
          {busy ? '提交中' : '发送'}
        </Button>
      </div>
      <div className="ds-composer-context">
        <div className="ds-source-mode">
          <label htmlFor="ds-source-mode">本次数据</label>
          <Select
            id="ds-source-mode"
            aria-label="数据来源模式"
            virtual={false}
            value={sourceMode}
            onChange={(mode) =>
              patch(sid, {
                sourceMode: mode,
                ...(mode === 'none'
                  ? { fileIds: [], sourceIds: [], tables: {}, base: undefined, outputs: [] }
                  : {}),
                ...(mode === 'auto'
                  ? { sourceIds: undefined, tables: undefined, fileIds: [] }
                  : {}),
              })
            }
            options={[
              { value: 'auto', label: '自动选择' },
              { value: 'manual', label: '手动限定' },
              { value: 'none', label: '不用数据' },
            ]}
          />
        </div>
        {onChooseData && (
          <Button
            type="text"
            icon={<PaperClipOutlined aria-hidden="true" />}
            aria-haspopup="dialog"
            onClick={onChooseData}
          >
            {sourceMode === 'manual' ? '选择数据' : '添加数据'}
          </Button>
        )}
        {sourceMode === 'manual' && (
          <span>
            {draft.fileIds.length} 份文件 · {draft.sourceIds?.length ?? 0} 个数据库来源
          </span>
        )}
        <Select
          aria-label="报告输出格式"
          disabled={sourceMode === 'none'}
          mode="multiple"
          placeholder="报告格式"
          value={draft.outputs}
          onChange={(outputs) => patch(sid, { outputs })}
          options={[
            { value: 'html', label: 'HTML 报告' },
            { value: 'xlsx', label: 'Excel 报告' },
          ]}
        />
      </div>
      <div className="ds-composer-foot">
        <span>
          {uncertain
            ? '暂未确认发送成功，可再次发送同一问题。'
            : !health
              ? '正在连接服务…'
              : !health.worker.ready
                ? '分析服务正在启动，稍后可发送。'
                : !health.models_configured
                  ? '模型服务未配置，确定性指标仍可查询。'
                  : draft.content
                    ? `Enter 发送 · ${draft.content.length}/20000`
                    : 'Enter 发送 · Shift + Enter 换行'}
        </span>
      </div>
    </div>
  );
}
