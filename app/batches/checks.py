"""Connect uploaded documents and confirmed bindings to the shared check engine."""
import json
import shutil
import tempfile
from pathlib import Path, PurePosixPath

from app.contracts import AirCertificate, BatchResult, CheckResult, DocumentText, MaterialMatch, ProjectCriteria
from app.documents.service import process_document
from app.checks.engine import check_media_package
from app.matching import propose_matches
from app.providers import CallBudget


def process_input_document(store, batch, file, settings):
    # Stored blobs have opaque IDs. Give readers their real suffix, never a user path.
    with tempfile.TemporaryDirectory(prefix='batch-document-') as tmp:
        source = Path(tmp) / ('input' + PurePosixPath(file.relative_path).suffix.lower())
        shutil.copyfile(store.artifact(batch.batch_id, file.file_id), source)
        document = process_document(source, document_id=file.file_id,
            artifact_dir=store.folder(batch.batch_id) / 'documents', batch_id=batch.batch_id,
            table_document=file.category == 'materials',
            ocr_options={'auth_key': settings.sber_auth_key.get_secret_value(), 'scope': settings.sber_scope})
    document.update(relative_path=file.relative_path, name=PurePosixPath(file.relative_path).name,
                    role='project' if file.category == 'project' else 'air_certificate')
    if file.category == 'materials':
        extraction = document['extraction']
        extraction['source_folder'] = str(PurePosixPath(file.relative_path).parent)
        if extraction['source_folder'] == '.': extraction['source_folder'] = ''
        for row in extraction.get('rows', []): row['source_folder'] = extraction['source_folder']
    path = store.folder(batch.batch_id) / 'documents' / file.file_id / 'document.json'
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding='utf-8')
    return document


async def check_batch(store, batch, provider, settings):
    documents, projects, certificates, checks = [], [], [], []
    for file in batch.files:
        if file.kind != 'document' or file.disposition != 'ready': continue
        path = store.folder(batch.batch_id) / 'documents' / file.file_id / 'document.json'
        if not path.exists(): continue
        raw = json.loads(path.read_text(encoding='utf-8'))
        documents.append(DocumentText.model_validate(raw))
        extraction = raw['extraction']
        if file.category == 'project':
            if extraction.get('criteria') or extraction.get('formats') or extraction.get('monthly_plan') or extraction.get('themes'):
                projects.append(ProjectCriteria.model_validate(extraction))
        else:
            certificate = AirCertificate.model_validate(extraction)
            if certificate.rows: certificates.append(certificate)
            else: checks.append(CheckResult(check_id='certificate_rows', status='needs_review', reason='Строки справки не извлечены.', object_ids=[file.file_id]))
    media = [m for f in batch.files if f.disposition == 'ready' and (m := store.media(batch.batch_id, f.file_id)) is not None]
    rows = [r.model_dump() for c in certificates for r in c.rows]
    proposal = propose_matches([m.model_dump() for m in media], rows)
    old = {m.file_id: m for m in store.result(batch).matches}
    valid_rows = {r['row_id'] for r in rows}
    matches = []
    for value in proposal['matches']:
        previous = old.get(value['file_id'])
        if previous and previous.confirmed and previous.row_id in valid_rows:
            value.update(row_id=previous.row_id, confirmed=True, status='confirmed',
                         decision_source=previous.decision_source, decision_history=previous.decision_history)
        matches.append(MaterialMatch.model_validate(value))
    project = projects[0] if len(projects) == 1 else None
    if project is None:
        checks.append(CheckResult(check_id='project_inputs', status='needs_review' if projects else 'not_run',
            reason='Нужен один однозначно определённый документ требований проекта.'))
    if not certificates:
        checks.append(CheckResult(check_id='certificate_inputs', status='not_run', reason='Эфирная справка не разобрана.'))
    if project and certificates:
        budget = CallBudget(settings.max_provider_calls)
        for certificate in certificates:
            ids = {r.row_id for r in certificate.rows}
            links = [m for m in matches if m.row_id in ids or any(c.row_id in ids for c in m.candidates)]
            # Missing and unmatched uploads block conclusions about the whole month.
            checks.extend(await check_media_package(project=project, certificate=certificate,
                media=media, matches=links, year=batch.year, month=batch.month,
                complete_upload=batch.complete_upload and len(certificates) == 1 and
                    not any(f.disposition == 'unsupported' for f in batch.files) and
                    all(f.execution_status == 'completed' for f in batch.files if f.disposition == 'ready'),
                provider=provider if hasattr(provider, 'response') else None, budget=budget))
    for match in matches:
        if not match.confirmed:
            checks.append(CheckResult(check_id='material_match', status='needs_review',
                reason='Подтвердите связь файла со строкой справки.', object_ids=[match.file_id]))
    return BatchResult(batch_id=batch.batch_id, checks=checks, documents=documents, project=project,
                       certificates=certificates, media=media, matches=matches)
