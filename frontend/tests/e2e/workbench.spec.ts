import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';

test('engineering capabilities show seven roles and the actual rollout mode', async ({
  page,
}, info) => {
  await page.goto('/');
  await page.getByRole('button', { name: '更多工具', exact: true }).click();
  await page.getByRole('menuitem', { name: '工程中心', exact: true }).click();
  await expect(page.getByRole('heading', { name: '运行证据' })).toBeVisible();
  await expect(page.getByText('任务规划 Agent', { exact: true })).toBeVisible();
  await expect(page.getByText('知识检索 Agent', { exact: true })).toBeVisible();
  await expect(page.getByText('SQL 分析 Agent', { exact: true })).toBeVisible();
  await expect(page.getByText('结果校验 Agent', { exact: true })).toBeVisible();
  await expect(page.getByText('三角色兼容模式；七角色 DAG 可通过工作流配置启用')).toBeVisible();
  await page.screenshot({
    path: info.outputPath('engineering-role-capabilities.png'),
    fullPage: true,
  });
});

test('workflow nodes and evidence remain readable in desktop and mobile inspectors', async ({
  page,
}, info) => {
  await page.route(/\/api\/v1\/tasks\/[^/?]+$/, async (route) => {
    const response = await route.fetch();
    const task = await response.json();
    task.workflow = {
      graph_version: 'dag-v1',
      task_id: task.task_id,
      fingerprint: 'browser-fixture',
      status: 'succeeded',
      started_at: task.created_at,
      plan: {
        goal: '合成编排展示',
        nodes: [
          {
            node_id: 'query',
            role: 'sql_analyst',
            instruction: '按已确认口径统计订单数量',
            depends_on: [],
          },
          {
            node_id: 'verify',
            role: 'verifier',
            instruction: '检查来源与指标口径',
            depends_on: ['query'],
          },
        ],
      },
      nodes: {
        query: { status: 'succeeded', attempts: [] },
        verify: { status: 'succeeded', attempts: [], result: { verification: { passed: true } } },
      },
      budget: { model_calls: 3, accounted_tokens: 1200, unknown_usage_calls: 0 },
    };
    await route.fulfill({ response, json: task });
  });
  await page.route('**/api/v1/tasks/*/evidence', (route) =>
    route.fulfill({
      json: {
        items: [
          {
            analysis_id: 'browser-evidence',
            metrics: { orders: 2 },
            input_versions: { fixture: 'test-hash' },
          },
        ],
      },
    }),
  );
  const sessions = await (await page.request.get('/api/v1/sessions?summary=true')).json();
  const session = sessions.items.find((s: { title: string }) => s.title === '收入分析与报告修订');
  await page.goto(`/sessions/${session.session_id}/chat`);
  await expect(page.getByRole('dialog', { name: '任务与来源' })).toHaveCount(0);
  await page.getByRole('button', { name: '任务详情' }).click();
  const inspector = page.getByRole('dialog', { name: '任务与来源' });
  await expect(inspector.getByRole('heading', { name: '任务编排' })).toBeVisible();
  await inspector.getByRole('button', { name: '查看指标证据' }).click();
  await expect(inspector.getByText('分析 browser-')).toBeVisible();
  await page.screenshot({ path: info.outputPath('workflow-desktop.png'), fullPage: true });
  await inspector.getByRole('button', { name: '关闭', exact: true }).click();
  await page.setViewportSize({ width: 390, height: 900 });
  await page.getByRole('button', { name: '任务详情' }).click();
  const drawer = page.getByRole('dialog', { name: '任务与来源' });
  await expect(drawer.getByRole('heading', { name: '任务编排' })).toBeVisible();
  await expect(drawer.getByText('SQL 分析 Agent')).toBeVisible();
  await page.screenshot({ path: info.outputPath('workflow-mobile.png'), fullPage: true });
});

