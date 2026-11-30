# 在飞书使用 DS Studio

网页入口为 **工程中心 → 用户与空间 → 飞书机器人**。飞书连接器默认关闭，工作台可独立运行。本地验收使用合成消息、临时 PostgreSQL 库及模拟飞书投递端，无需应用密钥或付费模型。

## 本地验证

在项目根目录的 PowerShell 执行以下命令。PostgreSQL 集成测试沿用项目现有的临时库 fixture，需要本机测试管理员可创建数据库；每个用例只清理自己创建的随机测试库。

```powershell
$env:DS_TEST_POSTGRES='1'
.\.venv\Scripts\python.exe -m pytest -q tests/test_feishu.py tests/test_feishu_transport.py
```

覆盖 SDK 事件解码、并发重推、可撤销绑定、同空间私聊隔离、文件登记、确定性均值查询、报告 V1→V2 和发送超时恢复。报告修订集成用例使用确定性分析替身及实际报告渲染、产物校验和版本存储。涉及 SDK 的解码用例需安装下述可选依赖。

```powershell
cd frontend
npm.cmd run build
npm.cmd run test:e2e -- feishu.spec.ts
```

## 接入自己的企业自建应用

1. 确保 DS Studio 的 PostgreSQL 平台账号、Worker 和试点工作空间自动选源已经启用。渠道收发、幂等和绑定记录复用平台元数据表 `ds_platform.records`，使用独立键前缀 `channels/feishu/`。既有平台库无需执行新迁移。
2. 项目根目录执行以下命令，创建仅在本机使用的配置。将 `FEISHU_ENABLED` 改为 `true`，填写该应用的 App ID、App Secret 和允许的 tenant key。可选群 ID 填到 `FEISHU_ALLOWED_CHAT_IDS`；留空时只接收单聊。密钥由连接器读取。

   ```powershell
   Copy-Item config/feishu.env.example .env.feishu
   .\.venv\Scripts\python.exe -m pip install -c requirements.lock lark-oapi==1.7.3
   .\scripts\feishu.ps1 -Action Check
   ```
3. 在飞书应用后台启用机器人。订阅 `im.message.receive_v1`，开通 `im:message.p2p_msg:readonly` 和 `im:message:send_as_bot`。群聊另需 `im:message.group_at_msg:readonly`，交互卡片另订阅 `card.action.trigger`。报告附件上传可申请 `im:resource:upload`，接收入站文件需按消息资源接口要求开通相应的读取权限。确定可用范围并发布应用版本。[接收消息](https://open.feishu.cn/document/server-docs/im-v1/message/events/receive.md) · [上传文件](https://open.feishu.cn/document/server-docs/im-v1/file/create.md) · [读取资源](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/message-resource/get.md)
4. 在本机启动连接器，等待出站连接建立，在飞书后台保存长连接订阅。使用 Docker 时先构建基础应用镜像，再启动可选渠道。每个应用只运行一个活动接收进程。

   ```powershell
   .\scripts\feishu.ps1 -Action Start
   # 正常停机：在另一窗口执行
   .\scripts\feishu.ps1 -Action Stop
   ```

   ```sh
   docker compose build api
   docker compose --profile feishu up -d --build feishu
   ```
5. 用自己的工作台账号生成绑定码，私聊机器人发送“绑定 空格 绑定码”。网页确认机器人给出的身份尾号后，就可以提问。绑定码有效期十分钟。绑定以应用和租户中的用户为单位；切换工作空间后可以重新绑定，旧绑定的投递将重新校验身份。

## 使用和运维

- 私聊直接输入问题，默认自动选源；发送“新对话”另开会话。绑定后收到的文件进入自己的会话。群内必须 @机器人，业务结论和报告投递到提问人私聊。
- 生成报告后，引用报告卡片或附件说出修改要求。原版与修订版都能在网页的同一会话中打开。澄清可回复卡片或选择卡片上的来源按钮。引用任务回复发送“取消任务”或“重新运行”会关联原任务。
- 报告回传优先通过飞书附件。飞书 IM 上传文件上限为 30 MB。设置 `FEISHU_LINKS_ONLY=true` 可让报告只通过工作台交付；设置 `WORKBENCH_PUBLIC_BASE_URL` 为终端可访问的企业 HTTPS 地址后，卡片会附登录后打开的链接。仅有本机地址时，超限报告通过会话标题和版本在工作台查找。网页上传仍使用自己的容量配置。
- 平台管理员在“飞书机器人”区域查看最近心跳、待投递和待核对数。受理与最终答复独立持久化。发送响应丢失时按照同一 UUID 重试；接近平台去重窗口后进入待核对状态。先核对聊天中是否已经收到，再选择“重投已有结果”。重投不重新调用 Agent。[飞书回复去重规则](https://open.feishu.cn/document/server-docs/im-v1/message/reply.md)
- 正式启用前用自己的测试租户做一次单聊、群内 @、文件上传、卡片按钮、手机打开报告和撤权验证。模拟环境覆盖内部交付链，真实权限、客户端预览、平台限流和端到端延迟需在该租户测量。
