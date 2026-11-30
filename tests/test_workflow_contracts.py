import pytest
from pydantic import ValidationError
from src.schemas import TaskSpec
from src.workflows.contracts import PlanNode, PlanSpec, VerificationResult, validate_plan
from src.roles.registry import ROLES


def node(name, role='analyst', deps=(), refs=()):
    return PlanNode(node_id=name, role=role, depends_on=list(deps), input_refs=list(refs),
                    instruction='Compute the requested result', acceptance='Registered evidence')


@pytest.mark.parametrize('nodes', [
    [node('a', deps=['b']), node('b', deps=['a'])],
    [node('a', deps=['missing'])], [node('same'), node('same')],
])
def test_invalid_dags_never_reach_execution(nodes):
    with pytest.raises(ValidationError):
        PlanSpec(goal='x', nodes=nodes)


@pytest.mark.parametrize('nodes', [
    [node('a')],
    [node('a'), node('v', 'verifier')],
    [node('a'), node('v', 'verifier', ['a']), node('late', deps=['v'])],
    [node('a'), node('v', 'verifier', ['a']), node('r', 'report_designer', ['a'])],
    [node('a', refs=['file:other']), node('v', 'verifier', ['a'])],
    [node('a', refs=['node:v']), node('v', 'verifier', ['a'])],
    [node('a', 'sql_analyst'), node('v', 'verifier', ['a'])],
])
def test_missing_verification_or_illegal_grants_are_rejected(nodes):
    plan = PlanSpec(goal='x', nodes=nodes)
    with pytest.raises(ValueError):
        validate_plan(plan, TaskSpec(session_id='s', request='x', file_ids=['selected']), kind='analysis')


def test_legal_parallel_plan_and_seven_capabilities():
    plan = PlanSpec(goal='x', nodes=[node('kb', 'retriever'), node('sql', 'sql_analyst'),
        node('calc', deps=['sql', 'kb']), node('v', 'verifier', ['calc']),
        node('r', 'report_designer', ['v'])])
    validate_plan(plan, TaskSpec(session_id='s', request='x', database_source_ids=['olist']), kind='report')
    assert plan.ancestors('v') == {'calc', 'sql', 'kb'}
    assert len(ROLES) == 7
    assert 'run_python' not in ROLES['sql_analyst'].tools
    assert not {'run_sql', 'run_python', 'create_report'} & ROLES['verifier'].tools


def test_passing_review_cannot_hide_unresolved_issues():
    with pytest.raises(ValidationError):
        VerificationResult(passed=True, repair_targets=['a'])
    with pytest.raises(ValidationError):
        VerificationResult(passed=False)
