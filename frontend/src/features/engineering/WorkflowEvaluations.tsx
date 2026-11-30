import {useState} from 'react';
import {useQuery} from '@tanstack/react-query';
import {Alert, Button, Select, Table, Tag} from 'antd';
import {engineeringAPI} from './api';
import {ErrorNotice} from '../../shared/ui';

type Run={run_id:string;started_at:string;implementation_fingerprint:string;source_unchanged:boolean|null;
  complete:boolean;repetitions:number;requested_case_ids:string[]; stop_reason?:string;scoring_version?:string;
  cases?:{case_id:string;variant:string;repetition:number;passed:boolean}[];
  groups:{variant:string;samples:number;passed:number;p50_seconds:number|null;p95_seconds:number|null;
    actual_reported_tokens:number;model_calls:number;unreported_calls?:number;missing_archives?:number;usd_per_pass?:number|null}[]};
export function WorkflowEvaluations() {
  const [selected,setSelected]=useState<string>();
  const query=useQuery({queryKey:['workflow-evaluations'],queryFn:()=>
    engineeringAPI<{items:Run[]}>('/engineering/workflow-evaluations')});
  const runs=query.data?.items || [], run=runs.find(x=>x.run_id===selected) || runs[0];
  const planned=run ? run.requested_case_ids.length * run.repetitions * run.groups.length : 0;
  const executed=run?.groups.reduce((total,g)=>total+g.samples,0) ?? 0;
  return <section aria-label="多角色真实模型对照">
    <div className="engineering-toolbar"><h3>多角色真实模型对照</h3>
      <Button loading={query.isFetching} onClick={()=>void query.refetch()}>刷新模型实验</Button></div>
    <p>实验使用独立合成数据。只有题集、模型选项和实现版本一致的批次才能直接比较。此页读取已导出的结果，不发起付费调用。</p>
    {query.error && <ErrorNotice error={query.error}/>}
    {!run && !query.isPending && <Alert type="info" title="尚未导出真实模型实验"
      description="本地评测后运行 scripts/publish_eval_summary.py，再刷新此页。"/>}
    {!!run && <>
      <Select aria-label="选择多角色实验" value={run.run_id} onChange={setSelected}
        style={{minWidth:280,maxWidth:'100%'}} options={runs.map(x=>({value:x.run_id,
          label:`${new Date(x.started_at).toLocaleString('zh-CN')} · ${x.run_id.slice(0,8)}`}))}/>
      <p>题目 {run.requested_case_ids.length} 道 · 计划重复 {run.repetitions} 次 · 实现 {run.implementation_fingerprint.slice(0,16)}</p>
      <Tag>{run.complete && executed===planned?'全部执行':'部分执行或中断'}</Tag>
      <p>计划 {planned} · 已执行 {executed} · 通过 {run.groups.reduce((total,g)=>total+g.passed,0)} · 未执行 {planned-executed}</p>
      <p>判分版本 {run.scoring_version ?? '历史版本'}{executed<planned && ' · 停止原因 ' + ({token_budget:'Token 预算',operator_stop:'手动停止'}[run.stop_reason ?? ''] ?? '未记录')}</p>
      {run.source_unchanged===false && <Tag color="orange">运行期间实现有变更</Tag>}
      <Table rowKey="variant" size="small" scroll={{x:700}} pagination={false} dataSource={run.groups}
        columns={[{title:'角色方案',dataIndex:'variant'},
          {title:'通过 / 实际样本',render:(_,r)=>`${r.passed} / ${r.samples}`},
          {title:'P50 秒',dataIndex:'p50_seconds'},{title:'P95 秒',dataIndex:'p95_seconds'},
          {title:'已记录调用',dataIndex:'model_calls'},{title:'用量回执',render:(_,r)=>r.missing_archives?'调用日志不全':r.unreported_calls==null?'未记录':r.model_calls?(r.model_calls-r.unreported_calls)+' / '+r.model_calls:'无模型调用'},{title:'已报告 Token',dataIndex:'actual_reported_tokens'},
          {title:'每次通过估算费用（USD）',render:(_,r)=>r.usd_per_pass==null?'未知':r.usd_per_pass.toFixed(6)}]}/>
      <p>费用按导出时配置的模型单价计算，包含同方案失败任务及重试。单价、用量或日志不全时显示未知。</p>
      {run.cases?.length ? <details><summary>逐题结果</summary><ul>{run.cases.map(row=><li key={[row.variant,row.case_id,row.repetition].join('/')}>{row.case_id} · {row.variant} · 第 {row.repetition+1} 次 · {row.passed?'通过':'失败'}</li>)}</ul></details> : null}
      <p>失败和中断记录保留。小样本用于发现问题，不能据此填写整体业务准确率或稳定加速比。</p>
    </>}
  </section>;
}
