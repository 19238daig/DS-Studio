/** Reads completed evidence and report previews; never submits model tasks. */
import {expect,test} from '@playwright/test';
import {authenticateLocal} from './auth';

test.beforeEach(async({page})=>authenticateLocal(page));

test('real business evidence is readable on desktop and mobile',async({page},info)=>{
  const errors:string[]=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.on('console',message=>{if(message.type()==='error') errors.push(message.text());});
  const result=await (await page.request.get('/api/v1/engineering/business-evaluations')).json();
  const latest=result.items.find((r:{report:{total:number}})=>r.report.total===11);
  expect(latest).toBeTruthy();
  await page.goto(`/sessions/${latest.session_id}/engineering`);
  await page.getByRole('tab',{name:'质量评测'}).click();
  const evidence=page.getByRole('region',{name:'真实业务验收'});
  await expect(evidence.getByText(`真实业务验收：${latest.report.passed}/11 通过`,{exact:true})).toBeVisible();
  await evidence.locator('button.ant-table-row-expand-icon').first().click();
  await expect(evidence.getByText('独立 SQL 真值：',{exact:false}).first()).toBeVisible();
  await page.screenshot({path:info.outputPath('business-evidence-desktop.png'),fullPage:true});
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2)).toBe(true);
  await page.screenshot({path:info.outputPath('business-evidence-mobile.png'),fullPage:true});
  await evidence.getByRole('link',{name:'打开本次验收对话与报告版本'}).click();
  await expect(page).toHaveURL(new RegExp(`/sessions/${latest.session_id}/chat$`));
  expect(errors).toEqual([]);
});

test('real report versions preserve originals and support SVG interaction',async({page},info)=>{
  test.setTimeout(90000);
  const errors:string[]=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.on('console',message=>{if(message.type()==='error') errors.push(message.text());});
  const result=await (await page.request.get('/api/v1/engineering/business-evaluations')).json();
  const run=result.items.find((r:{report:{total:number;passed:number}})=>r.report.total===11&&r.report.passed===11);
  expect(run,'A passing real business run is required').toBeTruthy();
  const session=await (await page.request.get(`/api/v1/sessions/${run.session_id}`)).json();
  expect(session.report_versions).toHaveLength(3);
  const last=session.report_versions[0];
  expect(last.base_number).toBe(2);
  const html=last.artifacts.find((a:{mime_type:string})=>a.mime_type==='text/html');
  await page.goto(`/sessions/${run.session_id}/reports/${html.artifact_id}`);
  const frame=page.frameLocator('iframe').first();
  await expect(frame.locator('svg')).toBeVisible();
  await expect(frame.locator('svg [id*="dsmark_"]')).toHaveCount(3);
  await expect(frame.locator('table')).toHaveCount(0);
  await expect(frame.getByRole('heading',{name:'数据质量与局限',exact:true})).toHaveCount(0);
  await expect(frame.locator('[data-chart-zoom]')).toHaveText('100%');
  await frame.getByRole('button',{name:'放大图表',exact:true}).click();
  await expect(frame.locator('[data-chart-zoom]')).not.toHaveText('100%');
  await frame.getByRole('button',{name:'重置',exact:true}).click();
  await expect(frame.locator('[data-chart-zoom]')).toHaveText('100%');
  await frame.locator('svg [id*="dsmark_"]').first().click();
  await expect(frame.locator('[data-chart-clear]')).toBeVisible();
  await page.screenshot({path:info.outputPath('real-report-interaction.png'),fullPage:true});
  expect(errors).toEqual([]);
});
