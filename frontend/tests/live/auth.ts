import { readFileSync, existsSync } from 'node:fs';
import { resolve } from 'node:path';
import type { Page } from '@playwright/test';
export async function authenticateLocal(page: Page) {
  const status = await (await page.request.get('/api/v1/auth/status')).json();
  if (!status.enabled) return;
  const file = resolve('../.runtime/project-upgrade-20261104/local-owner-credentials.txt');
  const raw = existsSync(file) ? readFileSync(file,'utf8') : '';
  const username = process.env.DS_TEST_USERNAME || raw.match(/^Username: (.+)$/m)?.[1];
  const password = process.env.DS_TEST_PASSWORD || raw.match(/^Password: (.+)$/m)?.[1];
  if (!username || !password) throw new Error('Set DS_TEST_USERNAME and DS_TEST_PASSWORD for authenticated local smoke tests');
  const result = await page.request.post('/api/v1/auth/login',{data:{username,password}});
  if (!result.ok()) throw new Error('Local smoke test login failed; update DS_TEST_PASSWORD after changing your password');
}
