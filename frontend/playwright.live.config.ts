import { defineConfig } from '@playwright/test';
const port = Number(process.env.DS_LIVE_PORT ?? 8000);
if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error('Invalid local smoke-test port');
export default defineConfig({
  testDir: './tests/live',
  workers: 1,
  timeout: 45000,
  reporter: 'list',
  outputDir: 'test-results/live',
  use: {
    baseURL: 'http://127.0.0.1:' + port,
    browserName: 'chromium',
    channel: 'msedge',
    headless: true,
    viewport: { width: 1440, height: 1000 },
    reducedMotion: 'reduce',
  },
});
