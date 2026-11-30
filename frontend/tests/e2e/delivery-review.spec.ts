import { expect, test } from '@playwright/test';
import AxeBuilder from '@axe-core/playwright';

test('loads the trial, follows its evidence, and persists a delivery review', async ({ page }) => {
  const errors: string[] = [];
  page.on('pageerror', (e) => errors.push(e.message));
  const session = await page.request.post('/api/v1/sessions', { data: { title: '售后制度验收' } });
  const sid = (await session.json()).session_id;
  try {
    await page.goto('/sessions/' + sid + '/chat');
    await page.getByRole('button', { name: '载入售后工单与制度示例' }).click();
    await expect(page.getByRole('textbox', { name: '你的问题' })).toHaveValue(/2025-08-31/);
    await page.getByRole('button', { name: '发送问题' }).click();
    await expect(page.getByText(/超时率为 33.33%/).first()).toBeVisible({ timeout: 40000 });
    const link = page.getByRole('link', { name: '制度 2025-B 第 3 条' });
    const audit = await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa']).analyze();
    expect(
      audit.violations
        .filter((v) => v.impact === 'critical' || v.impact === 'serious')
        .map((v) => v.id),
    ).toEqual([]);
    const clause = await page.request.get((await link.getAttribute('href'))!);
    expect(await clause.text()).toContain('24 小时');
    await page.getByRole('button', { name: '评价回答' }).click();
    await page.getByRole('radio', { name: '可直接使用' }).check();
    await page.getByRole('checkbox', { name: '已用独立数据核对结论' }).check();
    await page.getByRole('button', { name: '保存反馈' }).click();
    await page.reload();
    await page.getByRole('button', { name: '评价回答' }).click();
    await expect(page.getByRole('radio', { name: '可直接使用' })).toBeChecked();
    expect(errors).toEqual([]);
  } finally {
    await page.request.delete('/api/v1/sessions/' + sid);
  }
});
