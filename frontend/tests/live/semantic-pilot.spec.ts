import { expect, test } from '@playwright/test';
import { authenticateLocal } from './auth';

test('semantic pilot exposes rechecked evidence, a report and authorized graph relations', async ({ page }) => {
  await authenticateLocal(page);
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  const evaluations = await page.request.get('/api/v1/engineering/semantic/evaluations');
  expect(evaluations.ok()).toBeTruthy();
  const pilot = (await evaluations.json()).items[0];
  expect(pilot, 'Publish a local semantic pilot run first').toBeTruthy();

  await page.goto('/sessions/' + pilot.session_id + '/engineering');
  await page.getByRole('tab', { name: '指标口径' }).click();
  await expect(page.getByRole('region', { name: '组合查询' })).toBeVisible();
  await page.getByRole('tab', { name: '质量评测' }).click();
  await expect(page.getByRole('region', { name: '语义层真实业务验收' })).toBeVisible();
  await page.getByRole('tab', { name: '业务关系与血缘' }).click();
  await page.getByRole('combobox', { name: '查看指标关系' }).click();
  await page.getByRole('option', { name: '已交付商品成交额', exact: true }).click();
  await expect(page.getByRole('list', { name: '已授权关系' })).toContainText('olist.order_items.price');
  const report = page.getByRole('link', { name: 'report.html', exact: true }).first();
  await expect(report).toBeVisible();
  await report.click();
  const frame = page.frameLocator('iframe').first();
  await expect(frame.locator('svg [id*="dsmark_"]')).toHaveCount(5);
  await expect(frame.locator('table')).toHaveCount(0);
  await expect(frame.getByText(/同期已交付订单支付额/).first()).toBeVisible();
  await frame.getByRole('button', { name: '放大图表' }).click();
  await expect(frame.locator('[data-chart-zoom]')).not.toHaveText('100%');
  await page.goto('/sessions/' + pilot.session_id + '/chat');
  await page.getByText('采用的口径与证据', { exact: true }).click();
  await expect(page.getByText('购买时间 2017-01-01 至 2018-01-01（结束日不含）').first()).toBeVisible();
  expect(errors).toEqual([]);
});
