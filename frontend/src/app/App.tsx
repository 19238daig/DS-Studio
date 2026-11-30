import { Component, lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react';
import type { ReactNode } from 'react';
import {
  BrowserRouter,
  Link,
  Navigate,
  Route,
  Routes,
  useNavigate,
  useParams,
} from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
  App as AntApp,
  Alert,
  Badge,
  Button,
  Drawer,
  Grid,
  Dropdown,
  Input,
  Modal,
  Select,
  Tooltip,
} from 'antd';
import {
  MessageOutlined,
  FolderOpenOutlined,
  HistoryOutlined,
  BookOutlined,
  ControlOutlined,
  DownOutlined,
  PlusOutlined,
  DeleteOutlined,
  MenuFoldOutlined,
  SearchOutlined,
  DatabaseOutlined,
  InfoCircleOutlined,
  MoonOutlined,
  SunOutlined,
  ReloadOutlined,
  MoreOutlined,
  EditOutlined,
  ClearOutlined,
} from '@ant-design/icons';
import { api } from '../shared/api/client';
import { terminal } from '../shared/api/types';
import { useUI } from '../shared/state';
import { Blank, ErrorNotice, errorMessage, Loading, Status } from '../shared/ui';
import { SourcePicker, useFiles } from '../features/datasets/Sources';
import { TaskInspector, ActivityPage } from '../features/tasks/Tasks';
import { Conversation } from '../features/conversation/Conversation';
import { ReportsPage, ReportViewer } from '../features/reports/Reports';
import { useTaskStream } from '../features/tasks/useTaskStream';
import styles from './App.module.css';
import { StudioMark } from '../shared/StudioMark';
import { AuthGate, AccountControl } from '../features/engineering/Accounts';
const Memory = lazy(() => import('../features/memory/Memory'));
const Engineering = lazy(() => import('../features/engineering/Engineering'));

