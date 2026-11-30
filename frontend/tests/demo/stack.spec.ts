import {expect,test} from '@playwright/test';
import {readFileSync} from 'node:fs';
import {resolve} from 'node:path';

const env=Object.fromEntries(readFileSync(process.env.DS_DEMO_ENV || resolve('../.runtime/demo-stack/demo.env'),'utf8').split(/\r?\n/)
  .filter(line=>line.includes('=')).map(line=>[line.slice(0,line.indexOf('=')),line.slice(line.indexOf('=')+1)]));

test('viewer opens the seeded report and native DAG, writes remain denied',async({page},info)=>{
  if(process.env.DS_DEMO_WORKERS){
    const health=await (await page.request.get('/api/v1/health')).json();
    expect(health.worker.mode).toBe('leased');
    expect(health.worker.workers).toHaveLength(Number(process.env.DS_DEMO_WORKERS));
  }
  const login=await page.request.post('/api/v1/auth/login',{data:{username:'demo_viewer',password:env.DEMO_VIEWER_PASSWORD}});
  expect(login.ok()).toBeTruthy();
  const sessions=(await (await page.request.get('/api/v1/sessions')).json()).items;
  let seed:any,sid='';
  for(const session of sessions){
    const full=await (await page.request.get(`/api/v1/sessions/${session.session_id}`)).json();
    for(const id of full.tasks || []){
      const task=await (await page.request.get(`/api/v1/tasks/${id}`)).json();
      if(task.kind==='demo_seed'){seed=task;sid=session.session_id;break;}
    }
    if(seed)break;
  }
  expect(seed?.status).toBe('succeeded');
  expect(seed.workflow.checkpoint_backend).toBe('postgres');
  expect(Object.values(seed.workflow.nodes).every((node:any)=>node.status==='succeeded')).toBeTruthy();
  const rid=seed.result.report_ids[0];
  const download=await page.request.get(`/api/v1/artifacts/${rid}/download`);
  expect(download.ok()).toBeTruthy();expect((await download.body()).length).toBeGreaterThan(1000);
  await page.goto(`/sessions/${sid}/reports/${rid}`);
  await expect(page.getByRole('heading',{name:'合成销售分析示例'})).toBeVisible();
  await expect(page.frameLocator('iframe[title="完整报告预览"]').locator('body')).toContainText('450');
  await page.screenshot({path:info.outputPath('viewer-report.png'),fullPage:true});
  const denied=await page.request.post('/api/v1/sessions',{data:{title:'Viewer must not create'}});
  expect(denied.status()).toBe(403);
});

test('owner rebuilds the knowledge index through the real Worker',async({page},info)=>{
  expect((await page.request.post('/api/v1/auth/login',{data:{username:'demo_owner',password:env.DEMO_OWNER_PASSWORD}})).ok()).toBeTruthy();
  const sessions=(await (await page.request.get('/api/v1/sessions')).json()).items;
  const sid=sessions[0].session_id;
  const before=await (await page.request.get(`/api/v1/sessions/${sid}/knowledge-index`)).json();
  await page.goto(`/sessions/${sid}/engineering`);
  await expect(page.getByRole('heading',{name:'运行证据'})).toBeVisible();
  await page.getByRole('tab',{name:'知识索引'}).click();
  await page.getByRole('button',{name:'后台重建索引'}).click();
  await expect.poll(async()=>{
    const current=await (await page.request.get(`/api/v1/sessions/${sid}/knowledge-index`)).json();
    return current.ready && current.generation!==before.generation;
  },{timeout:20000}).toBeTruthy();
  await page.getByRole('tab',{name:'质量评测'}).click();
  await expect(page.getByRole('heading',{name:'多角色真实模型对照'})).toBeVisible();
  await page.screenshot({path:info.outputPath('owner-evaluations.png'),fullPage:true});
});
