# 多 Worker 租约调度：实现、故障验收与启用

更新日期：2026-11-15。本轮继续实现原方案 7.8 的多 Worker 调度。新增功能由 `WORKER_MODE=leased` 显式启用，要求 PostgreSQL 平台库、官方 PostgreSQL 检查点，以及 API/Worker 共同挂载的受限共享文件系统。

## 1. 已落地的行为

| 能力 | 实现 |
| --- | --- |
| 独立协调器 | `src/leased_worker.py`；每个实例拥有随机 owner，不使用全局 `worker.lock` 或远端 PID 判断任务归属 |
| 原子领取 | `src/leases.py`；PostgreSQL 事务、任务行锁与 `FOR UPDATE SKIP LOCKED`，按会话前序任务限制领取 |
| 租约和接管 | 数据库时间决定 `lease_until`；有效租约才能续约；过期接管递增 fencing token，默认最多 3 次执行 |
| 会话互斥 | 同一会话的 queued/running 前序任务阻止后续领取；不同会话可由不同实例执行 |
| 发布隔离 | 每个执行 Store 绑定不可变 lease；事务锁入口验证 owner/token/到期状态，阻止旧执行修改任务、索引、记忆、事件、聊天和产物登记 |
| 输出隔离 | 原始计算和报告输出位于 `script_output/<session>/<task>/attempt_<token>` 与对应 report 目录；旧进程直接写旧目录不会覆盖新执行输出 |
| 检查点 | 官方 PostgreSQL Saver 每次写入经过 fencing；每次接管使用不同线程标识；重新验证后复用已完成业务节点，校验和报告节点重新执行 |
| 预算 | 模型调用、Token 预留、工具次数写入 PostgreSQL；接管时将未结算预留按保守估计计入用量，旧执行不能释放预留；外部实验总预算继续生效 |
| 经验记忆来源 | 记忆记录来源执行令牌；同一任务被接管后，旧执行的派生经验失效，不能随新执行成功而被提升 |
| 超时与取消 | 任务总截止时间以数据库时间登记，接管不会延长它；取消、过期执行次数上限和进程退出可释放会话阻塞 |
| 事件与健康 | 租约模式审计事件在 PostgreSQL 中事务分配序号；各实例登记心跳，API 汇总可用实例及容量，容器检查本实例心跳 |
| 共享存储 | 数据库绑定随机存储标记，检测误挂独立目录或混用单协调器模式；可变向量缓存、知识目录快照与记忆上下文使用宿主本地缓存 |
| 沙箱 | 生成代码仍在受限 Docker 子容器执行；增加 fencing token 标签，清理旧执行不会杀死新执行沙箱 |
| 备份恢复 | 元数据快照 v3 保留事件与共享存储身份，兼容 v1/v2；恢复清空租约、Worker 注册和登录令牌，running 任务转为 interrupted |

节点的权限、结果写入和事件继承所属任务的同一租约令牌；节点尝试记录同时登记 owner/token。此版本不为单个节点分配独立跨主机执行器。

## 2. 调度与隔离

```mermaid
flowchart TD
    API[HTTP / MCP：身份与空间授权] --> DB[(PostgreSQL 任务账本)]
    DB --> Q[原子领取：会话前序检查 / 事务行锁]
    Q --> W1[Worker A：owner A]
    Q --> W2[Worker B：owner B]
    W1 --> L[(任务租约：owner / token / until)]
    W2 --> L
    L -->|数据库时间续约| W1
    L -->|过期后 token 递增| W2
    W1 --> P1[独立任务进程 / 七角色 DAG]
    W2 --> P2[独立任务进程 / 七角色 DAG]
    P1 --> O1[共享文件系统：attempt_1]
    P2 --> O2[共享文件系统：attempt_2]
    P1 --> G[事务入口检查执行令牌]
    P2 --> G
    G -->|当前 owner 和 token 有效| PUB[任务 / 事件 / 聊天 / 产物索引]
    G -->|旧 owner、旧 token 或已过期| X[拒绝发布]
    P1 --> CP[(官方 PostgreSQL 检查点：按执行隔离)]
    P2 --> CP
    P1 --> B[(持久预算：预留 / 结算 / 未知用量)]
    P2 --> B
```

昂贵的 SQL、模型和 Python 计算在事务锁之外执行。当前元数据复合操作仍保留原有 PostgreSQL 全局事务 advisory lock，防止 API 的读取后写回丢失领取状态。因此本轮实现了多个 Worker 并行执行与故障接管，尚未把元数据路径优化为高吞吐的分片锁。

外部模型或数据库读请求可能在旧进程中继续到返回；请求发出后无法通过 fencing 撤销。此版本保证旧执行不能发布新的权威结果，不能宣称外部请求 exactly-once。失联调用按预留估计保守计费，估计不替代服务商最终账单。

## 3. 实际验收

