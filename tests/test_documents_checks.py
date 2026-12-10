from __future__ import annotations

import zipfile

import httpx

from app.checks.numeric import check_duration, check_monthly_plan
from app.checks.regulation import RegulationChecker
from app.checks.semantic import validate_semantic_evidence
from app.documents.air_certificate import parse_air_certificate, parse_duration
from app.documents.ocr import recognize_page
from app.documents.readers import read_document
from app.matching import propose_matches


def test_docx_reader_preserves_table_cells(tmp_path):
    path = tmp_path / "sample.docx"
    xml = '''<?xml version="1.0" encoding="UTF-8"?>
    <w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>
      <w:p><w:r><w:t>Описание проекта</w:t></w:r></w:p>
      <w:tbl><w:tr><w:tc><w:p><w:r><w:t>Формат</w:t></w:r></w:p></w:tc>
      <w:tc><w:p><w:r><w:t>Информационный</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
    </w:body></w:document>'''
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", xml)
    result = read_document(path)
    assert result.text == "Описание проекта"
    assert result.tables[0]["rows"] == [["Формат", "Информационный"]]


def test_certificate_chronometry_is_minutes_seconds():
    assert parse_duration("1.10") == 70
    assert parse_duration("12:18") == 738
    assert parse_duration("1.75") is None


def test_air_certificate_preserves_repeats_and_continuation():
    document = {"document_id": "doc-1", "name": "scan.pdf", "text": "Справка за апрель 2026",
                "tables": [
                    {"page": 1, "rows": [["№", "Тема", "Формат", "Хронометраж", "Дата", "Время", "Повторы"],
                                           ["7", "Помощь жителям", "Сюжет", "1.10", "01.04.2026", "09:00", "02.04.2026"]]},
                    {"page": 2, "rows": [["№", "Тема", "Формат", "Хронометраж", "Дата", "Время", "Повторы"],
                                           ["", "продолжение темы", "", "", "", "", ""]]},
                ]}
    result = parse_air_certificate(document)
    assert len(result["rows"]) == 1
    assert result["rows"][0]["duration_seconds"] == 70
    assert result["rows"][0]["repeats"][0]["raw"] == "02.04.2026"
    assert "продолжение темы" in result["rows"][0]["theme"]


def test_incomplete_upload_does_not_fail_monthly_quota():
    result = check_monthly_plan(required={"Сюжет": 13}, rows=[{"format": "Сюжет"}] * 7,
                                complete_upload=False, all_files_processed=True)
    assert result[0]["status"] == "needs_review"


def test_unprocessed_files_prevent_positive_monthly_verdict():
    result = check_monthly_plan(required={"Сюжет": 7}, rows=[{"format": "Сюжет"}] * 7,
                               complete_upload=True, all_files_processed=False)
    assert result[0]["status"] == "needs_review"


def test_identical_names_in_other_folders_do_not_mix():
    result = propose_matches(
        [{"file_id": "f1", "relative_path": "one/04.mp4", "duration_seconds": 70}],
        [{"row_id": "other", "row_number": 4, "duration_seconds": 70, "source_folder": "two"}])
    assert result["matches"][0]["candidates"] == []


def test_borderline_duration_is_not_rounded_up():
    result = check_duration(file_id="f1", row_id="r1", actual_seconds=69.64,
                            declared_seconds=70, minimum_seconds=70)
    assert result[0]["status"] == "failed"
    assert result[1]["difference_seconds"] == -0.36
    assert result[1]["status"] == "needs_review"


def test_name_number_alone_does_not_make_match_and_ties_are_ambiguous():
    media = [{"file_id": "f", "relative_path": "1/04.mp4", "duration_seconds": 70}]
    rows = [{"row_id": "a", "row_number": 4, "theme": "Образование", "format": "Интервью"},
            {"row_id": "b", "row_number": 4, "theme": "Культура", "format": "Интервью"}]
    result = propose_matches(media, rows)
    assert result["matches"][0]["status"] == "ambiguous"
    assert not result["matches"][0]["confirmed"]


def test_fabricated_quote_is_rejected():
    result = validate_semantic_evidence(model_result={"status": "failed", "claim": "Подмена темы",
        "evidence": [{"kind": "transcript_quote", "quote": "придуманная цитата"}]},
        transcript="В записи говорится о ремонте дороги")
    assert result["status"] == "needs_review"
    assert result["evidence"] == []