test('1000-message history uses a bounded DOM and keeps the composer responsive', async ({
  page,
}, info) => {
  const sessions = await (await page.request.get('/api/v1/sessions?summary=true')).json();
  const long = sessions.items.find((s: { title: string }) => s.title === '长会话性能验收');
  await page.goto(`/sessions/${long.session_id}/chat`);
  const input = page.getByRole('textbox', { name: '你的问题', exact: true });
  await expect(input).toBeInViewport();
  await expect(page.locator('.ds-message').first()).toBeVisible();
  expect(await page.locator('.ds-message').count()).toBeLessThan(80);
  const start = await page.evaluate(() => performance.now());
  await input.fill('长会话中的输入仍应顺畅');
  await expect(input).toHaveValue('长会话中的输入仍应顺畅');
  const elapsed = (await page.evaluate(() => performance.now())) - start;
  expect(elapsed).toBeLessThan(1000);
  await info.attach('input-latency', {
    body: JSON.stringify({
      messages: 1000,
      rendered: await page.locator('.ds-message').count(),
      input_ms: elapsed,
    }),
    contentType: 'application/json',
  });
  await page.screenshot({ path: info.outputPath('long-history.png'), fullPage: true });
});

test('real API: report attachments, independent scrolling, revision base and one submission', async ({
  page,
}, info) => {
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  const posts: { url: string; body: Record<string, unknown>; key: string | undefined }[] = [];
  page.on('request', (r) => {
    if (r.method() === 'POST' && r.url().endsWith('/messages'))
      posts.push({ url: r.url(), body: r.postDataJSON(), key: r.headers()['idempotency-key'] });
  });
  await page.goto('/');
  await expect(page.getByRole('heading', { name: '数据对话', exact: true })).toBeVisible();
  const attachments = page.locator('.ds-chat-scroll .ds-report-attachment');
  await expect(attachments).toHaveCount(2);
  expect(await page.locator('iframe').count()).toBe(0);
  await attachments.first().getByRole('button', { name: '在对话中预览' }).click();
  await expect(attachments.first().locator('iframe')).toHaveAttribute(
    'sandbox',
    'allow-scripts allow-downloads',
  );
  await expect(attachments.first().locator('iframe')).toBeVisible();
  const report = attachments.first().frameLocator('iframe');
  await expect(
    report.getByRole('heading', { name: '月度收入分析', exact: true }).first(),
  ).toBeVisible();
  await expect(report.locator('svg').first()).toBeVisible();
  const chart = report.locator('.chart-card').first();
  await chart.getByRole('button', { name: '放大图表', exact: true }).click();
  await expect(chart.locator('[data-chart-zoom]')).not.toHaveText('100%');
  await chart.getByRole('button', { name: '重置', exact: true }).click();
  await expect(chart.locator('[data-chart-zoom]')).toHaveText('100%');
  const series = chart.locator('[data-series-toggle]').first();
  await series.click();
  await expect(series).toHaveAttribute('aria-pressed', 'false');
  await chart.getByRole('button', { name: '重置', exact: true }).click();
  await expect(series).toHaveAttribute('aria-pressed', 'true');
  const [svgDownload] = await Promise.all([
    page.waitForEvent('download'),
    chart.getByRole('button', { name: '导出 SVG', exact: true }).click(),
  ]);
  expect(svgDownload.suggestedFilename()).toMatch(/\.svg$/);
  await attachments.first().getByRole('button', { name: '收起预览' }).click();
  const [download] = await Promise.all([
    page.waitForEvent('download'),
    attachments.first().getByRole('link', { name: '下载' }).click(),
  ]);
  expect(download.suggestedFilename()).toBe('report.html');
  await expect(page.getByRole('dialog', { name: '任务与来源' })).toHaveCount(0);
  await page.getByRole('button', { name: '任务详情' }).click();
  const inspector = page.getByRole('dialog', { name: '任务与来源' });
  await inspector.getByText('耗时与 Token', { exact: true }).click();
  await inspector.getByText('运行记录', { exact: true }).click();
  await inspector.getByText('下次提问的数据', { exact: true }).click();
  const nextSource = inspector.getByText('发送问题后，助手将自动选择来源。');
  await nextSource.scrollIntoViewIfNeeded();
  await expect(nextSource).toBeInViewport();
  expect(
    await page.evaluate(
      () =>
        document.documentElement.scrollWidth <= innerWidth &&
        document.documentElement.scrollHeight <= innerHeight + 1,
    ),
  ).toBe(true);
  await page.screenshot({ path: info.outputPath('desktop.png'), fullPage: true });
  await inspector.getByRole('button', { name: '关闭', exact: true }).click();
  const sessionPath = new URL(page.url()).pathname.split('/')[2];
  const detail = await (await page.request.get(`/api/v1/sessions/${sessionPath}`)).json();
  const original = detail.report_versions.find((v: { number: number }) => v.number === 1)
    .artifacts[0].artifact_id;
  await attachments.first().getByRole('button', { name: '基于此版本修改' }).click();
  await expect(page.locator('.ds-revision-banner')).toContainText('版本 1');
  const input = page.getByRole('textbox', { name: '你的问题', exact: true });
  await input.fill('把标题修改为收入分析，其余保持原样');
  await input.dispatchEvent('compositionstart');
  await input.press('Enter');
  expect(posts).toHaveLength(0);
  await input.dispatchEvent('compositionend');
  await input.press('Enter');
  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0].body.base_report_id).toBe(original);
  expect(posts[0].key).toBeTruthy();
  await expect(page.locator('.ds-chat-scroll .ds-report-attachment')).toHaveCount(3, {
    timeout: 20000,
  });
  await page.getByRole('link', { name: '文件与报告', exact: true }).click();
  await expect(
    page.getByRole('heading', { name: '文件与报告', level: 1, exact: true }),
  ).toBeVisible();
  await page.reload();
  await expect(
    page.getByRole('heading', { name: '文件与报告', level: 1, exact: true }),
  ).toBeVisible();
  expect(posts).toHaveLength(1);
  expect(errors).toEqual([]);
});

