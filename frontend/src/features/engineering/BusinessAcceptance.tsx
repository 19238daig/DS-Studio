import { useQuery } from '@tanstack/react-query';
import { Alert, Button, Descriptions, Select, Table, Tag } from 'antd';
import { Link } from 'react-router-dom';
import { useState } from 'react';
import { ErrorNotice } from '../../shared/ui';
import { engineeringAPI } from './api';

type BusinessCase = {
  id: string; request: string; task_id: string; status: string; answer: string;
  expected: unknown[]; passed: boolean; failures: string[]; latency_seconds: number;
  tool_errors: number; telemetry: {total_tokens: number|null; model_calls: number; usage_status: string};
};
type BusinessRun = {task_id: string; session_id: string; created_at: string;
  report: {version: string; suite_sha256: string; code_sha256: string; created_at: string;
    total: number; passed: number; models: Record<string,string>; cases: BusinessCase[]}};
const caseNames:Record<string,string> = {
  orders:'已交付订单数',customers:'独立购买客户', 'item-gmv':'商品成交额',payments:'支付总额',
  freight:'运费总额',aov:'商品客单价','2017-gmv':'按年份筛选','sp-orders':'指定客户州',
  'regional-report':'区域经营报告',top3:'修改图表展示范围','remove-quality':'删除指定模块',
};

export function BusinessAcceptance() {
  const feedback=useQuery({queryKey:['business-feedback'],queryFn:()=>engineeringAPI<{
    reviewed:number;participants:number;initially_accepted:number;accepted:number;
    trials:{task_id:string;artifact_id:string|null;decision:string;manual_minutes:number|null;assisted_minutes:number|null;manual_revisions:number|null;checked:boolean;reason_group:string|null}[]
  }>('/engineering/task-reviews')});
  const [chosen, setChosen] = useState<string>();
  const query = useQuery({queryKey:['business-acceptance'],queryFn:()=>
    engineeringAPI<{items:BusinessRun[]}>('/engineering/business-evaluations')});
  const runs = query.data?.items || [];
  const run = runs.find(r=>r.task_id===chosen) || runs[0];
  return <section aria-label="真实业务验收">
    <div className="engineering-toolbar"><h3>业务试用反馈</h3><Button onClick={()=>void feedback.refetch()}>刷新反馈</Button></div>
    {feedback.error && <ErrorNotice error={feedback.error}/>}
    {feedback.data && <><p>试用者 {feedback.data.participants} 人 · 首次可用 {feedback.data.initially_accepted} / {feedback.data.reviewed} · 最终采纳 {feedback.data.accepted}</p>
      {!!feedback.data.reviewed && <Table size="small" rowKey={(_,i)=>String(i)} dataSource={feedback.data.trials} pagination={{pageSize:5}}
        columns={[{title:'任务',dataIndex:'task_id',render:(v:string)=>v.slice(0,10)},{title:'采纳',dataIndex:'decision',render:(v:string)=>v==='accepted'?'可用':'待修正'},
        {title:'手工 / 工作台（分钟）',render:(_,r)=>(r.manual_minutes??'—')+' / '+(r.assisted_minutes??'—')},
        {title:'问题类型',dataIndex:'reason_group',render:v=>v??'—'},
        {title:'人工修订次数',dataIndex:'manual_revisions',render:v=>v??'—'},
        {title:'经试用者核对后节省分钟',render:(_,r)=>r.checked&&r.decision==='accepted'&&r.manual_minutes!=null&&r.assisted_minutes!=null?(r.manual_minutes-r.assisted_minutes).toFixed(2):'—'}]}/>}</>}
    <div className="engineering-toolbar"><h3>真实业务验收</h3>
      <Button onClick={()=>void query.refetch()} loading={query.isFetching}>刷新业务验收</Button></div>
    <p>通过真实登录、问答 API 和 Worker 执行，以独立只读 SQL 核对结果。覆盖金额口径、客户去重、筛选条件，以及 HTML 报告的图表、直接结论和版本保留。</p>
    {query.error && <ErrorNotice error={query.error} retry={()=>void query.refetch()}/>}
    {!run && !query.isPending && <Alert type="info" showIcon title="尚无真实业务验收记录"
      description="在本机运行 scripts/eval_business.py --with-report 后刷新。该命令会调用已配置模型；此页面不会自动产生模型费用。"/>}
    {!!runs.length && <label>验收批次 <Select aria-label="选择业务验收批次" value={run?.task_id} onChange={setChosen}
      style={{minWidth:260,maxWidth:'100%'}} options={runs.map(r=>({value:r.task_id,
        label:`${new Date(r.created_at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'})} · ${r.report.passed}/${r.report.total}`}))}/></label>}
    {run && <>
      <Alert showIcon type={run.report.passed===run.report.total?'success':'warning'}
        title={`真实业务验收：${run.report.passed}/${run.report.total} 通过`}
        description="结果仅适用于本批次固定问题和当前数据快照，不能当作所有业务问题的准确率。"/>
      <Descriptions size="small" column={1} items={[
        {key:'model',label:'运行模型配置',children:Object.entries(run.report.models).map(([role,model])=>`${role}: ${model}`).join('；')},
        {key:'suite',label:'用例版本 / 指纹',children:`${run.report.version} / ${run.report.suite_sha256.slice(0,16)}`},
        {key:'code',label:'实现指纹',children:run.report.code_sha256.slice(0,16)},
      ]}/>
      <p><Link to={`/sessions/${run.session_id}/chat`}>打开本次验收对话与报告版本</Link></p>
      <Table<BusinessCase> size="small" rowKey="id" dataSource={run.report.cases} pagination={{pageSize:8}}
        scroll={{x:780}} expandable={{expandedRowRender:row=><div>
          <p><strong>用户问题：</strong>{row.request}</p>
          <p><strong>独立 SQL 真值：</strong>{JSON.stringify(row.expected)}</p>
          <p style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}><strong>实际回答：</strong>{row.answer || '无回答'}</p>
          {!!row.failures.length && <Alert type="error" title={row.failures.join('；')}/>}
        </div>}} columns={[
          {title:'业务场景',dataIndex:'id',render:(id:string)=>caseNames[id] || id},
          {title:'结果',dataIndex:'passed',render:(passed:boolean)=><Tag color={passed?'green':'red'}>{passed?'通过':'失败'}</Tag>},
          {title:'响应秒',dataIndex:'latency_seconds'},
          {title:'模型调用',render:(_,r)=>r.telemetry?.model_calls ?? '未知'},
          {title:'Token',render:(_,r)=>r.telemetry?.total_tokens?.toLocaleString() ?? '未知'},
          {title:'工具错误',dataIndex:'tool_errors'},
        ]}/>
    </>}
  </section>;
}