def test_regulation_is_always_not_run():
    result = RegulationChecker(document_id="resolution", version_id="2026-01").check()
    assert result["status"] == "not_run"
    assert result["norm_refs"] == []


def test_ocr_uses_page_model_and_keeps_table_coordinates_without_leaking_auth():
    class Response:
        status_code = 200
        is_error = False
        def json(self):
            return {"result": {"textAnnotation": {"fullText": "Распознано", "pages": [{
                "blocks": [{"boundingBox": {"vertices": []}, "lines": [{"words": [{"text": "Распознано"}]}]}]}]}}}

    class Client:
        def post(self, url, *, headers, json):
            assert headers["Authorization"] == "Api-Key secret"
            assert json["model"] == "table"
            return Response()

    import io
    from PIL import Image
    stream = io.BytesIO()
    Image.new('RGB', (10, 10)).save(stream, format='PNG')
    result = recognize_page(stream.getvalue(), folder_id="folder", api_key="secret", model="table", client=Client())
    assert result["text"] == "Распознано"
    assert result["blocks"][0]["boundingBox"]
    assert "secret" not in str(result)


def test_operators_are_distinct():
    from app.checks.numeric import check_quantity
    assert check_quantity('quota', actual=14, expected=13, operator='min', unit='stories')['status'] == 'passed'
    assert check_quantity('quota', actual=14, expected=13, operator='exact', unit='stories')['status'] == 'failed'
    assert check_quantity('quota', actual=14, expected=13, operator='max', unit='stories')['status'] == 'failed'


def test_package_counts_confirmed_originals_not_repeats():
    from app.checks.numeric import check_package
    project = {'formats': {'Сюжет': {'minimum_duration_seconds': 70}},
               'monthly_plan': [{'month': 4, 'quotas': [{'format': 'Сюжет', 'value': 2}]}]}
    certificate = {'rows': [{'row_id': 'r1', 'row_number': 1, 'format': 'Сюжет', 'duration_seconds': 70,
                            'main_air_date': '01.04.2026', 'repeats': [{'date': '02.04.2026'}]}]}
    result = check_package(project=project, certificate=certificate,
        media=[{'file_id': 'f1', 'status': 'success', 'duration_seconds': 70}],
        matches=[{'file_id': 'f1', 'row_id': 'r1', 'confirmed': True}], year=2026, month=4, complete_upload=True)
    quota = next(c for c in result if c['check_id'] == 'monthly_quota')
    assert quota['observed']['value'] == 1
    assert quota['status'] == 'failed'


def test_package_unconfirmed_pair_blocks_monthly_verdict():
    from app.checks.numeric import check_package
    result = check_package(project={'monthly_plan': [{'month': 4, 'quotas': [{'format': 'Сюжет', 'value': 1}]}]},
        certificate={'rows': [{'row_id': 'r1', 'format': 'Сюжет'}]},
        media=[{'file_id': 'f1', 'status': 'success', 'duration_seconds': 70}],
        matches=[{'file_id': 'f1', 'row_id': 'r1', 'confirmed': False}], year=2026, month=4, complete_upload=True)
    assert next(c for c in result if c['check_id'] == 'monthly_quota')['status'] == 'needs_review'


def test_semantic_cannot_use_another_file_or_shifted_frame():
    base = {'status': 'passed', 'evidence': [{'kind': 'video_frame', 'file_id': 'wrong', 'frame_id': 'frame', 'timestamp_seconds': 2}]}
    frame = {'frame_id': 'frame', 'timestamp_seconds': 1}
    assert validate_semantic_evidence(model_result=base, sampled_frames=[frame], file_id='f')['status'] == 'needs_review'
    base['evidence'][0]['file_id'] = 'f'
    assert validate_semantic_evidence(model_result=base, sampled_frames=[frame], file_id='f')['status'] == 'needs_review'