test('responsive layout, dark theme, accessibility and upload', async ({ page }, info) => {
  await page.goto('/');
  await expect(page.getByRole('heading', { name: '数据对话', exact: true })).toBeVisible();
  const results = await new AxeBuilder({ page })
    .withTags(['wcag2a', 'wcag2aa', 'wcag21aa'])
    .analyze();
  expect(
    results.violations.map((v) => ({
      id: v.id,
      nodes: v.nodes.map((n) => ({ target: n.target, issue: n.failureSummary })),
    })),
  ).toEqual([]);
  await page.getByRole('button', { name: '切换深色主题' }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await page.screenshot({ path: info.outputPath('desktop-dark.png'), fullPage: true });
  const dark = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21aa']).analyze();
  expect(
    dark.violations.map((v) => ({
      id: v.id,
      nodes: v.nodes.map((n) => ({ target: n.target, issue: n.failureSummary })),
    })),
  ).toEqual([]);
  await page.getByRole('button', { name: '切换浅色主题' }).click();
  for (const width of [1024, 768, 390]) {
    await page.setViewportSize({ width, height: 900 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(
      true,
    );
    await expect(page.getByRole('textbox', { name: '你的问题', exact: true })).toBeInViewport();
    await page.screenshot({ path: info.outputPath(`responsive-${width}.png`), fullPage: true });
  }
  await page.getByRole('button', { name: '打开会话列表' }).click();
  const history = page.getByRole('dialog', { name: '我的会话' });
  await expect(history.getByRole('navigation', { name: '最近会话' })).toBeVisible();
  await history.getByRole('button', { name: '关闭', exact: true }).click();
  await page.getByRole('button', { name: '添加数据', exact: true }).click();
  const drawer = page.getByRole('dialog', { name: '添加或选择数据' });
  await drawer.getByLabel('选择上传文件').setInputFiles({
    name: 'sample.csv',
    mimeType: 'text/csv',
    buffer: Buffer.from('month,amount\nApr,40\nMay,50\n'),
  });
  await drawer.getByRole('button', { name: '浏览可用来源' }).click();
  await drawer.getByRole('textbox', { name: '搜索数据文件' }).fill('sample.csv');
  await expect(drawer.getByTitle('sample.csv', { exact:true })).toBeVisible();
  await expect(drawer.getByRole('checkbox')).toHaveCount(0);
  await drawer.getByRole('button',{ name:'手动限定本次来源' }).click();
  await expect(drawer.getByRole('combobox',{name:'数据库来源'})).toBeVisible();
  await drawer.getByRole('button',{ name:'恢复自动选择' }).click();
  await drawer.getByRole('button', { name: '关闭', exact: true }).click();
  await expect(page.locator('.ds-selected-files')).toHaveCount(0);
  await page.getByRole('button', { name: '任务详情', exact: true }).click();
  const right = page.getByRole('dialog', { name: '任务与来源' });
  await right.getByText('下次提问的数据', { exact: true }).click();
  await expect(right.getByText('发送问题后，助手将自动选择来源。')).toBeVisible();
  await page.screenshot({ path: info.outputPath('mobile-inspector.png'), fullPage: true });
});

test('session isolation, file profile, lazy memory and safe session deletion', async ({ page }) => {
  await page.goto('/');
  await expect(page.getByRole('heading', { name: '数据对话', level: 1 })).toBeVisible();
  const original = page.url();
  await expect(page.locator('.ds-chat-scroll')).toBeVisible();
  const attachmentsBefore = await page.locator('.ds-chat-scroll .ds-report-attachment').count();
  await page.getByRole('button', { name: '新建对话' }).click();
  await expect(page.getByRole('heading', { name: '从一个数据问题开始' })).toBeVisible();
  const created = page.url();
  expect(created).not.toBe(original);
  await page.getByRole('textbox', { name: '你的问题', exact: true }).fill('本会话的草稿');
  await page.getByRole('link', { name: '数据与知识库', exact: true }).click();
  const workspace = page.getByRole('region', { name: '当前工作区' });
  await workspace.getByTitle('revenue.csv', { exact: true }).click();
  const profile = page.getByRole('dialog', { name: 'revenue.csv' });
  await expect(profile).toContainText('画像状态');
  await profile.getByRole('button', { name: '关闭', exact: true }).click();
  await page.getByRole('button', { name: '更多工具', exact: true }).click();
  await page.getByRole('menuitem', { name: 'Agent 记忆', exact: true }).click();
  await expect(page.getByText('这位专家还没有记忆记录')).toBeVisible();
  await page.getByRole('link', { name: '数据对话', exact: true }).click();
  await expect(page.getByRole('textbox', { name: '你的问题', exact: true })).toHaveValue(
    '本会话的草稿',
  );
  await page.getByRole('navigation', { name: '最近会话' }).locator('div').filter({has:page.locator('a[aria-current=true]')}).getByRole('button', { name: /会话操作/ }).click();
  await page.getByRole('menuitem', { name: '删除对话', exact: true }).click();
  await page
    .getByRole('dialog', { name: '删除对话？' })
    .getByRole('button', { name: '删除对话', exact: true })
    .click();
  await expect(page).toHaveURL(original);
  await expect(page.locator('.ds-chat-scroll .ds-report-attachment')).toHaveCount(attachmentsBefore);
});

test('polling fallback completes a task without duplicated POST; cancellation remains available', async ({
  page,
}) => {
  await page.route('**/stream?*', (r) => r.abort());
  let submissions = 0;
  page.on('request', (r) => {
    if (r.method() === 'POST' && r.url().endsWith('/messages')) submissions++;
  });
  await page.goto('/');
  await expect(page.getByRole('textbox', { name: '你的问题', exact: true })).toBeVisible();
  const input = page.getByRole('textbox', { name: '你的问题', exact: true });
  await input.fill('查询平均收入');
  await expect(page.getByRole('button', { name: '发送问题' })).toBeEnabled();
  await input.press('Enter');
  await expect(page.locator('.ds-chat-scroll')).toContainText('平均收入为 20。', {
    timeout: 20000,
  });
  expect(submissions).toBe(1);
  await input.fill('取消测试：分析收入');
  await input.press('Enter');
  const actions = page.getByRole('group', { name: '当前问题的任务操作' });
  await actions.getByRole('button', { name: '取消任务', exact: true }).click();
  await expect(page.getByText('任务已取消', { exact: true })).toBeVisible({ timeout: 20000 });
  await expect(actions).toHaveCount(0);
  await page.reload();
  await expect(page.getByText('任务已取消', { exact: true })).toBeVisible();
  expect(submissions).toBe(2);
});

test('cancels a queued question without interrupting a different running question', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: '新建对话', exact: true }).click();
  await expect(page.getByRole('heading', { name: '从一个数据问题开始' })).toBeVisible();
  const input = page.getByRole('textbox', { name: '你的问题', exact: true });
  const send = page.getByRole('button', { name: '发送问题' });
  async function submit(question: string) {
    await input.fill(question);
    await expect(send).toBeEnabled();
    const accepted = page.waitForResponse((response) =>
      response.request().method() === 'POST' && response.url().endsWith('/messages'),
    );
    await send.click();
    const response = await accepted;
    expect(response.ok()).toBeTruthy();
    await expect(input).toHaveValue('');
    await expect(page.locator('.ds-chat-scroll').getByText(question, { exact: true })).toBeVisible();
    return (await response.json()).task_id as string;
  }
  const running = await submit('取消测试：先运行的任务');
  const queued = await submit('取消测试：第二个排队任务');
  const actions = page.getByRole('group', { name: '当前问题的任务操作' });
  await expect(actions).toContainText('任务正在排队');
  const cancelled = page.waitForResponse((response) => response.url().endsWith(`/tasks/${queued}/cancel`));
  await actions.getByRole('button', { name: '取消任务', exact: true }).click();
  expect((await (await cancelled).json()).status).toBe('cancelled');
  const queuedMessage = page.locator(`.ds-message-user[data-task-id="${queued}"]`);
  await expect(queuedMessage).toContainText('任务已取消');
  const runningMessage = page.locator(`.ds-message-user[data-task-id="${running}"]`);
  await expect(runningMessage).not.toContainText('任务已取消');
  await runningMessage.getByRole('button', { name: '取消任务', exact: true }).click();
  await expect(runningMessage).toContainText('任务已取消', { timeout: 20000 });
});

