from src.workflows.contracts import PlanSpec, NodeResult, VerificationResult
from src.workflows.scheduler import WorkflowScheduler
from src.workflows.checkpoints import open_saver
from test_workflow_execution import runtime, analysis
from test_workflow_contracts import node
from test_database_core import isolated_postgres


def test_official_sqlite_saver_keeps_graph_channels_across_connections(runtime):
    aid = analysis(runtime)
    plan = PlanSpec(goal='native', nodes=[node('a'), node('v', 'verifier', ['a'])])
    run = WorkflowScheduler(runtime, plan, lambda n,*_: NodeResult(analysis_ids=[aid]) if n.role == 'analyst'
        else NodeResult(verification=VerificationResult(passed=True)))
    ledger = run.run()
    config = {'configurable': {'thread_id': ledger['checkpoint_thread']}}
    with open_saver(runtime) as saver:
        saved = saver.get_tuple(config)
        assert saved.checkpoint['channel_values']['done'] is True
        assert saved.checkpoint['channel_values']['ledger']['nodes']['a']['status'] == 'succeeded'


def test_official_postgres_saver_in_separate_schema(runtime, isolated_postgres):
    from scripts.setup_checkpoints import setup
    settings = runtime.store.settings
    settings.workflow_checkpoint_backend = 'postgres'
    settings.platform_db_host = isolated_postgres['host']
    settings.platform_db_port = isolated_postgres['port']
    settings.platform_db_name = isolated_postgres['dbname']
    settings.platform_db_user = isolated_postgres['user']
    setup(settings, admin=False)
    aid = analysis(runtime)
    plan = PlanSpec(goal='native pg', nodes=[node('a'), node('v', 'verifier', ['a'])])
    ledger = WorkflowScheduler(runtime, plan, lambda n,*_: NodeResult(analysis_ids=[aid]) if n.role=='analyst'
        else NodeResult(verification=VerificationResult(passed=True))).run()
    with open_saver(runtime) as saver:
        saved = saver.get_tuple({'configurable': {'thread_id': ledger['checkpoint_thread']}})
        assert saved.checkpoint['channel_values']['done'] is True