def test_provider_semantic_adapter(settings):
    import asyncio
    from app.checks.semantic import check_semantic_with_provider
    class Provider:
        def __init__(self): self.settings = settings
        async def response(self, model, instruction, content, schema, budget, **kwargs):
            return schema.model_validate({'status': 'passed', 'claim': 'Дорога', 'reason': 'Подтверждается речью',
                'evidence': [{'kind': 'transcript_quote', 'quote': 'Ремонт дороги', 'segment_id': 's', 'file_id': 'f'}]})
    result = asyncio.run(check_semantic_with_provider(provider=Provider(), budget=None, file_id='f',
        requirement='Ремонт дорог', requirement_source={'document_id': 'd', 'quote': 'Ремонт дорог'},
        certificate_theme='Ремонт дороги', transcript='Ремонт дороги',
        segments=[{'segment_id': 's', 'text': 'Ремонт дороги', 'start_seconds': 0, 'end_seconds': 1}], duration_seconds=2))
    assert result['status'] == 'passed', result


def test_ocr_real_api_shape_preserves_cells(tmp_path):
    import io
    from PIL import Image
    stream = io.BytesIO(); Image.new('RGB', (10, 10)).save(stream, format='PNG')
    def handler(request):
        return httpx.Response(200, json={'textAnnotation': {'fullText': 'Тема',
            'blocks': [{'lines': [{'text': 'Тема'}]}],
            'tables': [{'rowCount': '1', 'columnCount': '1',
                        'cells': [{'rowIndex': '0', 'columnIndex': '0', 'text': 'Тема', 'boundingBox': {'vertices': []}}]}]}})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = recognize_page(stream.getvalue(), folder_id='folder', api_key='key', client=client, cache_dir=tmp_path)
    assert result['tables'][0]['rows'] == [['Тема']]
    assert result['lines'][0]['text'] == 'Тема'


def test_contract_roundtrip(tmp_path):
    from app.contracts import DocumentText, AirCertificate, ProjectCriteria, CheckResult
    doc = {'document_id': 'd', 'name': 'test.pdf', 'mime_type': 'application/pdf', 'text': '',
           'tables': [{'page': 1, 'rows': [['№', 'Тема', 'Хронометраж'], ['1', 'Ремонт дороги', '1.10']]}]}
    certificate = parse_air_certificate(DocumentText.model_validate(doc).model_dump())
    assert AirCertificate.model_validate(certificate).rows[0].row_id == 'd:page:1:table:0:row:2'
    assert ProjectCriteria.model_validate({'document_id': 'd'}).document_id == 'd'
    assert CheckResult.model_validate(RegulationChecker().check()).status == 'not_run'


def test_pdf_page_failure_is_independent_and_retry_is_scoped(tmp_path, monkeypatch):
    import fitz
    from app.documents import service
    from app.documents.ocr import OcrError
    path = tmp_path / 'scan.pdf'
    with fitz.open() as pdf:
        pdf.new_page(); pdf.new_page(); pdf.save(path)
    calls = []
    def fake(path, number, **kwargs):
        calls.append(number)
        if number == 2 and calls.count(2) == 1: raise OcrError('ocr_timeout', 'timeout')
        return {'text': 'Полный текст страницы', 'tables': [], 'cached': False}
    monkeypatch.setattr(service, 'recognize_pdf_page', fake)
    first = service.process_document(path, artifact_dir=tmp_path / 'artifacts', table_document=True,ocr_backend='yandex')
    assert [p['status'] for p in first['pages']] == ['success', 'error']
    assert first['extraction']['incomplete']
    second = service.process_document(path, artifact_dir=tmp_path / 'artifacts', table_document=True,ocr_backend='yandex')
    assert calls == [1, 2, 2]
    assert second['status'] == 'success'


def test_engine_contract_and_incomplete_document():
    import asyncio
    from app.checks.engine import check_media_package
    result = asyncio.run(check_media_package(project={'document_id': 'p', 'incomplete': True,
        'formats': {'Сюжет': {'minimum_duration_seconds': 70}}},
        certificate={'document_id': 'c', 'rows': [{'row_id': 'r', 'row_number': 1, 'format': 'Сюжет', 'duration_seconds': 70}]},
        media=[{'file_id': 'f', 'relative_path': '04.mp4', 'status': 'success', 'duration_seconds': 70}],
        matches=[{'file_id': 'f', 'row_id': 'r', 'confirmed': True, 'status': 'confirmed'}], year=2026, month=4))
    assert not any(c.status in {'passed', 'failed'} for c in result)
    assert any(c.check_id == 'regulation_placeholder' and c.status == 'not_run' for c in result)


