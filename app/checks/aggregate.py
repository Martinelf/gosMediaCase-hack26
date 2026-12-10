"""Derive a conservative verdict from individual checks and actual coverage."""
from app.contracts import BatchResult

def aggregate(result: BatchResult) -> BatchResult:
    statuses = [c.status for c in result.checks]
    if 'failed' in statuses:
        result.verdict = 'failed'
    elif 'error' in statuses:
        result.verdict = 'error'
    elif 'needs_review' in statuses:
        result.verdict = 'needs_review'
    elif 'not_run' in statuses or not result.coverage.get('checked_materials', 0):
        result.verdict = 'not_run'
    elif result.execution_status != 'completed' or not result.coverage.get('complete_upload') or not result.coverage.get('all_files_processed'):
        result.verdict = 'needs_review'
    else:
        result.verdict = 'passed'
    return result
