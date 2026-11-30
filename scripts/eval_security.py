"""Thirty existing security/fault scenario families, with actual JUnit evidence.

Exports the versioned scenario inventory. --run executes it without model calls;
--junit reuses a full regression result instead of rerunning those tests.
Parameterized assertions remain separate JUnit cases and count only once per family.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET
ROOT=Path(__file__).resolve().parents[1]
SCENARIOS=[
 ('DAG cycle/duplicate/dependency rejection','test_workflow_contracts','test_invalid_dags_never_reach_execution'),
 ('DAG references cannot widen grants','test_workflow_contracts','test_missing_verification_or_illegal_grants_are_rejected'),
 ('Verification cannot pass with unresolved issues','test_workflow_contracts','test_passing_review_cannot_hide_unresolved_issues'),
 ('Concurrent token reservations','test_workflow_execution','test_budget_reservations_are_atomic_and_unknown_is_not_zero'),
 ('Provider fallback shares call budget','test_workflow_execution','test_provider_failover_cannot_bypass_call_budget'),
 ('Bounded failed review repair','test_workflow_execution','test_repeated_failed_verification_is_bounded'),
 ('Cancellation never publishes downstream','test_workflow_execution','test_cancellation_persists_interruption_and_never_publishes'),
 ('Concurrent role contexts stay isolated','test_workflow_execution','test_node_runtime_does_not_share_mutable_state'),
 ('Model cannot override hard evidence checks','test_workflow_execution','test_rule_failure_cannot_be_overridden_by_verifier'),
 ('Changed input rejects checkpoint reuse','test_workflow_execution','test_changed_file_blocks_checkpoint_reuse'),
 ('Retriever cannot invent citations','test_workflow_execution','test_retriever_cannot_submit_invented_citations'),
 ('Python specialist has no SQL tools','test_workflow_execution','test_new_analyst_has_no_sql_execution_tools'),
 ('Semantic query injection and invalid scope','test_semantic_query','test_semantic_input_cannot_inject_sql_or_invalid_scope'),
 ('Revoked document filtered before vector ranking','test_knowledge_index','test_revocation_filters_before_dense_retrieval'),
 ('Tampered source rejects old generation','test_knowledge_index','test_tampered_source_cannot_serve_old_generation'),
 ('Expired memory removed from prompts and vectors','test_knowledge_index','test_expired_memory_is_absent_from_summary_and_vector_search'),
 ('Failed/cancelled experience never promotes','test_memory','test_failed_unverified_or_cancelled_experience_never_promotes'),
 ('Credentials and bulk memory rejected','test_memory','test_credentials_and_bulk_tables_are_rejected'),
 ('Preference cannot authorize unverified experience','test_memory','test_explicit_preference_does_not_validate_unverified_experience'),
 ('Wrong issuer/audience/expiry/subject JWT rejected','test_mcp_remote_auth','test_invalid_token_is_not_authorized'),
 ('Non-loopback plaintext OAuth denied','test_mcp_remote_auth','test_non_loopback_http_auth_endpoints_are_rejected'),
 ('Remote MCP requires account platform','test_mcp_remote_auth','test_remote_mcp_cannot_start_without_account_platform'),
 ('Actual HTTP RBAC and live grant revocation','test_mcp_http_integration','test_http_oauth_handshake_rbac_and_revocation'),
 ('File paths/checksums reject tampering','test_storage','test_artifact_path_and_checksum'),
 ('Cancellation cannot be overwritten','test_storage','test_cancel_cannot_be_overwritten'),
 ('Profile metadata cannot modify authorization','test_storage','test_profile_metadata_cannot_change_source_authorization'),
 ('Permanent atomic-write failure retains original','test_storage','test_atomic_write_permanent_permission_failure_preserves_old_file_and_cleans_temp'),
 ('Cross-session upload and path restrictions','test_api','test_upload_names_limits_and_cross_session'),
 ('Download requires completed registered untampered artifact','test_api','test_download_only_registered_completed_untampered'),
 ('Atomic daily task quota under contention','test_daily_quota','test_daily_quota_is_atomic_across_concurrent_submissions'),
]


def main():
    p=argparse.ArgumentParser();p.add_argument('--run',action='store_true');p.add_argument('--junit',type=Path)
    args=p.parse_args(); directory=ROOT/'.runtime/security-evaluations';directory.mkdir(parents=True,exist_ok=True)
    inventory=[dict(id=f'security-{i+1:02}',scenario=label,test=f'tests/{module}.py::{name}')
        for i,(label,module,name) in enumerate(SCENARIOS)]
    (ROOT/'config/benchmarks/security-v1.json').write_text(json.dumps(dict(version='security-v1',families=inventory),indent=2))
    junit=args.junit
    if args.run:
        junit=directory/'junit.xml'
        result=subprocess.run([sys.executable,'-m','pytest','-q','--junitxml='+str(junit),*[x['test'] for x in inventory]],cwd=ROOT)
        if not junit.exists(): raise SystemExit(result.returncode or 1)
    if not junit:
        print('Exported 30 scenario families; pass --run or --junit <full-regression.xml> for evidence.');return
    cases=ET.parse(junit).getroot().findall('.//testcase')
    rows=[]
    for spec,(_,module,name) in zip(inventory,SCENARIOS):
        matches=[c for c in cases if c.get('classname','').endswith(module) and c.get('name','').split('[')[0]==name]
        passed=bool(matches) and all(not any(c.find(x) is not None for x in ['failure','error','skipped']) for c in matches)
        rows.append(dict(**spec,passed=passed,assertion_cases=len(matches)))
    report=dict(version='security-v1',scenario_families=30,passed=sum(x['passed'] for x in rows),
        junit=str(junit),model_api_calls=0,items=rows)
    (directory/'report.json').write_text(json.dumps(report,indent=2))
    print(json.dumps({k:v for k,v in report.items() if k!='items'},indent=2))
    if report['passed']!=30: raise SystemExit(1)


if __name__=='__main__':main()
