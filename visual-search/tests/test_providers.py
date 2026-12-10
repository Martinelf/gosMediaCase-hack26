import asyncio
import base64
import io
import json

import httpx
import pytest
from PIL import Image

from app.images import prepare_image, InvalidImage
from app.config import Settings
from app.models import Observation
from app.providers import CallBudget, ProviderError, YandexProvider, parse_model_json, safe_url


@pytest.mark.parametrize('url', ['javascript:alert(1)', 'http://127.0.0.1/x', 'https://localhost/a',
                               'https://user:password@example.com', 'https://10.1.1.1',
                               'https://[::1]/', 'https://host.local/a', 'https://a.com/\nfoo'])
def test_unsafe_source_urls_rejected(url):
    assert safe_url(url) is None


def test_public_source_url_allowed():
    assert safe_url('https://yandex.ru/a?x=1') == 'https://yandex.ru/a?x=1'


def test_response_api_contract_and_auth(settings, image_bytes, provider):
    seen = []
    def handler(request):
        body = json.loads(request.content)
        seen.append((request, body))
        assert str(request.url) == 'https://ai.api.cloud.yandex.net/v1/responses'
        assert request.headers['Authorization'] == 'Api-Key test-only-key'
        assert request.headers['OpenAI-Project'] == 'test-folder'
        assert request.headers['x-data-logging-enabled'] == 'false'
        assert body['model'] == 'gpt://test-folder/qwen3.6-35b-a3b'
        assert body['store'] is False
        assert body['text']['format']['type'] == 'json_schema'
        return httpx.Response(200, json={'status':'completed','output':[{'type':'message','content':[
            {'type':'output_text','text':provider.observation.model_dump_json()}]}]})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            p=YandexProvider(settings,client)
            return await p.observe(prepare_image(image_bytes,'image/png',settings),CallBudget(1))
    result=asyncio.run(run())
    assert result.category=='vehicle'
    assert seen[0][1]['input'][0]['content'][1]['image_url'].startswith('data:image/jpeg;base64,')


def test_search_ocr_and_reverse_wire_contracts(settings, image_bytes):
    def handler(request):
        data=json.loads(request.content)
        path=request.url.path
        if path.endswith('/web/search'):
            assert data['query']['searchType']=='SEARCH_TYPE_RU'
            xml='<yandexsearch><response><results><grouping><group><doc><url>https://example.com/object</url><title>Пример <hlword>GTI</hlword></title><passages><passage>Описание объекта</passage></passages></doc></group></grouping></results></response></yandexsearch>'
            return httpx.Response(200,json={'rawData':base64.b64encode(xml.encode()).decode()})
        if path.endswith('/search_by_image'):
            assert base64.b64decode(data['data']).startswith(b'\xff\xd8')
            assert 'url' not in data
            return httpx.Response(200,json={'images':[{'pageUrl':'https://example.org/photo',
                'pageTitle':'Совпадение','passage':'Сниппет','url':'https://cdn.example.org/p.jpg'},
                {'pageUrl':'javascript:evil()'}]})
        assert path=='/ocr/v1/recognizeText'
        assert data['mimeType']=='JPEG' and data['languageCodes']==['*']
        return httpx.Response(200,json={'textAnnotation':{'fullText':'ПРИМЕР 123'}})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            p=YandexProvider(settings,client)
            image=prepare_image(image_bytes,'image/png',settings)
            budget=CallBudget(3)
            return await asyncio.gather(p.web_search('Golf',budget),p.reverse_search(image,budget),p.ocr(image,budget))
    web,reverse,ocr=asyncio.run(run())
    assert web[0].title=='Пример GTI' and web[0].snippet=='Описание объекта'
    assert len(reverse)==1 and reverse[0].kind=='reverse_image'
    assert ocr=='ПРИМЕР 123'


@pytest.mark.parametrize('status,code',[(401,'provider_access_denied'),(403,'provider_access_denied'),
                                    (429,'provider_rate_limit'),(500,'provider_unavailable'),
                                    (400,'provider_configuration')])
def test_upstream_errors_are_redacted(settings, status, code):
    def handler(request):
        return httpx.Response(status,text='SECRET_KEY_AND_PRIVATE_OCR_TEXT')
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await YandexProvider(settings,client).web_search('test',CallBudget(1))
    with pytest.raises(ProviderError) as error:
        asyncio.run(run())
    assert error.value.code==code
    assert 'SECRET' not in str(error.value)


def test_invalid_model_json_redacted():
    with pytest.raises(ProviderError) as error:
        parse_model_json('{"private":"secret"}',Observation)
    assert 'secret' not in str(error.value)


def test_iam_auth_and_separate_search_key(settings):
    settings.yandex_api_key=''
    settings.yandex_iam_token='iam-test'
    settings.yandex_search_api_key='search-test'
    p=YandexProvider(settings,None)
    assert p.headers()['Authorization']=='Bearer iam-test'
    assert p.headers('search')['Authorization']=='Api-Key search-test'


def test_image_exif_removed_and_webp_accepted(settings):
    stream=io.BytesIO()
    image=Image.new('RGB',(140,100),'white')
    exif=image.getexif();exif[270]='private metadata';exif[274]=6
    image.save(stream,'JPEG',exif=exif)
    prepared=prepare_image(stream.getvalue(),'image/jpeg',settings)
    with Image.open(io.BytesIO(prepared.data)) as decoded:
        assert decoded.size==(100,140)
        assert not decoded.getexif()
    webp=io.BytesIO();image.save(webp,'WEBP')
    assert prepare_image(webp.getvalue(),'image/webp',settings).mime=='image/jpeg'


def test_animation_rejected(settings):
    stream=io.BytesIO()
    Image.new('RGB',(20,20),'red').save(stream,'WEBP',save_all=True,
        append_images=[Image.new('RGB',(20,20),'blue')],duration=100,loop=0)
    with pytest.raises(InvalidImage):
        prepare_image(stream.getvalue(),'image/webp',settings)


def test_credentials_not_sent_over_plain_http():
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        Settings(_env_file=None, yandex_ai_endpoint='http://example.com')