class ErrorBoundary extends Component<{ children: ReactNode }, { error: Error | null }> {
  state: { error: Error | null } = { error: null };
  static getDerivedStateFromError(error: Error) {
    return { error };
  }
  render() {
    return this.state.error ? (
      <div className="ds-fatal">
        <h1>页面暂时无法显示</h1>
        <p>已保存的任务与报告仍在后端。重新加载页面恢复连接。</p>
        <Button onClick={() => location.reload()}>重新加载</Button>
      </div>
    ) : (
      this.props.children
    );
  }
}
export function App() {
  return (
    <ErrorBoundary>
      <AuthGate>
      <BrowserRouter>
        <Routes>
          <Route path="/" element={<Home />} />
          <Route path="/sessions/:sessionId/:page" element={<Workbench />} />
          <Route path="/sessions/:sessionId/reports/:artifactId" element={<Workbench />} />
          <Route
            path="*"
            element={
              <Blank title="页面不存在">
                <Link to="/">返回工作台</Link>
              </Blank>
            }
          />
        </Routes>
      </BrowserRouter>
      </AuthGate>
    </ErrorBoundary>
  );
}
function useSessions() {
  return useQuery({
    queryKey: ['sessions'],
    queryFn: ({ signal }) => api.sessions(signal),
    staleTime: 30000,
  });
}
function Home() {
  const sessions = useSessions();
  const navigate = useNavigate();
  const query = useQueryClient();
  const [busy, setBusy] = useState(false);
  const { message } = AntApp.useApp();
  async function create() {
    setBusy(true);
    try {
      const s = await api.create();
      await query.invalidateQueries({ queryKey: ['sessions'] });
      navigate(`/sessions/${s.session_id}/chat`);
    } catch (e) {
      void message.error(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }
  if (sessions.isPending) return <Loading />;
  if (sessions.error)
    return (
      <div className="ds-fatal">
        <ErrorNotice error={sessions.error} retry={() => void sessions.refetch()} />
      </div>
    );
  if (sessions.data?.items[0])
    return <Navigate replace to={`/sessions/${sessions.data.items[0].session_id}/chat`} />;
  return (
    <div className="ds-onboarding">
      <span className="ds-brand-mark">
        <StudioMark />
      </span>
      <h1>DS Studio</h1>
      <p>创建对话后即可提问，助手会为本次分析匹配可用来源。</p>
      <Button type="primary" size="large" icon={<PlusOutlined />} loading={busy} onClick={create}>
        创建第一个对话
      </Button>
    </div>
  );
}
const tabs = [
  { key: 'chat', label: '数据对话', icon: MessageOutlined },
  { key: 'data', label: '数据与知识库', icon: DatabaseOutlined },
  { key: 'reports', label: '文件与报告', icon: FolderOpenOutlined },
  { key: 'activity', label: '提问日志', icon: HistoryOutlined },
  { key: 'memory', label: 'Agent 记忆', icon: BookOutlined },
  { key: 'engineering', label: '工程中心', icon: ControlOutlined },
];
function WorkspaceNav({ sid, view }: { sid: string; view: string }) {
  const navigate = useNavigate();
  const [menuOpen, setMenuOpen] = useState(false);
  const tools = tabs.slice(3);
  const activeTool = tools.some((tool) => tool.key === view);
  return (
    <nav className={styles.tabs} aria-label="工作台导航">
        {tabs.slice(0, 3).map(t => (
          <Link key={t.key} aria-current={view === t.key ? 'page' : undefined}
            to={`/sessions/${sid}/${t.key}`}>
            <t.icon aria-hidden="true" /><span>{t.label}</span>
          </Link>
        ))}
      <Dropdown
        trigger={['click']}
        open={menuOpen}
        onOpenChange={setMenuOpen}
        menu={{
          selectable: true,
          selectedKeys: activeTool ? [view] : [],
          items: tools.map((tool) => ({ key: tool.key, label: tool.label, icon: <tool.icon aria-hidden="true" /> })),
          onClick: ({ key }) => {
            setMenuOpen(false);
            navigate(`/sessions/${sid}/${key}`);
          },
        }}
      >
        <Button
          type="text"
          className={activeTool ? styles.activeTools : undefined}
          aria-haspopup="menu"
          aria-expanded={menuOpen}
        >
          更多工具 <DownOutlined aria-hidden="true" />
        </Button>
      </Dropdown>
    </nav>
  );
}
function Workbench() {
  const { sessionId: sid = '', page, artifactId } = useParams();
  const screens = Grid.useBreakpoint();
  const isDesktop = screens.lg !== false;
  const view = artifactId ? 'reports' : (page ?? 'chat');
  const navigate = useNavigate(),
    query = useQueryClient();
  const { message } = AntApp.useApp();
  const sessions = useSessions();
  const session = useQuery({
    queryKey: ['session', sid],
    queryFn: ({ signal }) => api.session(sid, signal),
    enabled: !!sid,
  });
  const health = useQuery({
    queryKey: ['health'],
    queryFn: ({ signal }) => api.health(signal),
    refetchInterval: 10000,
  });
  const { files } = useFiles(sid);
  const theme = useUI((s) => s.theme),
    toggle = useUI((s) => s.toggleTheme),
    choose = useUI((s) => s.choose);
  const chosen = useUI((s) => s.chosen[sid]);
  const streamConnectedRef = useRef(false);
    const pending = session.data?.question_logs?.findLast((l) => !terminal.has(l.status))?.task_id;
  const tid = chosen ?? pending ?? session.data?.question_logs?.at(-1)?.task_id;
  const task = useQuery({
    queryKey: ['task', tid],
    queryFn: ({ signal }) => api.task(tid!, signal),
    enabled: !!tid,
    refetchInterval: (q) =>
      q.state.data && terminal.has(q.state.data.status)
        ? false
        : q.state.data?.cancel_requested === true
          ? 1000
          : streamConnectedRef.current
            ? 10000
            : 3000,
  });
  const onFinal = useCallback(() => {
    void query.invalidateQueries({ queryKey: ['task', tid] });
    void query.invalidateQueries({ queryKey: ['session', sid] });
    void query.invalidateQueries({ queryKey: ['sessions'] });
  }, [query, tid, sid]);
  const stream = useTaskStream(
    tid,
    !!(tid && task.data && !terminal.has(task.data.status) && health.data?.streaming.enabled),
    onFinal,
  );
  streamConnectedRef.current = stream.connected;
  useEffect(() => {
    if (task.data && terminal.has(task.data.status)) {
      void query.invalidateQueries({ queryKey: ['session', sid] });
      void query.invalidateQueries({ queryKey: ['files', sid] });
      void query.invalidateQueries({ queryKey: ['kb'] });
    }
  }, [sid, tid, task.data?.status, query]);
  const [left, setLeft] = useState(false),
    [right, setRight] = useState(false),
    [filter, setFilter] = useState(''),
    [allSessions, setAllSessions] = useState(false),
    [choosingData, setChoosingData] = useState(false),
    [actionBusy, setActionBusy] = useState(false),
    [confirmAction, setConfirmAction] = useState<{ action: 'delete' | 'clear'; id: string }>(),
    [renaming, setRenaming] = useState<{ id: string; title: string }>();
  useEffect(() => {
    const resize = () => {
      if (window.innerWidth >= 1024) setLeft(false);
      if (window.innerWidth >= 1280) setRight(false);
    };
    window.addEventListener('resize', resize);
    return () => window.removeEventListener('resize', resize);
  }, []);
  async function create() {
    try {
      const next = await api.create();
      await query.invalidateQueries({ queryKey: ['sessions'] });
      navigate(`/sessions/${next.session_id}/chat`);
      setLeft(false);
    } catch (e) {
      void message.error(errorMessage(e));
    }
  }
  async function remove(id: string) {
    setActionBusy(true);
    try {
      await api.removeSession(id);
      useUI.getState().forget(id);
      query.removeQueries({ queryKey: ['session', id] });
      query.removeQueries({ queryKey: ['files', id] });
      await query.invalidateQueries({ queryKey: ['sessions'] });
      setConfirmAction(undefined);
      if (id === sid) navigate('/');
    } catch (e) {
      void message.error(errorMessage(e));
    } finally {
      setActionBusy(false);
    }
  }
  async function clear(id: string) {
    setActionBusy(true);
    try {
      await api.clearSession(id);
      useUI.getState().forget(id);
      query.removeQueries({ queryKey: ['session', id] });
      await query.invalidateQueries({ queryKey: ['sessions'] });
      await query.invalidateQueries({ queryKey: ['task'] });
      setConfirmAction(undefined);
      void message.success('对话记录已清空，上传的文件保留。');
    } catch (e) {
      void message.error(errorMessage(e));
    } finally {
      setActionBusy(false);
    }
  }
  async function rename() {
    if (!renaming) return;
    const title = renaming.title.trim();
    if (!title) {
      void message.error('会话标题不能为空。');
      return;
    }
    setActionBusy(true);
    try {
      await api.renameSession(renaming.id, title);
      await query.invalidateQueries({ queryKey: ['sessions'] });
      if (renaming.id === sid) void query.invalidateQueries({ queryKey: ['session', sid] });
      setRenaming(undefined);
      void message.success('会话已重命名。');
    } catch (e) {
      void message.error(errorMessage(e));
    } finally {
      setActionBusy(false);
    }
  }
  const sessionFilter = filter.trim().toLowerCase();
  const matchingSessions = (sessions.data?.items ?? []).filter((session) =>
    session.title.toLowerCase().includes(sessionFilter),
  );
  const visibleSessions = allSessions || sessionFilter
    ? matchingSessions
    : matchingSessions.filter((session, index) => index < 8 || session.session_id === sid);
  const side = (
    <>
      <div className={styles.brand}>
        <span className="ds-brand-mark">
          <StudioMark />
        </span>
        <div>
          <strong>DS Studio</strong>
          <small>数据分析工作台</small>
        </div>
      </div>
      <AccountControl />
      <Button type="primary" block icon={<PlusOutlined aria-hidden="true" />} onClick={create}>
        新建对话
      </Button>
      <div className="ds-section-title ds-recent-label">最近会话</div>
      <Input
        aria-label="搜索会话"
        placeholder="搜索对话"
        prefix={<SearchOutlined />}
        value={filter}
        onChange={(e) => setFilter(e.target.value)}
        allowClear
      />
      <nav className={styles.sessionList} aria-label="最近会话">
        {visibleSessions.map((s) => (
            <div
              key={s.session_id}
              className={`${styles.sessionItem} ${s.session_id === sid ? styles.activeSession : ''}`}
            >
              <Link to={`/sessions/${s.session_id}/chat`} aria-current={s.session_id === sid ? 'true' : undefined} onClick={() => setLeft(false)}>
                <span>{s.title || '新会话'}</span>
              </Link>
              <Dropdown
                trigger={['click']}
                menu={{
                  items: [
                    { key: 'rename', icon: <EditOutlined aria-hidden="true" />, label: '重命名' },
                    { key: 'clear', icon: <ClearOutlined aria-hidden="true" />, label: '清空记录' },
                    { key: 'delete', icon: <DeleteOutlined aria-hidden="true" />, label: '删除对话', danger: true },
                  ],
                  onClick: ({ key }) => {
                    if (key === 'rename') setRenaming({ id: s.session_id, title: s.title || '' });
                    else setConfirmAction({ action: key as 'clear' | 'delete', id: s.session_id });
                  },
                }}
              >
                <Button
                  aria-label={`会话操作：${s.title || '新会话'}`}
                  className={styles.sessionActions}
                  type="text"
                  size="small"
                  icon={<MoreOutlined />}
                />
              </Dropdown>
            </div>
          ))}
      </nav>
      {sessionFilter && !visibleSessions.length && <p className="ds-hint">没有找到匹配的对话。</p>}
      {!sessionFilter && matchingSessions.length > 8 && (
        <Button type="text" block aria-expanded={allSessions} onClick={() => setAllSessions(!allSessions)}>
          {allSessions ? '收起较早对话' : '查看较早对话'}
        </Button>
      )}
    </>
  );
  const inspector = (
    <>
      <div className={styles.inspectorHead}>
        {session.data?.question_logs?.length ? (
          <Select
            aria-label="选择任务记录"
            size="small"
            className="ds-full"
            value={tid}
            onChange={(id) => choose(sid, id)}
            options={[...(session.data?.question_logs ?? [])]
              .reverse()
              .map((l) => ({ value: l.task_id, label: l.question }))}
          />
        ) : null}
      </div>
      {task.error && <ErrorNotice error={task.error} retry={() => void task.refetch()} />}
      <TaskInspector key={tid ?? sid} task={task.data} files={files} sid={sid} liveStage={stream.stage} />
    </>
  );
  return (
    <div className={styles.shell}>
      {isDesktop && <aside className={styles.sidebar}>{side}</aside>}
      <main className={styles.main}>
        <header className={styles.topbar}>
          <div className={styles.pageIdentity}>
            <Button
              className="ds-mobile-nav"
              aria-label="打开会话列表"
              aria-haspopup="dialog"
              aria-expanded={left}
              icon={<MenuFoldOutlined />}
              onClick={() => setLeft(true)}
            />
            <div className={styles.heading}>
              <h1>{tabs.find((t) => t.key === view)?.label ?? '数据对话'}</h1>
              <p title={session.data?.title}>{session.data?.title || '正在载入会话…'}
                {session.data?.channel === 'feishu' && ' · 飞书会话，仅本人可见'}
              </p>
            </div>
          </div>
          <div className={styles.topActions}>
            <Badge
              status={health.error ? 'error' : health.data?.worker.ready ? 'success' : 'warning'}
              text={
                health.error
                  ? '服务连接中断'
                  : health.data?.worker.ready
                    ? '分析服务已就绪'
                    : '分析服务准备中'
              }
            />
            <Tooltip title="重新读取会话">
              <Button
                aria-label="刷新当前会话"
                className={styles.refresh}
                type="text"
                icon={<ReloadOutlined />}
                onClick={() => {
                  void session.refetch();
                  if (tid) void task.refetch();
                }}
              />
            </Tooltip>
            <Button
              aria-label={theme === 'light' ? '切换深色主题' : '切换浅色主题'}
              type="text"
              icon={theme === 'light' ? <MoonOutlined /> : <SunOutlined />}
              onClick={toggle}
            />
            {view !== 'engineering' && <Button
              className={styles.taskDetails}
              aria-haspopup="dialog"
              aria-expanded={right}
              icon={<InfoCircleOutlined aria-hidden="true" />}
              onClick={() => setRight(true)}
            >
              任务详情
            </Button>}
          </div>
        </header>
        <div className={styles.viewHeader}>
          <WorkspaceNav sid={sid} view={view} />
          {view === 'chat' && task.data && (
            <div className={styles.latestStatus}><Status state={task.data.status} /></div>
          )}
        </div>
        {health.error && (
          <Alert type="warning" showIcon title="后端连接暂不可用，已保存的数据不会被清除。" />
        )}
        <div className={`${styles.workspace} ${view === 'chat' ? styles.chatWorkspace : ''}`}>
          <section className={styles.content} aria-label="当前工作区">
            {session.isPending ? (
              <Loading />
            ) : session.error ? (
              <ErrorNotice error={session.error} retry={() => void session.refetch()} />
            ) : session.data ? (
              <>
                {view === 'chat' ? (
                    <Conversation
                      session={session.data}
                      task={task.data}
                      stream={stream}
                      health={health.data}
                      files={files}
                      onChooseData={() => setChoosingData(true)}
                    />
                ) : view === 'data' ? (
                  <div className="ds-page-content">
                    <div className="ds-page-heading">
                      <div>
                        <h2>数据与知识库</h2>
                        <p>浏览可用来源、检查字段，或限定下次提问使用的数据。</p>
                      </div>
                      <DatabaseOutlined />
                    </div>
                    <SourcePicker key={sid} sid={sid} health={health.data} expanded />
                  </div>
                ) : view === 'reports' ? (
                  <ReportsPage session={session.data} />
                ) : view === 'activity' ? (
                  <ActivityPage
                    session={session.data}
                    onChoose={(id) => {
                      choose(sid, id);
                      setRight(true);
                    }}
                  />
                ) : view === 'engineering' ? (
                  <Suspense fallback={<Loading />}><Engineering /></Suspense>
                ) : view === 'memory' ? (
                  <Suspense fallback={<Loading />}>
                    <Memory />
                  </Suspense>
                ) : (
                  <Blank title="页面不存在" />
                )}
                {artifactId && (
                  <ReportViewer sid={sid} artifactId={artifactId} session={session.data} />
                )}
              </>
            ) : null}
          </section>
        </div>
      </main>
      <Drawer
        title="我的会话"
        placement="left"
        open={left}
        onClose={() => setLeft(false)}
        size="min(320px, 100vw)"
        className="ds-side-drawer"
      >
        {side}
      </Drawer>
      <Drawer title="任务与来源" open={right} onClose={() => setRight(false)} size="min(440px, 100vw)" destroyOnHidden>
        {inspector}
      </Drawer>
      <Drawer
        title="添加或选择数据"
        open={choosingData}
        onClose={() => setChoosingData(false)}
        size="min(460px, 100vw)"
        destroyOnHidden
        extra={<Button onClick={() => setChoosingData(false)}>返回提问</Button>}
      >
        <SourcePicker key={sid} sid={sid} health={health.data} />
      </Drawer>
      <Modal
        title={confirmAction?.action === 'clear' ? '清空对话记录？' : '删除对话？'}
        open={!!confirmAction}
        onCancel={() => setConfirmAction(undefined)}
        onOk={() => {
          if (!confirmAction) return;
          return confirmAction.action === 'clear' ? clear(confirmAction.id) : remove(confirmAction.id);
        }}
        confirmLoading={actionBusy}
        okText={confirmAction?.action === 'clear' ? '清空记录' : '删除对话'}
        cancelText="取消"
        okButtonProps={{ danger: true }}
      >
        {confirmAction?.action === 'clear' ? (
          <p>将删除该会话的聊天记录、任务与生成的报告；已上传的文件和数据源保留，可以继续提问。</p>
        ) : (
          <p>
            将删除该会话的全部消息、任务、报告和上传文件；知识库与其他会话不受影响。正在执行的任务请先取消并等待结束。
          </p>
        )}
      </Modal>
      <Modal
        title="重命名会话"
        open={!!renaming}
        onCancel={() => setRenaming(undefined)}
        onOk={rename}
        confirmLoading={actionBusy}
        okText="保存"
        cancelText="取消"
      >
        <Input
          aria-label="会话名称"
          value={renaming?.title ?? ''}
          maxLength={200}
          onChange={(e) => setRenaming((r) => (r ? { ...r, title: e.target.value } : r))}
          onPressEnter={rename}
          autoFocus
        />
      </Modal>
    </div>
  );
}
