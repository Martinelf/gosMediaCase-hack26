import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.identity import grounded_person
from app.main import create_app
from app.models import PersonMention, Source
from app.providers import CallBudget, ProviderError, YandexProvider


CAPTION = 'Михаил Котюков — участник мероприятия'
NAME = 'Михаил Котюков'


def setup_person(provider, text=CAPTION, ambiguous=False):
    provider.observation.category = 'person'
    provider.observation.contains_people = True
    provider.observation.description = 'Мужчина стоит перед стендом с читаемой подписью.'
    provider.observation.visible_text = text
    provider.draft.description = 'В подписи указано имя участника мероприятия.'
    async def extract(text, budget):
        provider.called('identity_context', budget)
        provider.caption_input = text
        return PersonMention(name=NAME, quote=CAPTION, relation='caption', ambiguous=ambiguous)
    async def search(query, budget):
        provider.called('web_search', budget)
        provider.query = query
        return [Source(id='', title=NAME + ': публикация', url='https://example.com/publication',
                       kind='web', snippet='В тексте упоминается ' + NAME)]
    provider.extract_person = extract
    provider.web_search = search


def upload(settings, provider, image_bytes, **data):
    with TestClient(create_app(settings, provider)) as client:
        return client.post('/api/analyze', files={'image': ('sample.png', image_bytes, 'image/png')}, data=data)


def test_caption_name_is_grounded_searched_and_explained(settings, provider, image_bytes):
    setup_person(provider)
    data = upload(settings, provider, image_bytes).json()
    assert data['identity_basis'] == 'visible_text'
    person = data['person_name']
    assert person['name'] == NAME and person['evidence_text'] == CAPTION
    assert person['verification'] == 'name_mentioned_in_sources'
    assert person['source_ids'] == ['s1'] and data['sources'][0]['url'] == 'https://example.com/publication'
    assert 'связь источников с фотографией не установлена' in person['explanation']
    assert 'reverse_search' not in provider.calls
    assert provider.query == NAME + ' официальный сайт'
    assert provider.payload['named_person'] == ''
    assert provider.payload['person_context']['basis'] == 'visible_text'
    assert 'image' not in provider.payload
    assert provider.calls == ['vision', 'ocr', 'identity_context', 'web_search', 'synthesis']
    logs = settings.log_file.read_text(encoding='utf-8')
    assert NAME not in logs and CAPTION not in logs


def test_caption_with_search_off_is_shown_without_external_claim(settings, provider, image_bytes):
    setup_person(provider)
    data = upload(settings, provider, image_bytes, search='off', ocr='off').json()
    assert data['person_name']['verification'] == 'not_checked'
    assert data['person_name']['source_ids'] == []
    assert 'web_search' not in provider.calls
    assert 'identity_context' in provider.calls


def test_plain_portrait_does_not_infer_name_from_face_or_question(settings, provider, image_bytes):
    setup_person(provider, text='')
    data = upload(settings, provider, image_bytes, question='Кто это — Михаил Котюков?').json()
    assert data['person_name'] is None
    assert data['identity_basis'] == 'not_identified'
    assert provider.calls == ['vision']


def test_user_name_has_separate_basis_and_skips_automatic_extraction(settings, provider, image_bytes):
    setup_person(provider)
    data = upload(settings, provider, image_bytes, named_person=NAME).json()
    assert data['person_name']['basis'] == 'user_provided_name'
    assert 'identity_context' not in provider.calls
    assert data['description'].startswith('Имя указано пользователем;')


def test_ocr_denied_preserves_visible_caption(settings, provider, image_bytes):
    setup_person(provider)
    provider.failure = 'ocr'
    data = upload(settings, provider, image_bytes).json()
    assert data['person_name']['name'] == NAME
    assert data['status'] == 'partial'
    assert CAPTION in provider.caption_input


@pytest.mark.parametrize('failed_stage', ['identity_context', 'web_search'])
def test_context_failure_returns_description_and_honest_status(settings, provider, image_bytes, failed_stage):
    setup_person(provider)
    provider.failure = failed_stage
    data = upload(settings, provider, image_bytes).json()
    assert data['status'] == 'partial'
    if failed_stage == 'identity_context':
        assert data['person_name'] is None and 'web_search' not in provider.calls
    else:
        assert data['person_name']['verification'] == 'not_checked'
    assert 'reverse_search' not in provider.calls


def test_ambiguous_names_do_not_trigger_search(settings, provider, image_bytes):
    setup_person(provider, ambiguous=True)
    data = upload(settings, provider, image_bytes).json()
    assert data['person_name'] is None
    assert 'web_search' not in provider.calls and 'synthesis' not in provider.calls


def test_call_budget_reserves_answer_and_skips_name_extraction(settings, provider, image_bytes):
    setup_person(provider)
    settings.max_provider_calls = 2
    data = upload(settings, provider, image_bytes, ocr='off').json()
    assert data['provider_calls'] <= 2 and 'identity_context' not in provider.calls
    assert data['person_name'] is None


