# 架构说明

本地交付的检查点、后台索引、MCP 授权与部署边界见 [全方案补全：实现与验收](全方案补全_实现与验收.md)。工作流恢复采用官方 SQLite/PostgreSQL Saver；默认单协调器，可显式启用 PostgreSQL 租约与共享文件系统下的多个 Worker。接管、fencing、持久预算及双实例故障证据见 [多 Worker 验收](多Worker租约_实现与故障验收.md)。尚未在独立物理服务器上完成验收。

```mermaid
flowchart TD
    User[用户] --> UI[React / TypeScript 对话工作台]
    UI --> API[FastAPI]
    API --> Queue[本地任务队列与事件日志]
    Queue --> Worker[独立任务 Worker]
    Worker --> Main[主 Agent · Deep Agents]
    Main --> Analyst[数据分析 Agent · 独立记忆]
    Main --> Designer[报告 Agent · 独立记忆]
    Main --> KB[只读知识库]
    Analyst --> KB
    Designer --> KB
    Analyst --> Files[本轮授权文件]
    Analyst --> PG[PostgreSQL 只读身份]
    Analyst --> Sandbox[受限 Docker 执行]
    PG --> Evidence[完整查询结果与来源快照]
    Sandbox --> Evidence
    Files --> Evidence
    Evidence --> Designer
    Designer --> Reports[不可变版本报告 · HTML / Excel]
    Reports --> UI
    Queue --> Stream[SSE 进度与已验证结果]
    Stream --> UI
```

主 Agent 选择工具和委派范围；固定指标可走直接计算路径，复杂问题进入专家流程。角色使用隔离的上下文与专家记忆。技能是经过项目适配的方法指导，不授予额外的数据或执行权限。

SQL 通过受控只读查询入口执行，完整结果、SQL、元数据及哈希登记为分析证据；数据库没有启用时仍可分析上传文件。Python 只在禁网、非 root、资源受限的容器内执行，输入只读挂载，宿主机凭据不进入容器。

报告层负责核验分析来源、指标引用和安全 SVG。修订以指定版本、哈希与修改目标为基础，未修改内容继承，输出新文件，不覆盖原件。报告附件按任务绑定到相应助手回复。

事件与 Token 用量按任务记录。流式进度改善等待体验；模型思考内容不作为公共流协议。上下文优化保留完整用户需求、来源选择、分析 ID、报告版本和修改目标，不以缩小问题代替性能优化。

React 前端由 FastAPI 同源提供，开发时由 Vite 代理 API。TanStack Query 管理服务器状态，Zustand 仅管理按会话隔离的草稿、选择和主题，不持久化密钥或完整历史。SSE 按任务订阅并按序列去重，失败时继续轮询已有任务；只有明确发送操作创建任务。报告在有内容安全策略的沙箱 iframe 中预览，下载与修订继续由后端验证。

## 可选七角色工作流

启用 `WORKFLOW_V2_ENABLED` 后，复杂任务由主控交给规划角色，以通过应用校验的 DAG 按需调用检索、SQL、Python/统计、校验与报告角色。外层使用 LangGraph，现有数据与报告工具继续负责授权和交付。简单指标、已验证结果排版和已有报告局部修订保留原快速路径。

每个节点使用独立 TaskRuntime，最多两个专家节点并行；共享预算原子预留，节点交付、尝试和业务检查点写入原任务账本。失败重试通过关联新任务复核并复用合法完成节点，校验与报告重新执行。当前没有原生工具栈原地恢复或跨机 Worker 租约。

任务检查面板可查看节点、依赖、校验与指标证据，工程中心展示当前启用模式和七角色能力集合。具体实现、验证及边界见 [七 Agent 工作流实施指南](七Agent工作流_实施与验收.md) 和 [编排决策记录](adr/001-seven-role-workflow.md)。
