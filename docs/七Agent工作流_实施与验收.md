# 七 Agent 工作流：实施与验收

日期：2026-11-14（Asia/Shanghai）。本文保留第一轮核心实现的历史验收；当时未调用付费模型。后续后台索引、记忆治理、官方检查点、远程授权、真实评测及独立 HTTPS 交付已经继续实施，最新状态与预算见 [全方案补全：实现与验收](全方案补全_实现与验收.md)。未提交、推送或公开部署。

## 已实现的范围

- `src/roles/registry.py` 定义七角色能力：主控、规划、检索、SQL、Python/统计、校验、报告。
- `src/workflows/contracts.py` 定义类型化计划、节点交付和校验结果；拒绝环、缺依赖、非法引用、越权来源及绕过校验发布报告的计划。
- 外层 LangGraph 推进有界任务 DAG；节点可有限并行，最多两个。每个专家使用独立 TaskRuntime，显式复制线程上下文，统一共享模型/Token/工具预算。
- SQL 角色复用当前 pglast、只读账号与快照入口；新 DAG 中 Python 角色的实际工具节点不提供 SQL 执行工具。
- `src/semantic_query.py` 增加封闭业务语义查询：支持六个 Olist 目录指标、客户州/购买月维度、日期/州过滤、受限排序与 Top N；先按订单预聚合商品和支付，避免多对多关联金额倍增。实际 SQL 测试覆盖这个陷阱及日期边界。
- Verifier 先读取应用硬校验和已登记指标、定义、SQL 与哈希；模型不能覆盖硬校验失败。反馈只重跑指定上游及受影响后继，无关分支保留。
- 检索引用只能提交该节点实际返回的片段 ID，保存原文片段、文件版本和位置；恢复时复核授权与来源哈希。
- 节点状态、尝试、结果和预算保存在现有任务账本。平台开启时复用 PostgreSQL 事务存储；本地模式使用带锁的原子 JSON 写入。
- 手动重试继续创建关联新任务；只复用来源、权限、实现、模型配置仍匹配的已完成证据节点。校验与报告节点重新执行，旧任务记录保留。
- HTTP 新增工作流、节点与证据只读接口；MCP 新增结构化检查工具，分析提交补幂等键。
- 前端任务检查面板显示计划节点、依赖、执行尝试、错误、校验与预算，按需展开证据；桌面侧栏和手机抽屉都支持。
- 新增 GitHub Actions 后端/前端检查配置，新增不付费的隔离合成文件对照脚本。

## 启用与回退

本轮不修改私有 `.env`，不自动重启正在运行的服务。新增功能默认关闭。

在本机配置中增加：

```dotenv
WORKFLOW_V2_ENABLED=true
WORKFLOW_MAX_NODES=8
WORKFLOW_MAX_PARALLEL=2
WORKFLOW_NODE_ATTEMPTS=2
WORKFLOW_MAX_MODEL_CALLS=12
WORKFLOW_TOKEN_BUDGET=160000
WORKFLOW_TIMEOUT_SECONDS=300
```

按现有启动说明停止空闲 API/Worker 并重新启动。Compose 已透传这些变量，构建后同样生效。执行中旧任务不会被强行迁移。

可选设置 `PLANNER_MODEL`、`RETRIEVER_MODEL`、`SQL_ANALYST_MODEL`、`VERIFIER_MODEL`。未填写时，SQL 沿用分析模型，其余新增角色沿用主控模型。各角色继续使用现有 provider fallback。

Token 预算采用模型返回的实际用量；无用量时保留预估值，预留包含上下文字符估算与最大输出。它是调度预算，不是对供应商账单的严格保证。配置过紧可能让复杂任务停在校验或报告前，需要根据实测调整。服务商瞬时重试、备用提供商尝试均进入共享调用预算。

回退只需关闭 `WORKFLOW_V2_ENABLED` 并重启空闲服务，历史任务、报告和证据不删除。只读旧数据不要求新增数据库迁移。

## 验证入口

```powershell
# 新增 DAG、预算、隔离、恢复、权限、HTTP/MCP 检查
.venv\Scripts\python.exe -m pytest tests/test_workflow_contracts.py tests/test_workflow_execution.py tests/test_workflow_api.py tests/test_mcp_server.py -q

# 使用独立临时 PostgreSQL 集群、真实文件与报告工具，模型响应脚本化
.venv\Scripts\python.exe -m pytest tests/test_workflow_database.py -q

# 原有完整质量门禁
powershell -ExecutionPolicy Bypass -File scripts/ci.ps1

# 对照入口：默认不调用付费模型，不连接本机业务库
.venv\Scripts\python.exe scripts/eval_workflows.py --variant dag --max-cases 5
.venv\Scripts\python.exe scripts/eval_workflows.py --variant legacy --max-cases 5

# 官方 SDK 客户端 + 独立 stdio Server + Worker；可选真实本地 OTLP/HTTP 接收
.venv\Scripts\python.exe scripts/smoke_mcp.py --with-otel
```

本机独立数据库集成使用既有测试夹具中的 PG18 工具；缺少该工具的机器按环境跳过。GitHub Linux CI 的离线回归不能代替本机实际数据库测试。

前端在 `frontend/` 运行 `npm run typecheck`、`npm test`、`npm run build`、`npm run test:e2e`。新增浏览器用例用合成 API 响应展示节点和证据，不把 UI 夹具冒充真实 Agent 运行。

