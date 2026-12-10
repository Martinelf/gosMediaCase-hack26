"""Sber OCR transport tests; no real API calls or credentials."""
import io
import json
from pathlib import Path
import httpx
import pytest
from PIL import Image
from app.documents.sber_ocr import SberPageOCR
from app.documents.ocr import OcrError


def test_sber_ocr_cache_and_remote_cleanup(tmp_path,monkeypatch):
    import app.documents.sber_ocr as module
    image=io.BytesIO();Image.new('RGB',(20,20)).save(image,format='PNG')
    monkeypatch.setattr(module,'render_pdf_page',lambda *args,**kwargs:image.getvalue())
    calls=[]
    def handler(request):
        calls.append(request.url.path)
        if request.url.path.endswith('oauth'):return httpx.Response(200,json={'access_token':'secret-token'})
        if request.url.path.endswith('/files'):return httpx.Response(200,json={'id':'page-id'})
        if request.url.path.endswith('/delete'):return httpx.Response(200,json={})
        assert request.url.path.endswith('/chat/completions')
        payload=json.loads(request.content)
        assert payload['model']=='GigaChat-2-Max'
        assert payload['messages'][1]['attachments']==['page-id']
        return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{'content':json.dumps({
            'text':'Справка','tables':[{'rows':[['№','Тема'],['1','Текст']]}],'uncertainties':[]})}}]})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        provider=SberPageOCR(auth_key='secret-key',client=client)
        first=provider.recognize_pdf_page('scan.pdf',1,cache_dir=tmp_path)
        second=provider.recognize_pdf_page('scan.pdf',1,cache_dir=tmp_path)
    assert first['provider']=='sber'
    assert second['cached']
    assert calls.count('/v1/chat/completions')==1
    assert calls[-1].endswith('/delete')
    assert 'secret-key' not in str(first)
    assert 'secret-token' not in str(first)
    assert not first['coordinates_available']


def test_sber_truncated_ocr_is_error_and_file_deleted(monkeypatch):
    import app.documents.sber_ocr as module
    monkeypatch.setattr(module,'render_pdf_page',lambda *args,**kwargs:b'image')
    calls=[]
    def handler(request):
        calls.append(request.url.path)
        if request.url.path.endswith('oauth'):return httpx.Response(200,json={'access_token':'token'})
        if request.url.path.endswith('/files'):return httpx.Response(200,json={'id':'page-id'})
        if request.url.path.endswith('/delete'):return httpx.Response(200,json={})
        return httpx.Response(200,json={'choices':[{'finish_reason':'length','message':{'content':'{'}}]})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        provider=SberPageOCR(auth_key='key',client=client)
        with pytest.raises(OcrError,match='не завершён'):
            provider.recognize_pdf_page('scan.pdf',1)
    assert calls[-1].endswith('/delete')


def test_sber_structured_output_is_validated(monkeypatch):
    import app.documents.sber_ocr as module
    monkeypatch.setattr(module,'render_pdf_page',lambda *args,**kwargs:b'image')
    def handler(request):
        if request.url.path.endswith('oauth'):return httpx.Response(200,json={'access_token':'token'})
        if request.url.path.endswith('/files'):return httpx.Response(200,json={'id':'page-id'})
        if request.url.path.endswith('/delete'):return httpx.Response(200,json={})
        payload=json.loads(request.content)
        assert payload['response_format']['type']=='json_schema'
        assert payload['response_format']['schema']['required']==['text','tables','uncertainties']
        return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{
            'content':json.dumps({'text':'Текст','tables':[],
                'uncertainties':['Дата не читается']})}}]})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result=SberPageOCR(auth_key='key',client=client).recognize_pdf_page('scan.pdf',1)
    assert result['text']=='Текст'
    assert result['uncertainties']==['Дата не читается']


def test_literal_line_separators_are_normalized():
    from app.documents.sber_ocr import OcrTable
    table=OcrTable(rows=[['01.04.2026\\nПовтор\\n02.04.2026']])
    assert table.rows[0][0].splitlines()==['01.04.2026','Повтор','02.04.2026']