def test_real_certificate_regressions():
    import json
    from pathlib import Path
    expected_durations = {
        '1': [184,167,187,70,156,149,203,681,91,215,102,114,143],
        '2': [222,93,149,177,70,83,157,767,154,137,170,251,738,103],
        '3': [160,193,74,155,148,162,145,159,186,85,174],
    }
    for key in ('1','2','3'):
        fixture = json.loads((Path(__file__).parent/'fixtures'/'air_certificates'/f'{key}.json').read_text(encoding='utf-8'))
        result = parse_air_certificate(fixture['document'])
        assert len(result['rows']) == fixture['expected_count']
        assert result['month'] == fixture['expected_month']
        assert result['year'] == 2026
        assert [r['row_number'] for r in result['rows']] == list(range(1,fixture['expected_count']+1))
        assert [r['duration_seconds'] for r in result['rows']] == expected_durations[key]
        assert all(len(r['repeats']) == 2 for r in result['rows'])
        row7=result['rows'][6]
        assert row7['continuation_sources'][0]['page'] == 2
        assert row7['source']['page'] == 1
        assert row7['needs_review']
        assert result['agreement'] is None
    assert parse_air_certificate(json.loads((Path(__file__).parent/'fixtures'/'air_certificates'/'1.json').read_text(encoding='utf-8'))['document'])['rows'][0]['main_air_date'] is None


def test_damaged_main_time_does_not_promote_repeat_to_main():
    from app.documents.air_certificate import _broadcasts
    main_date, main_time, repeated = _broadcasts('04.09.2026\nПовтор\n05.09.2026', 'i9:00\n07:00\n12:00', {})
    assert main_time is None
    assert [r['time'] for r in repeated] == ['07:00','12:00']


def test_scan_needs_review_blocks_positive_engine_verdict():
    import asyncio
    from app.checks.engine import check_media_package
    result = asyncio.run(check_media_package(project={'document_id':'p','formats':{'Сюжет':{'minimum_duration_seconds':70}}},
        certificate={'document_id':'c','requires_review':True,'rows':[{'row_id':'r','row_number':1,'format':'Сюжет','duration_seconds':70}]},
        media=[{'file_id':'f','relative_path':'1/01.mp4','status':'success','duration_seconds':70}],
        matches=[{'file_id':'f','row_id':'r','confirmed':True,'status':'confirmed'}], year=2026,month=4))
    assert not any(c.status in {'passed','failed'} for c in result)


def test_ocr_forbidden_reports_permissions_without_secret():
    import io
    from PIL import Image
    from app.documents.ocr import OcrError
    stream=io.BytesIO();Image.new('RGB',(10,10)).save(stream,format='PNG')
    def handler(request):
        return httpx.Response(403,json={'error':{'message':'Permission denied'}},headers={'x-request-id':'request-123'})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        try:
            recognize_page(stream.getvalue(),folder_id='folder',api_key='never-print-this',client=client)
        except OcrError as error:
            assert error.code == 'ocr_access_denied'
            assert error.request_id == 'request-123'
            assert 'ai.vision.user' in str(error)
            assert 'never-print-this' not in str(error)
        else:
            raise AssertionError('403 must not be successful')


def test_ocr_acceptance_stops_after_access_denied(tmp_path,monkeypatch,settings):
    from app.documents import ocr_check
    from app.documents.ocr import OcrError
    for folder in ('1 (1)','2 (1)','3 (1)'):
        p=tmp_path/'materials'/folder/'scan.pdf';p.parent.mkdir(parents=True);p.write_bytes(b'pdf')
    calls=[]
    def deny(*args,**kwargs):
        calls.append(args[0]);raise OcrError('ocr_access_denied','Permission denied',http_status=403)
    monkeypatch.setattr(ocr_check,'Settings',lambda **kwargs:settings)
    monkeypatch.setattr(ocr_check,'configure_logging',lambda settings:None)
    monkeypatch.setattr(ocr_check,'recognize_pdf_page',deny)
    monkeypatch.setattr(ocr_check,'process_document',lambda *args,**kwargs: (_ for _ in ()).throw(AssertionError('must stop')))
    result=ocr_check.run(env_file=tmp_path/'.env',materials=tmp_path/'materials',output=tmp_path/'output')
    assert result['status']=='blocked'
    assert len(calls)==1
    assert 'test-only-key' not in (tmp_path/'output'/'ocr-status.json').read_text(encoding='utf-8')