新增 `tests/test_leased_workers.py` 覆盖真实临时 PostgreSQL，包括：

- 多连接竞争领取，防重复领取、同会话 FIFO 与跨会话并行。
- 过期接管后拒绝旧任务写入、事件、聊天、记忆更新、产物登记、续约和完成。
- 未知用量保守结算、跨接管预算延续、外部总预算限制。
- 并发事件序号、共享目录误挂检测、数据库时间截止与 API 心跳。
- 官方 PostgreSQL Saver 的旧执行写入拒绝和已完成节点复用。
- 取消、接管次数上限、元数据恢复后清除执行权限。
- 两个真实协调器进程：强杀第一个协调器，第二个接管；保留的旧子进程恢复后写入被拒绝。

最终覆盖 **82 个测试模块、7 个批次、832 项用例**。原始结果为 821 passed、10 skipped、1 项工作流超时；该用例在执行环境中断期间记录了 9763.719 秒，随后在相同实现指纹、相同生产时限下单独补跑通过（含夹具 27.26 秒）。复核后的验收结果为 **822 passed、10 skipped**，租约专项 **14/14**，既有安全场景族 **30/30**。专项和场景族复用同一门禁，不重复累加测试数量。

原始完整 JUnit 为 `.runtime/leased-workers/batches-final/complete.xml`；补跑 JUnit 为 `workflow-timeout-rerun.xml`；保留补跑标记的验收 JUnit 为 `acceptance-complete.xml`，完整统计为 `acceptance-report.json`。没有删除或覆盖首次超时记录。

实现指纹：`6fab7a565f3438a80a653c13c3e38079f6ce935c20a21f18bb1365d20e808705`。完整测试前后和补跑时源码指纹一致。

前端本轮 **12 项单测通过**，类型检查与镜像生产构建成功；最终双 Worker 浏览器验收 **2/2**，涵盖实际双实例注册、访客报告下载与写入拒绝、所有者经 Worker 重建知识索引。证据为 `.runtime/leased-workers/frontend-unit-final.log`、`browser-final.log` 和 `frontend/test-results/demo-cluster-final/`。两套演示已恢复健康，租约演示使用标准 `python worker.py` 入口；镜像与工作树指纹一致，见 `release-evidence.json`。

还使用脚本模型实际跑通主控、规划、分析工具和校验的 LangGraph 链路，确认官方 PostgreSQL 检查点与持久预算生效，共登记 7 次模拟模型调用；这不是外部真实模型实验。证据为 `.runtime/leased-workers/scripted-agent-acceptance.json`。

第一次完整回归在本地真实 CrossEncoder 加载处发生原生进程异常退出，未生成完整 JUnit，保留日志供审计。该真实模型测试已改为独立子进程加载和推理，限制原生数值库线程数；重排相关 5 项测试随后全部通过，证据为 `.runtime/leased-workers/reranker-isolated.xml`。

第二次单进程回归在空记忆候选的 SQLite 向量查询处发生原生访问违例。已补齐无候选提前返回、查询前限定有效记忆 ID，并让本地缓存按数据库身份分开；相关记忆、向量和租约回归 **24 项通过**，证据为 `.runtime/leased-workers/native-regression-fixed.xml`。随后采用 `scripts/test_batches.py` 在新 pytest 进程中分批运行全部配置的测试模块，合并标准 JUnit 和摘要，并检查测试前后实现指纹一致。脚本校验本批次新建测试库的目录、PID 与启动时间，再清理异常退出遗留的测试数据库。前两次原生退出均不计入完整通过结果。CI 与本地 `scripts/ci.ps1` 默认采用同一分批入口。

容器演练使用独立 `ds-cluster-demo` 项目、独立数据库与卷，并实际完成：

1. Worker A 领取 gate 任务，Worker B 处理独立会话；同会话后续任务保持 queued。
2. 对本测试项目中已核实的协调器 PID 发送 SIGSTOP，保留其子进程模拟迟到的外部调用。
3. 租约过期后 Worker B 以 token 2 接管并完成；后续同会话任务继续。
4. 释放旧子进程，确认晚到事件被 fencing 拒绝，聊天中只交付一次最终答案。
5. 恢复协调器；两个实例恢复健康。
6. 在真实 Docker 分析沙箱中读取合成金额 100/150/200，得到均值 **150**，产物登记在当前 attempt 目录。

最终镜像证据：`.runtime/leased-cluster-final/cluster-acceptance.json`、`probe.log` 和 `.runtime/leased-workers/cluster-probe-resumed.log`。执行环境中断导致的启动等待超时日志同样保留；恢复后重新完成了演练。这些文件只留在本机，不导出包含真实 host、PID 或运行历史的原始日志。演练及本轮回归均没有付费模型调用。

HTTPS 证书校验、Secure Cookie、访客只读、实际队列、报告哈希及 20 条离线保留集检查也已在双实例环境通过，证据为 `.runtime/leased-cluster/acceptance.json`。

