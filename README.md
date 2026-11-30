# DS Studio

[![CI](https://github.com/19238daig/DS-Studio/actions/workflows/ci.yml/badge.svg)](https://github.com/19238daig/DS-Studio/actions/workflows/ci.yml)

2026-11-14 全方案补全记录：[实现、真实实验与本地交付](docs/全方案补全_实现与验收.md)。已加入官方 PostgreSQL/SQLite 检查点、后台知识索引、记忆生命周期、受保护 HTTP MCP、三/五/七角色评测，以及独立 HTTPS 演示与备份恢复。继续开发记录见 [多 Worker 租约与故障验收](docs/多Worker租约_实现与故障验收.md)：已实现共享文件系统条件下的租约、fencing、持久预算和双实例接管，跨物理服务器部署尚未验收。

基于 **React + FastAPI + Deep Agents** 的本地数据分析工作台。通过对话分析 CSV、Excel、静态 HTML 或已授权的 PostgreSQL 数据，生成带交互 SVG 图表的 HTML / Excel 报告，并在后续对话中增量修改报告。

> 仓库包含代码、配置模板、合成评测汇总和技能参考，不包含私人密钥、业务数据或运行账本。独立演示可通过脚本生成合成数据；交互式模型分析需要配置自己的模型服务。

![DS Studio](docs/screenshots/workbench-chat.png)

## 功能

2026-11-15 多 Worker 验收：完整门禁复核后 822 项通过、10 项条件跳过（1 项环境中断超时在同版本补跑通过），14 项租约专项与双容器故障演练通过。详细证据与限制见上方专项文档。

- **Agent 编排**：默认保留主控、分析、报告三角色；可启用七角色 DAG 工作流，按需加入规划、知识检索、SQL 分析与结果校验，支持有限并行、定点修复和节点检查点。四层记忆、按生效日查证及可复用报告流程见 [Agentic Memory 使用指南](docs/agentic-memory.md)。
- **文件与知识库**：上传 CSV / Excel / HTML，单文件上限 1 GiB；所有角色可读取明确授权的知识库内容。
- **PostgreSQL**：可选的只读 SQL 分析，支持来源/表范围选择、结果快照、哈希校验及受限身份示例。
- **报告**：HTML 内嵌交互 SVG；Excel 保留图表预览。报告结论引用已登记指标，默认不复制原始数据整表。
- **飞书机器人**：在飞书私聊或群内 @ 提问，复用工作台的分析任务和报告版本。配置与本地模拟验收见[飞书接入指南](docs/feishu-connector.md)。
- **连续修订**：修改文字、章节、图表、Top N 或口径时保留原版，另存修订版；报告附件跟随对应的助手回复。
- **执行与观测**：生成的 Python 在受限 Docker 中执行；界面显示分派记录、任务状态、响应时间和服务商实际返回的 Token 用量，支持流式进度。
- **多 Worker**：可选 PostgreSQL 租约模式，支持会话互斥、过期接管、fencing、执行目录隔离及跨接管持久预算；已完成双实例故障注入，共享文件系统部署条件见专项验收文档。
- **上下文优化**：按角色裁剪工具、复用有效分析、按需读取配置、保护完整需求并停止无进展循环。复杂分析仍可能需要较长时间。

架构与边界见 [架构说明](docs/ARCHITECTURE.md)。

## 本地交付包

通过检查后可生成源码 ZIP，包含当前修改和未提交的新源码、方案文档与合成评测汇总。脚本会排除私人数据、密钥配置和运行文件，检查常见凭据及本机已知密钥，并为每个文件登记 SHA-256；不改动 Git 暂存区，也不会自动发布。

```powershell
.\.venv\Scripts\python.exe scripts/export_release.py build --output .runtime/releases/ds-studio-source.zip
.\.venv\Scripts\python.exe scripts/export_release.py verify --output .runtime/releases/ds-studio-source.zip
```

输出路径必须尚不存在。包内 `SOURCE_MANIFEST.json` 记录工作树源码及实现指纹；源码包不代表 Git 提交或正式发布版本。HTTPS 演示、账号位置与备份恢复步骤见 [完整交付记录](docs/全方案补全_实现与验收.md)。

## 环境

- Node.js **22.12+**，用于构建 React / TypeScript 前端。
- Python **3.11–3.13**；项目已在 Windows + Python 3.13 环境验证。
- Docker Desktop / Linux Engine，用于生成代码的隔离执行和图表导出。
- 兼容 OpenAI Chat Completions 的模型服务；默认适配阿里云百炼 DashScope。
- 可选 PostgreSQL **18**，仅在启用数据库功能时需要。

依赖版本锁定在 `requirements.lock` 和 `docker/requirements.lock`。不同模型可能对思考模式、工具调用或流式参数有不同要求，替换提供商时请检查 `src/llm.py`。

## 快速开始（Windows PowerShell）

```powershell
git clone https://github.com/19238daig/DS-Studio.git
cd DS-Studio
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
.\.venv\Scripts\python.exe -m pip check
Copy-Item .env.example .env
```

编辑本机 `.env`，填写 `API_KEY`、`BASE_URL` 与模型名称。**不要将 `.env` 提交到 GitHub。** 数据库默认关闭；文件分析不要求数据库连接。

启动 Docker，然后构建沙箱镜像：

```powershell
docker build --pull=false -t ds-analysis:local -f docker/Dockerfile docker
```

构建 React 前端（首次运行或前端代码更新后）：

```powershell
cd frontend
npm ci
npm run build
cd ..
```

启动工作台：

```powershell
powershell -ExecutionPolicy Bypass -File scripts/start.ps1
```

- React 问答界面：<http://127.0.0.1:8000/>（与 API 同源）
- FastAPI 文档：<http://127.0.0.1:8000/docs>
- 健康检查：<http://127.0.0.1:8000/api/v1/health>

停止脚本管理的进程：

```powershell
powershell -ExecutionPolicy Bypass -File scripts/stop.ps1
```

需要查看前台输出时，在两个终端分别启动：

```powershell
.\.venv\Scripts\python.exe -m uvicorn src.api:app --host 127.0.0.1 --port 8000
.\.venv\Scripts\python.exe worker.py
```

macOS / Linux 可使用 `.venv/bin/python` 分别执行上述两个 Python 入口；PowerShell 进程管理脚本主要面向 Windows。完整平台组合尚未全部验证。

前端热更新开发：运行 `powershell -ExecutionPolicy Bypass -File scripts/dev.ps1`，打开 <http://127.0.0.1:5173/>，Vite 将 `/api` 代理到 FastAPI。生产模式不启动 Node 服务。


## 使用

1. 在侧栏新建对话，上传自己的文件，或将可公开使用的材料放到本机 `KB/`。
2. 直接提问。工作台默认从当前授权范围内选择来源，例如“白葡萄酒的平均 pH 值是多少？”。有多个合理来源时会先询问，也可切换到“手动限定”或“不用数据”。
3. 说明希望生成的报告和格式。报告完成后可在对应回复下查看来源、预览和下载。
4. 继续说明修改目标，例如“删除建议章节”“将地区排名改为 Top 10”。原文件保留，新版附在新的回复下。

配置与真实验收见 [自动选源使用与验收](docs/自动选源_使用与验收.md)。

`KB/` 和其他运行目录会在启动/使用时创建。不要将从第三方取得的数据或含个人信息的数据随代码提交。

## 可选 PostgreSQL

在 `.env` 中配置 `DB_ENABLED`、连接地址、独立管理身份和只读查询身份。自行准备 Olist 数据时，将 `DB_DATASET_DIR` 指向本机 CSV 目录；数据集不随仓库提供。

```powershell
.\.venv\Scripts\python.exe scripts/db_manage.py status
# 确认目标库正确后，初始化项目对象和独立只读身份：
.\.venv\Scripts\python.exe scripts/db_manage.py bootstrap
.\.venv\Scripts\python.exe scripts/db_manage.py import
```

导入和迁移会改变所配置数据库，请先阅读 [数据库说明](db/README.md)。Agent 不接收数据库管理密码，也不执行写入 SQL。

## 目录与私有文件

| 路径 | 用途 | 提交到 GitHub |
| --- | --- | --- |
| `frontend/`、`src/`、`templates/` | React 界面、API、Agent、数据与报告实现 | 是 |
| `config/`、`skills/`、`vendor/` | 提示词、项目适配和带许可证的技能参考 | 是 |
| `db/migrations/`、`docker/`、`scripts/`、`tests/` | 迁移、沙箱、工具和自动化测试 | 是 |
| `.env.example` | 无凭据的配置模板 | 是 |
| `.env`、`KB/`、`input/`、`datasets/`、`data/` | 本机密钥和数据集 | **否** |
| `state/`、`memory/`、`report/`、`script_output/`、`.runtime/` | 会话、记忆、报告和中间产物 | **否** |

UI/UX Pro Max 技能目录里的 CSV 是上游公开的设计参考目录，不是用户分析数据。其来源、版本和许可证见 [第三方声明](THIRD_PARTY_NOTICES.md)。

## 开发与安全

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts/diagnose.py
.\.venv\Scripts\python.exe scripts/check_publication.py
# 本地质量门禁（不依赖 GitHub）：pytest + 前端 typecheck/build
powershell -ExecutionPolicy Bypass -File scripts/ci.ps1
```

测试使用临时工作区和合成数据；部分测试需要本机 PostgreSQL 工具或 Docker。真实模型诊断需要显式参数，可能产生服务商费用。前端验证在 `frontend/` 运行 `npm test`、`npm run typecheck` 和 `npm run test:e2e`；E2E 使用隔离 API / Worker，不调用付费模型。详情见 [开发说明](docs/DEVELOPMENT.md)。

默认本地模式关闭账号平台；启用平台模式后提供账号、工作空间和角色授权。当前仍采用单协调器与共享工作目录，面向公网部署需配置认证、HTTPS 和演示配额。请阅读 [安全说明](SECURITY.md)。模型生成的定性解释仍需人工判断，指标绑定与来源检查不等于证明所有结论正确。

## 多提供商容灾与成本

- **提供商 fallback**：在 `.env` 用 `LLM_FALLBACKS`（JSON 数组，每项 `{"base_url": "...", "api_key": "...", "models": {"analyst": "备用模型名"}}`）登记备用提供商。瞬时故障自动切换；已经输出部分流时停止，避免拼接不同尝试。用量使用返回的真实模型名记录；非瞬时错误不静默切换。
- **成本估算**：`.env` 用 `PRICING_OVERRIDES`（`{"模型": [输入价, 输出价]}`，USD/M tokens）提供核验过的价格。没有配置价格时显示“未定价”，部分模型有价时标记 partial；估算不等于供应商账单。

## 评测与可观测性

- **检索质量评测**：`src/retrieval_evals.py` 提供 recall@k / MRR / nDCG@k 指标；`tests/evals/retrieval_cases.json` 为标注用例（query + 期望片段子串）。`tests/test_retrieval_evals.py` 在 pytest 中作为回归门禁（本地确定性 embedder；本机 Ollama 可达时自动追加 bge-m3 加强门禁）。对真实 KB 运行：`.\.venv\Scripts\python.exe scripts/eval_retrieval.py --cases 你的用例.json [--min-recall 0.9 --min-mrr 0.8]`，不达标退出码为 1。
- **LLM-as-judge**：`src/llm_judge.py` 评审最终回答的 faithfulness（0-10）、编造风险与具体问题；仅在 `scripts/eval_live.py --judge` 显式启用（调用配置的模型服务，可能产生费用），可用 `JUDGE_MODEL` 指定评审模型。
- **OpenTelemetry 追踪**：在 `.env` 设置 `OTEL_EXPORTER_OTLP_ENDPOINT`（或 `OTEL_ENDPOINT`）后，每次任务导出一条完整 trace（`task.execute` → 派发 → Agent/工具/沙箱 span），OTLP/HTTP 协议，可接 Langfuse / Jaeger / 任意 OTLP Collector。不设置时为零开销 no-op；span 只携带白名单结构字段，不导出提示词与数据。依赖见 `pyproject.toml` 的 `[observability]` 可选组。

## Docker Compose 整栈部署（可选）

```powershell
# 沙箱镜像仍需先构建一次
docker build --pull=false -t ds-analysis:local -f docker/Dockerfile docker
docker compose up -d --build   # API + Worker，复用宿主机 PostgreSQL 18
```

界面同为 <http://127.0.0.1:8000/>。先停止本地服务，避免两套协调器共用目录。默认通过 `host.docker.internal` 连接本机 PostgreSQL/Ollama；容器需获数据库连接许可。只有 Worker 挂载 Docker socket；分析沙箱通过命名卷子目录获得选定文件。Windows 需 Docker Desktop。镜像源可通过 NODE_IMAGE、PYTHON_IMAGE、DOCKER_CLI_IMAGE 构建参数覆盖。

## 五阶段工程升级与演示

实施说明、前端操作、验证边界与恢复方式见 [工程升级实施与演示指南](docs/工程升级实施与演示指南.md)。工作台新增“工程中心”：能力状态、质量评测、指标口径、用户与空间、部署与观测。

首次启用平台需先停止服务，运行 `.venv/Scripts/python.exe scripts/setup_platform.py`，再启动。它增量创建独立 schema/账号并迁移旧元数据，保留旧文件；默认所有者初始凭据仅写入本机 `.runtime/project-upgrade-20261104/local-owner-credentials.txt`。启用后需要登录，PostgreSQL 成为元数据权威源。

离线基准 100 条是组件回归成绩，不代表模型问答准确率。临时工作区默认隔离 `.env`、禁用平台数据库与远程嵌入；数据库集成测试使用显式启用的一次性测试库。本地门禁 `scripts/ci.ps1` 默认执行后端和前端单元测试。

## 七角色 DAG 工作流

在本机 `.env` 设置 `WORKFLOW_V2_ENABLED=true`，重启 API 和 Worker 后，新复杂任务通过“主控 → 规划 → 按需检索/SQL/统计 → 校验 → 报告”执行。默认最多 8 个业务节点、2 个并行专家、12 次模型尝试；单指标和已有报告局部修订继续使用快速路径。新增角色的独立模型可用 `PLANNER_MODEL`、`RETRIEVER_MODEL`、`SQL_ANALYST_MODEL`、`VERIFIER_MODEL` 配置，留空沿用对应主控/分析模型。

任务检查面板显示节点依赖、状态、尝试和预算，并按需读取指标证据。失败后使用已有“重新运行”：只复用输入、授权和实现指纹仍有效的完成节点，校验与报告重新执行。恢复粒度是业务节点，不是工具内部调用或 Token；不提供跨机器 Worker 故障转移。

无付费模型的合成文件契约对照：

```powershell
.venv\Scripts\python.exe scripts/eval_workflows.py --variant dag --max-cases 5
.venv\Scripts\python.exe scripts/eval_workflows.py --variant legacy --max-cases 5
```

这些成绩验证工具与工作流契约，不表示真实模型准确率。真实模型需显式增加 `--live`，仅在隔离目录使用合成文件，按每任务预算调用已配置服务商。说明、实现边界与验收记录见 [七 Agent 实施指南](docs/七Agent工作流_实施与验收.md)。

## 许可证

项目原创代码采用 [MIT](LICENSE)。第三方技能保留其 Apache-2.0 / MIT 等原许可证，详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。外部模型服务和数据集的使用条款需分别遵守。
