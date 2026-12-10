"""Agent 1 integration entry point; application scheduling remains owned by agent 2."""
from __future__ import annotations

from .numeric import check_package
from .semantic import check_semantic_with_provider
from .regulation import RegulationChecker
from ..contracts import CheckResult, MediaAnalysis, ProjectCriteria, AirCertificate, MaterialMatch


async def check_media_package(*, project: ProjectCriteria | dict, certificate: AirCertificate | dict,
                              media: list[MediaAnalysis | dict], matches: list[MaterialMatch | dict],
                              year: int, month: int, complete_upload: bool = False,
                              provider=None, budget=None, tolerance_seconds: float = 0.0) -> list[CheckResult]:
    p = ProjectCriteria.model_validate(project).model_dump()
    c = AirCertificate.model_validate(certificate).model_dump()
    files = [MediaAnalysis.model_validate(f).model_dump() for f in media]
    links = [MaterialMatch.model_validate(m).model_dump() for m in matches]
    result = check_package(project=p, certificate=c, media=files, matches=links, year=year, month=month,
                           complete_upload=complete_upload, tolerance_seconds=tolerance_seconds)
    if p.get('incomplete') or c.get('incomplete') or c.get('requires_review'):
        for check in result:
            if check['status'] in {'passed', 'failed'}:
                check['status'] = 'needs_review'
                check.setdefault('limitations', []).append('Один из входных документов разобран не полностью')
    rows = {r['row_id']: r for r in c['rows']}
    by_file = {f['file_id']: f for f in files}
    for link in links:
        f = by_file.get(link['file_id'])
        row = rows.get(link.get('row_id'))
        if not link['confirmed'] or row is None:
            result.append({'check_id': 'semantic_content', 'status': 'needs_review',
                           'reason': 'Сначала подтвердите связь файла со строкой справки', 'object_ids': [link['file_id']]})
            continue
        if f is None or f['status'] != 'success':
            continue
        if provider is None:
            result.append({'check_id': 'semantic_content', 'status': 'not_run',
                           'reason': 'Смысловая модель не подключена', 'object_ids': [f['file_id']]})
            continue
        themes = p.get('themes', [])
        source = next((t.get('source') for t in themes if isinstance(t, dict) and t.get('source')), None)
        requirement = '\n'.join(str(t.get('text', '')) if isinstance(t, dict) else str(t) for t in themes)
        checked = await check_semantic_with_provider(provider=provider, budget=budget, file_id=f['file_id'],
                     requirement=requirement, certificate_theme=row.get('theme') or '', transcript=f['transcript'],
                     segments=f['transcript_segments'], sampled_frames=f['sampled_frames'],
                     duration_seconds=f['duration_seconds'], requirement_source=source)
        if not themes and checked['status'] in {'passed', 'failed'}:
            checked['status'] = 'needs_review'
            checked.setdefault('limitations', []).append('Тематика проекта не извлечена')
        result.append(checked)
    return [CheckResult.model_validate(r) for r in result]