def test_documents_do_not_use_name_lookup_even_with_people_flag(settings, provider, image_bytes):
    setup_person(provider)
    provider.observation.category = 'document'
    data = upload(settings, provider, image_bytes, named_person=NAME, search='on').json()
    assert data['person_name'] is None
    assert 'identity_context' not in provider.calls and 'web_search' not in provider.calls
    assert 'reverse_search' not in provider.calls


@pytest.mark.parametrize('changes', [
    {'name': 'Павел Петров'}, {'quote': 'Несуществующая подпись ' + NAME},
    {'ambiguous': True}, {'relation': 'mention'}, {'name': 'Михаил'},
    {'name': 'Михаил Котюко'}, {'name': 'М. Котюков'},
], ids=['hallucinated-name','hallucinated-quote','ambiguous','mentioned-author','single-word','partial-name','expanded-initials'])
def test_unsubstantiated_names_are_rejected(changes):
    data = dict(name=NAME, quote=CAPTION, relation='caption', ambiguous=False)
    data.update(changes)
    assert grounded_person(PersonMention(**data), CAPTION) is None


def test_whitespace_normalization_keeps_original_quote():
    mention = PersonMention(name=NAME, quote='Михаил\nКотюков', relation='nameplate', ambiguous=False)
    person = grounded_person(mention, 'Михаил  Котюков')
    assert person is not None and person.evidence_text == 'Михаил\nКотюков'


@pytest.mark.parametrize('api', ['responses', 'chat_completions'])
def test_extraction_adapter_receives_only_text_and_records_usage(settings, api):
    settings.answer_api = api
    calls = []
    def handler(request):
        calls.append(request)
        body = json.loads(request.content)
        assert 'input_image' not in request.content.decode() and 'data:image' not in request.content.decode()
        assert 'image_url' not in request.content.decode()
        value = dict(name=NAME, quote=CAPTION, relation='caption', ambiguous=False)
        if api == 'chat_completions':
            assert 'ambiguous' in body['messages'][0]['content']
            return httpx.Response(200, json={'choices':[{'finish_reason':'stop','message':{'content':json.dumps(value)}}],
                'usage':{'prompt_tokens':100,'completion_tokens':20,'total_tokens':120}})
        return httpx.Response(200, json={'status':'completed','output':[
            {'type':'message','content':[{'type':'output_text','text':json.dumps(value)}]}],
            'usage':{'input_tokens':100,'output_tokens':20,'total_tokens':120}})
    async def run():
        budget = CallBudget(1)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            mention = await YandexProvider(settings, client).extract_person(CAPTION, budget)
            return mention, budget.summary()
    mention, summary = asyncio.run(run())
    assert mention.name == NAME and len(calls) == 1
    assert summary['operations']['identity_context']['calls'] == 1
    assert summary['tokens']['total_tokens'] == 120


def test_malformed_vision_keeps_raw_answer_and_can_read_explicit_caption(settings, image_bytes):
    raw_text = json.dumps({'visible_text': CAPTION}, ensure_ascii=False)
    calls = []
    def handler(request):
        calls.append(request)
        body = json.loads(request.content)
        if len(calls) == 1:
            value = raw_text
        elif len(calls) == 2:
            assert 'input_image' not in json.dumps(body)
            value = json.dumps(dict(name=NAME, quote=CAPTION, relation='caption', ambiguous=False))
        else:
            raise AssertionError('No search, OCR or synthesis expected')
        return httpx.Response(200, json={'status':'completed','output':[
            {'type':'message','content':[{'type':'output_text','text':value}]}]})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
            app = create_app(settings, YandexProvider(settings, upstream))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                    return await client.post('/api/analyze',files={'image':('sample.png',image_bytes,'image/png')},
                                             data={'ocr':'off','search':'off'})
    result = asyncio.run(run())
    assert result.status_code == 200
    data = result.json()
    assert data['response_format'] == 'text' and data['model_responses'][0]['text'] == raw_text
    assert data['person_name']['name'] == NAME and data['identity_basis'] == 'visible_text'


def test_unrelated_sources_do_not_support_caption_name(settings, provider, image_bytes):
    setup_person(provider)
    async def search(query, budget):
        provider.called('web_search', budget)
        return [Source(id='', title='Другое мероприятие', url='https://example.com/other',
                       kind='web', snippet='В тексте нет искомого имени.')]
    provider.web_search = search
    data = upload(settings, provider, image_bytes).json()
    assert data['person_name']['verification'] == 'not_found'
    assert data['person_name']['source_ids'] == []


def test_missing_title_with_name_only_in_description_never_drives_lookup(settings, image_bytes):
    raw_text = json.dumps({'description': NAME}, ensure_ascii=False)
    calls = []
    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={'status':'completed','output':[
            {'type':'message','content':[{'type':'output_text','text':raw_text}]}]})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
            app = create_app(settings, YandexProvider(settings, upstream))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                    return await client.post('/api/analyze',files={'image':('sample.png',image_bytes,'image/png')})
    data = asyncio.run(run()).json()
    assert data['person_name'] is None and data['response_format'] == 'text'
    assert len(calls) == 1
