from unittest.mock import Mock
import pytest
from bs4 import BeautifulSoup
from src.config import Settings
from src.storage import Store, StoreError
from src.schemas import TaskSpec
from src.data import DataService
from src.agents import TaskRuntime
from src.result_charts import chart_from_result
from src.reporting import ReportService


@pytest.fixture
def ranking(tmp_path):
    store=Store(Settings(workspace=tmp_path))
    (tmp_path/'KB'/'sales.csv').write_text('state,revenue\nSP,100.25\nRJ,50.125\nMG,20.50\n',encoding='utf8')
    fid=store.refresh_kb()[0]['file_id']
    task=TaskSpec(session_id=store.new_session()['session_id'],request='各州销售额Top2报告',file_ids=[fid])
    store.create_task(task)
    source=DataService(store).analyze(task,fid,'rows')
    return store,task,source,TaskRuntime(task,store,Mock(),lambda:False)


def test_fixed_renderer_binds_rank_and_preserves_source(ranking):
    store,task,source,runtime=ranking
    original=store.get_analysis(source.analysis_id,task.session_id).model_dump()
    result=chart_from_result(runtime,source.analysis_id,source.table_ids[0],'state','revenue','州销售额排名',2,value_label='销售额')
    derived=store.get_analysis(result['analysis_id'],task.session_id)
    assert derived.metrics['leader_value']=='100.25'
    assert derived.metrics['leader_category']=='SP'
    assert derived.metrics['second_value']=='50.125'
    assert store.get_analysis(source.analysis_id,task.session_id).model_dump()==original
    report=ReportService(store).generate(task,[derived.analysis_id],formats=['html'])
    soup=BeautifulSoup(store.resolve_artifact(report.report_ids[0]).read_text(encoding='utf8'),'html.parser')
    assert len(soup.select('svg [id*="dsmark_"]'))==2
    assert 'SP' in soup.select_one('.report-conclusion').get_text()
    assert '最高' in soup.select_one('.report-conclusion').get_text()
    assert '{{metric:' not in soup.get_text()
    assert not soup.select('h2[data-section="metrics_summary"]')
    assert not soup.select('table')


def test_cross_table_and_invalid_numeric_column_fail(ranking):
    store,task,source,runtime=ranking
    with pytest.raises(StoreError):
        chart_from_result(runtime,source.analysis_id,'other-table','state','revenue','排名',2)
    with pytest.raises(StoreError):
        chart_from_result(runtime,source.analysis_id,source.table_ids[0],'revenue','state','排名',2)


def test_structured_chart_revision_keeps_old_report_and_uses_same_complete_table(ranking):
    from src.storage import file_hash
    store,task,source,runtime=ranking
    result=chart_from_result(runtime,source.analysis_id,source.table_ids[0],'state','revenue','州销售额Top2',2,value_label='销售额')
    derived=store.get_analysis(result['analysis_id'],task.session_id)
    service=ReportService(store)
    base=service.generate(task,[derived.analysis_id],formats=['html'])
    store.update_task(task.task_id,status='succeeded',result=base.model_dump())
    original_hash=file_hash(store.resolve_artifact(base.report_ids[0]))
    revision=TaskSpec(session_id=task.session_id,request='Top2改Top1',file_ids=task.file_ids)
    store.create_task(revision)
    changed=service.generate(revision,[derived.analysis_id],base_report_id=base.report_ids[0],
        chart_changes=[{'chart_id':derived.chart_ids[0],'top_n':1}])
    assert changed.status=='completed'
    soup=BeautifulSoup(store.resolve_artifact(changed.report_ids[0]).read_bytes(),'html.parser')
    assert len(soup.select('svg [id*="dsmark_"]'))==1
    assert file_hash(store.resolve_artifact(base.report_ids[0]))==original_hash
    assert not soup.select('table')


def test_pinned_revision_goes_to_report_specialist_without_coordinator_model(ranking):
    from src.agents import run_task
    from test_agents import models,call
    from src.services import Services
    from src.schemas import MessageRequest
    store,task,source,runtime=ranking
    base=ReportService(store).generate(task,[source.analysis_id],formats=['html'])
    store.update_task(task.task_id,status='succeeded',result=base.model_dump())
    record=Services(store).submit(task.session_id,MessageRequest(content='删除数据质量与局限模块',base_report_id=base.report_ids[0]))
    revision=TaskSpec.model_validate(record['spec'])
    seen,factory=models([],report=[call('apply_report_edit',{'options':{'layout_changes':{'include_quality_and_limitations':False}}})])
    result=run_task(revision,store,Mock(),lambda:False,model_factory=factory)
    assert result['status']=='completed',result
    assert result['report_ids']
    assert seen['main']._index==0


def test_top_display_count_is_bound_without_authorizing_arbitrary_numbers(ranking):
    store,task,source,runtime=ranking
    result=chart_from_result(runtime,source.analysis_id,source.table_ids[0],'state','revenue','州销售额Top2',2,value_label='销售额')
    derived=store.get_analysis(result['analysis_id'],task.session_id)
    service=ReportService(store)
    report=service.generate(task,[derived.analysis_id],title='州销售额Top2报告',formats=['html'],
        narrative={'summary':'Top2中领先的州为{{metric:'+derived.analysis_id+':leader_category}}。'})
    assert report.status=='completed'
    # A count from the chart cannot authorize a fabricated amount or percent.
    for bad in ['销售额为2元。','占比为2%。','Top3州销售额报告']:
        rejected=service.generate(task,[derived.analysis_id],title=bad,formats=['html'])
        assert rejected.status=='need_analysis',bad


def test_report_prose_schema_is_loaded_on_demand_without_removing_custom_capability(ranking):
    from dataclasses import dataclass,field,replace
    from src.agents import report_tools
    from src.agent_optimization import ContextPolicyMiddleware,tool_name
    from langchain_core.utils.function_calling import convert_to_openai_tool
    store,task,source,runtime=ranking
    tools=report_tools(runtime)
    @dataclass
    class Request:
        tools:list
        messages:list=field(default_factory=list)
        system_message:object=None
        def override(self,**changes): return replace(self,**changes)
    policy=ContextPolicyMiddleware(runtime,'report_designer')
    def schema(request):
        tool=next(t for t in request.tools if tool_name(t)=='create_report')
        return convert_to_openai_tool(tool)['function']['parameters']['properties']['options']['properties']
    thin=policy.wrap_model_call(Request(tools),lambda r:r)
    assert 'narrative' not in schema(thin)
    next(t for t in tools if t.name=='report_options').invoke({'section':'narrative'})
    custom=policy.wrap_model_call(Request(tools),lambda r:r)
    assert 'narrative' in schema(custom)