test('clarification restores its task context and honors an explicitly cleared report format', async ({
  page,
}) => {
  const posts: Record<string, unknown>[] = [];
  page.on('request', (r) => {
    if (r.method() === 'POST' && r.url().endsWith('/messages')) posts.push(r.postDataJSON());
  });
  await page.goto('/');
  await page.getByRole('button', { name: '新建对话' }).click();
  await expect(page.getByRole('heading', { name: '从一个数据问题开始' })).toBeVisible();
  await page.getByRole('button', { name: '添加数据', exact: true }).click();
  const dataPanel = page.getByRole('dialog', { name: '添加或选择数据' });
  await dataPanel.getByRole('button', { name: '手动限定本次来源' }).click();
  await dataPanel.getByRole('checkbox', { name: /revenue\.csv/ }).click();
  await dataPanel.getByRole('button', { name: '返回提问' }).click();
  const format = page.getByRole('combobox', { name: '报告输出格式' });
  await format.click();
  await expect(page.getByText('HTML 报告', { exact: true })).toBeInViewport({ timeout: 5000 });
  // Ant Design's virtual list exposes a hidden ARIA mirror; click its visible label.
  await page.getByText('HTML 报告', { exact: true }).click();
  await format.press('Escape');
  const input = page.getByRole('textbox', { name: '你的问题', exact: true });
  await input.fill('需要补充示例');
  await input.press('Enter');
  await expect(page.locator('.ds-clarification')).toBeVisible();
  await page.locator('.ds-clarification').getByRole('button', { name: '补充说明' }).click();
  await expect(page.locator('.ds-composer-context')).toContainText('HTML 报告');
  await format.focus();
  await format.press('Backspace');
  await format.press('Escape');
  await expect(page.locator('.ds-composer-context')).not.toContainText('HTML 报告');
  await input.fill('一月至三月，直接给出平均收入');
  await input.press('Enter');
  await expect(page.locator('.ds-chat-scroll')).toContainText('平均收入为 20。', {
    timeout: 20000,
  });
  expect(posts).toHaveLength(2);
  expect(posts[1].reply_to_task_id).toBeTruthy();
  expect(posts[1].expected_outputs).toEqual([]);
  await expect(page.locator('.ds-chat-scroll .ds-report-attachment')).toHaveCount(0);
});

