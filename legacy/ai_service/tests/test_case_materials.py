"""Opt-in regression tests against supplied real files (no cloud or ASR)."""
import os
from pathlib import Path
import pytest
from ai_service.app.config import Settings
from ai_service.app.documents.reader import read_document
from ai_service.app.documents.criteria import extract_details
from ai_service.app.llm.client import GigaChatClient
from ai_service.app.schemas.contract import DocumentRequest
from ai_service.app.transcription.media import probe
from ai_service.app.rules.numeric import duration_check

pytestmark=pytest.mark.skipif(not os.getenv('AI_CASE_ROOT'),reason='Set AI_CASE_ROOT to supplied case directory')


def test_real_tv_criteria():
    settings=Settings(asr_enabled=False,allow_cloud=False)
    path=Path(os.environ['AI_CASE_ROOT'])/'Пример.docx'
    doc=read_document(path,'example.docx','project',settings)
    req=DocumentRequest(report_id='1',organization='test',project='TV',month=12,year=2026,documents=[])
    result=extract_details(req,[doc],GigaChatClient(settings),[])
    assert result.criteria.material_count==145
    assert result.criteria.total_duration_sec==21300
    assert result.criteria.min_duration_by_type=={'extended':140,'news':70,'thematic':660}
    assert result.criteria.format_counts=={'extended':75,'news':60,'thematic':10}
    assert result.criteria.monthly_schedule['7']['total'] is None
    assert result.criteria.deadline=='2026-12-15'
    assert 'Образование' in result.criteria.topics


def test_real_fractional_duration():
    path=Path(os.environ['AI_CASE_ROOT'])/'Доп материалы'/'Конкурс'/'1 (1)'/'04.mp4'
    info=probe(path,Settings())
    assert info.duration_sec==69.64
    assert '0.36' in duration_check(info.duration_sec,70).reason