将一致性备份恢复到全新的 `ds-cluster-restored-clean` 项目和数据卷后，实际核对 **75 个文件全部哈希一致、6 条官方检查点、72 条审计事件**；旧执行租约和登录令牌均为 **0**。保留原共享存储身份，两个新 Worker 健康，使用来源账号密码的 HTTPS 检查和 20 条离线保留集通过。证据为 `.runtime/leased-restored-clean/restore-evidence.json` 和 `acceptance.json`；恢复测试项目已停止，数据卷保留。

## 4. 本机复现

已运行的双实例演示地址为 <https://localhost:18445>。账号 `demo_owner` / `demo_viewer`，密码位于私有 `.runtime/leased-cluster/demo.env`。本地证书使用该目录中的 CA，不自动安装到系统信任库。

新建另一套正常演示：

```powershell
docker build -f docker/Dockerfile.app -t ds-studio-app:local .
docker build -f docker/Dockerfile.sandbox-cached -t ds-analysis:local .
.venv\Scripts\python.exe scripts/demo_stack.py init --directory .runtime/my-cluster --project ds-cluster-mine --port 18447 --worker-mode leased --replicas 2
.venv\Scripts\python.exe scripts/demo_stack.py up --directory .runtime/my-cluster
.venv\Scripts\python.exe scripts/demo_stack.py check --directory .runtime/my-cluster
```

自动故障演练：

```powershell
.venv\Scripts\python.exe scripts/smoke_leased_cluster.py run
```

演练只接受独立 `ds-cluster-*` 项目、名为 studio 的专用演示库、database 内网主机，以及空模型密钥。它临时为 Worker 使用专用确定性测试 runner；正常入口仍为 `python worker.py`。演练完成后执行 `demo_stack.py up --directory .runtime/leased-cluster` 可恢复标准 Worker 入口。

故障演练将私有 env 中的 `DEMO_LEASE_SECONDS` 设为 6 以缩短等待；正常演示已恢复为 60。再次演练后，应在恢复标准入口前把该值改回 60。

## 5. 已有环境和跨机器启用

先停止所有 API、MCP 执行入口和 Worker，并同时备份数据库和工作目录。使用平台管理员连接执行 `scripts/setup_leases.py` 与 `scripts/setup_checkpoints.py` 的加法迁移，给运行身份授予所需元数据 DML，然后统一配置：

```dotenv
PLATFORM_ENABLED=true
WORKER_MODE=leased
CLUSTER_STORAGE_ID=studio
WORKFLOW_CHECKPOINT_BACKEND=postgres
WORKER_LEASE_SECONDS=60
WORKER_MAX_ATTEMPTS=3
WORKER_CONCURRENCY=1
```

每台机器上的 DS_WORKSPACE 必须指向同一共享文件系统的数据。目录的本机挂载路径可以不同；相对路径、文件内容与随机存储标记必须一致。共享目录只向可信 API/Worker 运行身份开放，不能作为公开静态目录或挂载给生成代码。跨主机部署使用支持原子重命名和可靠文件锁的受限共享文件系统，模型密钥仍由每台可信控制进程单独提供。

可变 SQLite 向量缓存放在系统临时目录下的 `ds-studio-cache/<storage_id>/<database_identity_hash>`，不依赖远端 SQLite WAL；不可变知识索引代次发布后复制到本地再查询。数据库和共享存储都必须可达才能正常分析和交付。

共享目录出现 `state/shared-storage.json` 后，同一目录不能再以 single 模式创建 Store；API 和所有 Worker 都要统一配置。现存没有租约的 running 任务应在切换前取消或由原协调器安全终止。

备份/恢复使用 `demo_stack.py backup/restore`。恢复到新项目时，脚本从已校验的文件归档恢复原共享存储标识，并清除执行权限与登录令牌。恢复后仍使用备份来源账号密码；新项目初始化时生成的密码不会覆盖备份中的账号哈希。源码包不包含这些私有备份或密码。

## 6. 当前边界与简历表述

本轮已实现共享文件系统条件下的多 Worker 调度，并通过同机双进程及双容器故障注入。尚未在两台独立物理服务器/NFS 网络故障环境验收，也没有实现 S3/MinIO 产物后端、节点跨主机分发或元数据分片调度。公网发布、外部宿主 OAuth 登录和远端 CI 仍需各自的外部环境。

可据实写入简历：

> 实现基于 PostgreSQL 租约的多 Worker 任务调度，通过递增 fencing token、按执行隔离的产物目录和持久预算防止故障接管后的旧执行覆盖结果；完成双实例竞争、协调器强杀/暂停、旧子进程晚到写入拒绝及真实 Docker 沙箱验证。

不要写成已经验证跨机高可用集群、外部请求 exactly-once 或无限横向扩展。