test('format menu stays visible with normal motion on a narrow screen', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  await page.setViewportSize({ width: 390, height: 900 });
  await page.goto('/');
  const format = page.getByRole('combobox', { name: '报告输出格式' });
  await format.click();
  await expect(page.getByText('HTML 报告', { exact: true })).toBeInViewport();
  await page.getByText('HTML 报告', { exact: true }).click();
  await format.press('Escape');
  await expect(page.locator('.ds-composer-context')).toContainText('HTML 报告');
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
});

test('sidebar conversation management: rename, clear and per-item delete', async ({ page }) => {
  await page.goto('/');
  await expect(page.getByRole('heading', { name: '数据对话', level: 1 })).toBeVisible();
  // The seeded 长会话性能验收 session is never the active one here.
  const seedTitle = '长会话性能验收';
  const actionsFor = (title: string) => page.getByRole('button', { name: `会话操作：${title}` });
  await page.getByRole('link', { name: seedTitle }).hover();
  await actionsFor(seedTitle).click();
  await page.getByRole('menuitem', { name: '重命名' }).click();
  const renameDialog = page.getByRole('dialog', { name: '重命名会话' });
  await renameDialog.getByRole('textbox', { name: '会话名称' }).fill('改名的长会话');
  await renameDialog.getByRole('button', { name: /保\s*存/ }).click();
  await expect(actionsFor('改名的长会话')).toBeVisible();

  await page.getByRole('link', { name: '改名的长会话' }).hover();
  await actionsFor('改名的长会话').click();
  await page.getByRole('menuitem', { name: '清空记录' }).click();
  await page
    .getByRole('dialog', { name: '清空对话记录？' })
    .getByRole('button', { name: '清空记录', exact: true })
    .click();
  await page.getByRole('link', { name: '改名的长会话' }).click();
  await expect(page.getByRole('heading', { name: '从一个数据问题开始' })).toBeVisible();

  await page.getByRole('link', { name: '改名的长会话' }).hover();
  await actionsFor('改名的长会话').click();
  await page.getByRole('menuitem', { name: '删除对话' }).click();
  await page
    .getByRole('dialog', { name: '删除对话？' })
    .getByRole('button', { name: '删除对话', exact: true })
    .click();
  await expect(actionsFor('改名的长会话')).toHaveCount(0);
});

