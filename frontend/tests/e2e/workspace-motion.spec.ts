import { expect, test } from '@playwright/test';

test('workspace navigation, report entry motion and editable question starters', async ({ page, request }, info) => {
  const sessions = await (await request.get('/api/v1/sessions')).json();
  const sample = sessions.items.find((s: { title: string }) => s.title === '收入分析与报告修订');
  expect(sample).toBeTruthy();
  const endpoint = '/api/v1/sessions/' + sample.session_id;
  await page.route('**' + endpoint, async route => {
    const response = await route.fetch();
    const session = await response.json();
    const version = session.report_versions[0];
    // Keep the last version below the fold, independently of the configured viewport.
    session.report_versions = Array.from({ length: 12 }, (_, i) => ({
      ...version, version: 'ui-test-' + i, number: i + 1,
    }));
    await route.fulfill({ response, json: session });
  });
  await page.emulateMedia({ reducedMotion: 'no-preference' });
  await page.goto('/sessions/' + sample.session_id + '/reports');
  const nav = page.getByRole('navigation', { name: '工作台导航' });
  await expect(nav.getByRole('link', { name: '文件与报告' })).toHaveAttribute('aria-current', 'page');
  const rows = page.locator('.ds-report-version');
  await expect(rows).toHaveCount(12);
  await expect(rows.first()).toHaveAttribute('data-entered', '');
  await expect(rows.last()).not.toHaveAttribute('data-entered', '');
  await rows.last().scrollIntoViewIfNeeded();
  await expect(rows.last()).toHaveAttribute('data-entered', '');
  await expect(rows.last()).toHaveCSS('animation-name', 'ds-report-enter');
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await expect(rows.last()).toHaveCSS('animation-name', 'none');

  await page.getByRole('button', { name: '新建对话' }).click();
  await expect(page.getByRole('heading', { name: '从一个数据问题开始' })).toBeVisible();
  await page.screenshot({ path: info.outputPath('welcome-desktop.png') });
  await page.getByRole('button', { name: /查询指标.*白葡萄酒/ }).click();
  const input = page.getByRole('textbox', { name: '你的问题', exact: true });
  await expect(input).toBeFocused();
  await expect(input).toHaveValue('白葡萄酒的平均 pH 值是多少？');
  await page.setViewportSize({ width: 390, height: 844 });
  await page.screenshot({ path: info.outputPath('welcome-mobile.png') });
  const more = nav.getByRole('button', { name: '更多工具' });
  await expect(more).toBeInViewport({ ratio: .99 });
  await more.press('Enter');
  await page.getByRole('menuitem', { name: '工程中心' }).click();
  await expect(page.getByRole('heading', { name: '工程中心', level: 1 })).toBeVisible();
});
