"""JSON-only workflow contracts; no executable model-defined capabilities."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Specialist = Literal['retriever', 'sql_analyst', 'analyst', 'verifier', 'report_designer']


class Contract(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True)


class PlanNode(Contract):
    node_id: str = Field(pattern=r'^[a-zA-Z][a-zA-Z0-9_-]{0,47}$')
    role: Specialist
    instruction: str = Field(min_length=1, max_length=3000)
    depends_on: list[str] = Field(default_factory=list, max_length=8)
    input_refs: list[str] = Field(default_factory=list, max_length=30)
    acceptance: str = Field(min_length=1, max_length=1000)
    timeout_s: int = Field(default=120, ge=5, le=300)

    @field_validator('depends_on', 'input_refs')
    @classmethod
    def unique(cls, values):
        if len(values) != len(set(values)):
            raise ValueError('Duplicate references are not allowed')
        return values


class PlanSpec(Contract):
    schema_version: Literal['1'] = '1'
    plan_version: int = Field(default=1, ge=1)
    goal: str = Field(min_length=1, max_length=6000)
    nodes: list[PlanNode] = Field(min_length=1, max_length=8)

    @model_validator(mode='after')
    def acyclic(self):
        nodes = {n.node_id: n for n in self.nodes}
        if len(nodes) != len(self.nodes):
            raise ValueError('Node IDs must be unique')
        completed = set()
        while len(completed) < len(nodes):
            ready = {n.node_id for n in self.nodes if n.node_id not in completed
                     and set(n.depends_on) <= completed}
            if not ready:
                raise ValueError('Plan contains a cycle or missing dependency')
            completed.update(ready)
        return self

    def ancestors(self, node_id: str) -> set[str]:
        nodes = {n.node_id: n for n in self.nodes}
        found = set()
        pending = list(nodes[node_id].depends_on)
        while pending:
            item = pending.pop()
            if item not in found:
                found.add(item)
                pending.extend(nodes[item].depends_on)
        return found


class VerificationIssue(Contract):
    code: str = Field(pattern=r'^[A-Z][A-Z0-9_]{1,63}$')
    message: str = Field(min_length=1, max_length=1000)
    node_id: str | None = None


class VerificationResult(Contract):
    passed: bool
    issues: list[VerificationIssue] = Field(default_factory=list, max_length=12)
    repair_targets: list[str] = Field(default_factory=list, max_length=8)
    requires_clarification: bool = False

    @model_validator(mode='after')
    def consistent(self):
        if self.passed and (self.issues or self.repair_targets or self.requires_clarification):
            raise ValueError('Passing verification cannot contain unresolved issues')
        if not self.passed and not self.issues:
            raise ValueError('Failed verification must explain an issue')
        return self


class NodeResult(Contract):
    analysis_ids: list[str] = Field(default_factory=list, max_length=40)
    report_ids: list[str] = Field(default_factory=list, max_length=8)
    references: list[dict] = Field(default_factory=list, max_length=20)
    verification: VerificationResult | None = None
    question: str | None = Field(default=None, max_length=2000)


def validate_plan(plan: PlanSpec, task, *, kind: str, max_nodes: int = 8, profile: str = 'seven') -> None:
    if len(plan.nodes) > max_nodes:
        raise ValueError('Plan exceeds task node budget')
    allowed = {f'file:{x}' for x in task.file_ids}
    allowed |= {f'source:{x}' for x in task.database_source_ids}
    allowed |= {f'analysis:{x}' for x in task.analysis_ids}
    producers = {n.node_id for n in plan.nodes if n.role in {'sql_analyst', 'analyst'}}
    verifiers = {n.node_id for n in plan.nodes if n.role == 'verifier'}
    reports = [n for n in plan.nodes if n.role == 'report_designer']
    if not producers and not task.analysis_ids:
        raise ValueError('Analysis requires a producing node or verified input analyses')
    if not verifiers:
        raise ValueError('A verifier is required before delivery')
    if kind == 'report' and len(reports) != 1:
        raise ValueError('A report workflow requires exactly one report node')
    if kind != 'report' and reports:
        raise ValueError('Report generation was not requested')
    for node in plan.nodes:
        if profile == 'five' and node.role in {'sql_analyst', 'retriever'}:
            raise ValueError('Five-role profile uses the general analyst instead of SQL/retrieval specialists')
        ancestors = plan.ancestors(node.node_id)
        if node.role == 'sql_analyst' and not task.database_source_ids:
            raise ValueError('SQL role requires selected database sources')
        for ref in node.input_refs:
            if ref not in allowed and ref not in {f'node:{x}' for x in ancestors}:
                raise ValueError('Input reference is not authorized or is not an ancestor')
        if node.role == 'verifier' and not producers <= ancestors:
            raise ValueError('Every verifier must inspect every producing node')
        if node.role == 'report_designer' and not verifiers <= ancestors:
            raise ValueError('Reports must depend on verification')
        if node.role in {'sql_analyst', 'analyst', 'retriever'} and ancestors & verifiers:
            raise ValueError('Evidence cannot be changed after verification')
        if any(x in ancestors for x in (n.node_id for n in reports)):
            raise ValueError('Report publication must be terminal')