test('first question names the session in the sidebar', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: '新建对话' }).click();
  await expect(page.getByRole('heading', { name: '从一个数据问题开始' })).toBeVisible();
  const input = page.getByRole('textbox', { name: '你的问题', exact: true });
  await input.fill('查询平均收入是多少');
  await input.press('Enter');
  await expect(page.locator('.ds-chat-scroll')).toContainText('平均收入为 20。', {
    timeout: 20000,
  });
  await expect(page.getByRole('link', { name: '查询平均收入是多少' })).toBeVisible();
});

test('running task shows the phase and elapsed time in the inspector', async ({ page }) => {
  await page.route('**/stream?*', (r) => r.abort());
  await page.goto('/');
  const input = page.getByRole('textbox', { name: '你的问题', exact: true });
  await input.fill('取消测试：分析收入');
  await page.getByRole('button', { name: '发送问题' }).click();
  // The submitted bubble is the durable signal that the task was accepted.
  await expect(
    page.locator('.ds-chat-scroll').getByText('取消测试：分析收入', { exact: true }),
  ).toBeVisible({ timeout: 20000 });
  await page.getByRole('button', { name: '任务详情' }).click();
  const inspector = page.getByRole('dialog', { name: '任务与来源' });
  await expect(inspector.getByText(/已进行/)).toBeVisible({ timeout: 30000 });
  await expect(inspector.getByText(/^(排队中|正在启动)$/).first()).toBeVisible({ timeout: 30000 });
  await inspector.getByRole('button', { name: '取消任务' }).click();
  await expect(inspector.getByText('已取消')).toBeVisible({ timeout: 15000 });
});
