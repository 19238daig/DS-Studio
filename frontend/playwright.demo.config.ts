import {defineConfig} from '@playwright/test';
export default defineConfig({
  testDir:'./tests/demo',workers:1,timeout:45000,reporter:'list',outputDir:process.env.DS_DEMO_OUTPUT || 'test-results/demo',
  use:{baseURL:process.env.DS_DEMO_URL || 'https://localhost:18443',browserName:'chromium',channel:'msedge',headless:true,
    ignoreHTTPSErrors:true,viewport:{width:1440,height:1000},reducedMotion:'reduce'},
});
