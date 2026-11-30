/** Explicit, low-cost product acceptance: creates one labeled session; no LLM. */
import { expect, test } from '@playwright/test';
import { authenticateLocal } from './auth';
test('authenticated frontend submits benchmark and a real versioned PostgreSQL metric', async ({page},info)=>{
  test.setTimeout(90000);
  await authenticateLocal(page);
  const response=await page.request.post('/api/v1/sessions',{data:{title:'工程升级验收'}});
  expect(response.ok()).toBe(true);
  const session=await response.json();
  await page.goto(`/sessions/${session.session_id}/engineering`);
  await page.getByRole('tab',{name:'质量评测'}).click();
  await page.getByRole('button',{name:'运行离线评测',exact:true}).click();
  await expect(page.getByText(/100\/100 通过/)).toBeVisible({timeout:60000});
  await page.screenshot({path:info.outputPath('benchmark-100-passed.png'),fullPage:true});
  await page.getByRole('tab',{name:'指标口径'}).click();
  await page.getByRole('combobox',{name:'选择业务指标'}).click();
  await page.locator('.ant-select-dropdown').getByText('已交付订单数',{exact:true}).click();
  await page.getByRole('button',{name:'按此口径查询',exact:true}).click();
  await expect(page.getByText(/已交付订单数：96478 单/)).toBeVisible({timeout:30000});
  await page.screenshot({path:info.outputPath('postgres-business-metric.png'),fullPage:true});
  await info.attach('acceptance-session',{body:session.session_id,contentType:'text/plain'});
});
