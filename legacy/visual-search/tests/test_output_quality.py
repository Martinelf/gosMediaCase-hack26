import json

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.quality import invalid_language_fields, russian_prose


def test_default_uses_json_mode_without_strict_schema():
    assert Settings(_env_file=None).response_format == 'json_object'


def test_invalid_language_is_shown_unverified_without_ocr_or_search(settings, provider, image_bytes):
    provider.observation.category = 'person'
    provider.observation.contains_people = True
    provider.observation.title = 'Человек на фотографии'
    provider.observation.description = '현대 한 Combat Perger 손가락을 250 발 부유부유 무대 그는 테이블와 뒤로 약간 마치며 말하고'
    provider.observation.confidence_reason = '발견, of 은 마일 manner 약간 데리고 많은 눈과 사람 저 다만 개의 Сайㅅ 229 에[]rsp.w'
    provider.observation.visible_text = '외한여상'
    with TestClient(create_app(settings, provider)) as client:
        response = client.post('/api/analyze',files={'image':('sample.png',image_bytes,'image/png')})
    assert response.status_code == 200
    data = response.json()
    assert data['response_format'] == 'text' and data['status'] == 'partial'
    assert data['model_responses'][0]['error_code'] == 'invalid_model_language'
    assert provider.calls == ['vision']
    assert '현대' in response.text
    assert '현대' not in settings.log_file.read_text(encoding='utf-8')


def test_invalid_synthesis_returns_full_unverified_output(settings, provider, image_bytes):
    provider.draft.description = '현대 한 Combat Perger 손가락을 250 발 부유부유'
    with TestClient(create_app(settings, provider)) as client:
        response = client.post('/api/analyze',files={'image':('sample.png',image_bytes,'image/png')})
    data = response.json()
    assert response.status_code == 200 and data['status'] == 'partial'
    assert data['response_format'] == 'text'
    assert '현대' in data['model_responses'][-1]['text']
    assert '현대' not in settings.log_file.read_text(encoding='utf-8')


def test_original_foreign_inscription_and_brand_names_are_allowed(provider):
    provider.observation.visible_text = '서울 Samsung Galaxy S24'
    provider.observation.title = 'Samsung Galaxy S24'
    provider.observation.description = 'На фотографии смартфон Samsung Galaxy S24 с надписью «서울» на экране.'
    assert invalid_language_fields(provider.observation) == []
    assert russian_prose('Белый Volkswagen Golf GTI.')
    assert russian_prose('Источник https://example.com/very-long-english-product-name')
    assert not russian_prose('A man wearing a blue suit near a table.')
