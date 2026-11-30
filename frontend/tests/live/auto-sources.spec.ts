import { expect, test } from '@playwright/test';
import { authenticateLocal } from './auth';

test('a report request selects PostgreSQL and attaches HTML without picking a source or a format', async ({page}) => {
  test.setTimeout(240_000);
  await authenticateLocal(page);
  const session = await page.request.post('/api/v1/sessions', {data: {title:'自动选源 · 区域复盘验收'}});
  expect(session.ok()).toBeTruthy();
  const sid = (await session.json()).session_id;
  await page.goto('/sessions/'+sid+'/chat');
  await expect(page.getByRole('combobox',{name:'数据库来源'})).toHaveCount(0);
  await page.getByRole('textbox',{name:'你的问题'}).fill('生成2017年Olist区域经营复盘报告');
  const submitted = page.waitForResponse(r => r.url().endsWith('/messages') && r.request().method()==='POST');
  await page.getByRole('button',{name:'发送问题'}).click();
  const response = await submitted;
  const payload = response.request().postDataJSON();
  expect(payload.source_mode).toBe('auto');
  expect(payload).not.toHaveProperty('file_ids');
  expect(payload).not.toHaveProperty('database_source_ids');
  await expect(page.locator('.ds-chat-scroll .ds-report-attachment')).toHaveCount(1,{timeout:210_000});
  const task = await page.request.get('/api/v1/tasks/'+(await response.json()).task_id);
  const delivered = await task.json();
  expect(delivered.source_resolution.sources.map((s:{id:string})=>s.id)).toEqual(['olist']);
  expect(delivered.telemetry.total_tokens).toBe(0);
  await expect(page.locator('[aria-label="本轮使用的来源"]').first()).toContainText('Olist');
});

test('composer auto-selects a KB file and exposes source and no-data controls', async ({ page }) => {
  test.setTimeout(90_000);
  await authenticateLocal(page);
  const response = await page.request.post('/api/v1/sessions', { data: { title: '自动选源 · 浏览器验收' } });
  expect(response.ok()).toBeTruthy();
  const sid = (await response.json()).session_id;
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto('/sessions/' + sid + '/chat');
  await expect(page.getByText('自动选择', { exact: true }).first()).toBeVisible();
  const query = page.getByRole('textbox', { name: '你的问题' });
  await query.fill('白葡萄酒平均 pH 值是多少？');
  await page.getByRole('button', { name: '发送问题' }).click();
  await expect(page.getByText('白葡萄酒的平均 pH 值为 3.188。', { exact: true })).toBeVisible({ timeout: 40_000 });
  const source = page.locator('[aria-label="本轮使用的来源"]').first();
  await expect(source).toContainText('winequality-white.csv');
  await source.getByRole('button', { name: '改用其他来源' }).click();
  await expect(query).toHaveValue('白葡萄酒平均 pH 值是多少？');
  await expect(page.getByText('手动限定', { exact: true }).first()).toBeVisible();
  await page.getByRole('combobox', { name: '数据来源模式' }).click();
  await page.getByRole('option', { name: '不用数据', exact: true }).click();
  await page.getByRole('button', { name: '发送问题' }).click();
  await expect(page.getByText(/本轮设置为不用数据/)).toBeVisible({ timeout: 30_000 });
  expect(errors).toEqual([]);
});

test('accepts an offered business clarification without manually selecting a database', async ({ page }) => {
  test.setTimeout(90_000);
  await authenticateLocal(page);
  const response = await page.request.post('/api/v1/sessions', { data: { title: '自动口径澄清 · 浏览器验收' } });
  expect(response.ok()).toBeTruthy();
  const sid = (await response.json()).session_id;
  await page.goto('/sessions/' + sid + '/chat');
  await page.getByRole('textbox', { name: '你的问题' }).fill('销售额是多少？');
  await page.getByRole('button', { name: '发送问题' }).click();
  const decision = page.getByRole('button', { name: '已交付商品成交额', exact: true });
  await expect(decision).toBeVisible({ timeout: 30_000 });
  await decision.click();
  await expect(page.getByText(/已交付商品成交额：13,221,498.11 BRL/)).toBeVisible({ timeout: 35_000 });
  await expect(page.locator('[aria-label="本轮使用的来源"]').last()).toContainText('Olist');
});