## 本轮实际验收记录

| 检查 | 结果 | 证据位置 |
| --- | --- | --- |
| 后端完整回归 | 778 通过、10 按环境跳过，0 失败 | `.runtime/workflow-upgrade/backend-final.xml` |
| 工作流/协议/模型适配等重点回归 | 83 通过，包含在完整套件覆盖范围内，不额外相加 | `.runtime/workflow-upgrade/final-focused.xml` |
| 封闭语义查询最终检查 | 8 通过；包含金额关联放大、缺失客户维度不丢订单、日期边界 | `.runtime/workflow-upgrade/semantic-final.xml` |
| 前端单元测试 | 12 通过 | `npm test` |
| 前端类型检查和构建 | 通过；构建仍提示已有组件包体积较大 | `npm run typecheck`、`npm run build` |
| 浏览器端到端 | 12 通过，包含工程中心七角色状态、桌面与手机节点视图 | `frontend/test-results/` |
| 七角色实际工具链 | 通过，临时 PostgreSQL + 文件 + 报告工具，七个模型角色均实际调用 | `tests/test_workflow_database.py` |
| 跨进程 MCP | 通过，官方 SDK 客户端、stdio Server、Worker、幂等与结构化证据 | `.runtime/workflow-mcp/fa608bbfe5114ec19a0b6f3ac509792b/result.json` |
| 实际 OTLP/HTTP 接收 | 47 个 span、2 个工作流节点 span，节点属于同一 Trace；未导出提示词/原始表 | 同目录 `otel-receipt.json` |
| 合成文件契约对照 | DAG 与 legacy 各 5/5，通过率不作为模型质量成绩 | `.runtime/workflow-evaluations/` |
| 当前环境依赖检查 | `pip check` 通过；补齐 SOCKS 环境所需 socksio | 本机 `.venv`、`requirements.lock` |

初次全量回归中的预算替身兼容失败已修复；本机 SOCKS 代理缺失的依赖已补齐，之后重新运行完整套件得到上表成绩。旧失败 XML 保留，不替换为成功记录。新增代码和原有本地修改尚未形成发布提交；CI 配置未在远端执行。

完整回归后发现的客户维度缺失边界另以最终语义查询用例验证。不能把相互重叠的测试批次相加成独立用例总数，也不能把脚本化模型测试写成七 Agent 真实模型准确率。

## 真实模型实验

对照脚本支持 `--live`、`--variant legacy|dag`、`--max-cases`、`--repetitions`、`--max-calls`、`--max-token-budget`。显式 `--live` 才读取本机模型服务配置；生成独立工作目录，关闭业务库、平台数据库与远程 embedding。

每题记录任务状态、独立 Python 真值、实际登记指标、耗时与模型用量；输出到 `.runtime/workflow-evaluations/<run_id>/`，包含 manifest、逐题 JSONL 和 summary。不要把该私有目录整体上传为公开项目数据。

当前五题仅覆盖均值、总和、数量、中位数、样本标准差，属于起步集。默认脚本化模式的通过率只能说明组件契约成立。尚需按原方案扩大开放分析、口径、知识库、报告修订、澄清和安全场景，划分场景族与留出集，再运行重复对照。

## 明确的实现边界

1. **恢复粒度**：已接入官方 SQLite/PostgreSQL checkpointer 保存外层业务节点状态；专家内部未完成的工具可能再次执行，不承诺外部调用 exactly-once。
2. **人工补充**：沿用现有 waiting_user 和关联任务。补充需求改变后会重新规划，不能宣称 LangGraph 同线程 interrupt 原地恢复。
3. **错误修复**：已实现有界定点修复；失败的普通节点由用户发起任务重试。未开放模型自由改图或无限重规划。
4. **并行与超时**：线程中的模型/SQL 调用使用各自服务超时和协作取消；总任务强制停止仍由既有 Worker 进程监管，不支持强行终止任意 Python 线程。
5. **校验能力**：哈希、来源和指标定义是硬约束；业务语义仍结合 Verifier 审阅。没有宣称自动证明任意 SQL、统计或因果结论正确。
   文件和保存的 SQL 结果可追溯；跨节点的新查询不保证共享一个全局数据库快照。对持续更新的数据，需固定业务数据版本或单独实现共享快照机制。
6. **调度规模**：保留单协调器与共享文件系统，没有跨机租约、fencing token 或横向 Worker 故障转移。
7. **工程外部验收**：已通过官方 SDK 的跨进程 MCP stdio 联调，以及本地 Collector 实际 OTLP/HTTP 收包；模型响应脚本化。尚未在 Claude/Cursor 等宿主客户端和托管 Langfuse 上验收，未远程执行 GitHub Actions，未购买云资源或发布公网 Demo。
8. **后续独立模块**：后台索引、州/月语义维度、记忆有效期/替代关系和远程 MCP 授权已经补入。跨机多 Worker 仍是原方案独立 P2 里程碑；公网发布、托管观测及宿主 OAuth 登录的外部验收尚未完成。

简历可写“实现七角色按需 DAG、有限并行、受控工具与节点级证据恢复”，实际模型准确率、加速比和生产可用性必须等相应实验完成后填写。

设计取舍见 [七角色编排决策记录](adr/001-seven-role-workflow.md)。
