import { expect, test } from '@playwright/test';

test('a workspace member can request, confirm and remove a Feishu binding', async ({ page }) => {
  const scope = { id: 'pilot', name: '飞书测试空间', role: 'analyst', sources: [] };
  await page.route('**/api/v1/auth/status', (r) => r.fulfill({ json: { enabled: true } }));
  await page.route('**/api/v1/auth/me', (r) =>
    r.fulfill({
      json: {
        enabled: true,
        user: { username: '试点成员', platform_admin: false },
        workspace: scope,
        workspaces: [scope],
      },
    }),
  );
  let bound = false;
  let pending = false;
  await page.route('**/api/v1/channels/feishu/binding**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('/code'))
      return route.fulfill({ json: { code: 'TESTCODE', expires_in: 600 } });
    if (path.endsWith('/confirm')) {
      bound = true;
      pending = false;
    }
    if (path.endsWith('/unbind')) bound = false;
    await route.fulfill({
      json: { available: true, online: true, bound, pending, subject_hint: 'abc123' },
    });
  });
  await page.goto('/');
  await page.getByRole('button', { name: '更多工具', exact: true }).click();
  await page.getByRole('menuitem', { name: '工程中心', exact: true }).click();
  await page.getByRole('tab', { name: '用户与空间' }).click();
  const panel = page.getByRole('region', { name: '飞书机器人' });
  await panel.getByRole('button', { name: '生成飞书绑定码' }).click();
  await expect(panel.getByText('绑定 TESTCODE')).toBeVisible();
  pending = true;
  await panel.getByRole('button', { name: '刷新渠道状态' }).click();
  await expect(panel.getByText('abc123')).toBeVisible();
  await panel.getByRole('button', { name: '确认飞书身份' }).click();
  await expect(panel.getByText(/当前账号已绑定飞书/)).toBeVisible();
  await panel.getByRole('button', { name: '解除飞书绑定' }).click();
  await expect(panel.getByRole('button', { name: '生成飞书绑定码' })).toBeVisible();
});
