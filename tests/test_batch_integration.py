import asyncio
import io
import json
import zipfile
from xml.sax.saxutils import escape

import httpx
from app.config import Settings
from app.contracts import MediaAnalysis
from app.main import create_app


def docx(text, rows=()):
    body = '<w:p><w:r><w:t>' + escape(text) + '</w:t></w:r></w:p>'
    if rows:
        body += '<w:tbl>' + ''.join('<w:tr>' + ''.join('<w:tc><w:p><w:r><w:t>' + escape(str(c)) + '</w:t></w:r></w:p></w:tc>' for c in row) + '</w:tr>' for row in rows) + '</w:tbl>'
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as archive:
        archive.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' + body + '</w:body></w:document>')
    return stream.getvalue()


def test_uploaded_documents_bindings_checks_exports_and_restart(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, batch_runtime=tmp_path/'runtime', log_file=tmp_path/'service.log', asr_enabled=False)
    app = create_app(settings)
    calls=[]
    async def media(batch_id, file, request_id):
        calls.append(file.file_id)
        return MediaAnalysis(file_id=file.file_id, relative_path=file.relative_path, status='success', duration_seconds=69.64,
            transcript='Полный текст без сокращения.', transcription={'status':'success','text':'Полный текст без сокращения.'})
    async def run():
        async with app.router.lifespan_context(app):
            monkeypatch.setattr(app.state.batch_runner, 'process', media)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                assert (await client.post('/api/batches',json={'period':'0000-01'})).status_code==422
                batch_id=(await client.post('/api/batches',json={'period':'2026-04','complete_set':True})).json()['batch_id']
                async def upload(path, category, content):
                    response=await client.post(f'/api/batches/{batch_id}/files',params={'path':path,'category':category},content=content)
                    assert response.status_code==201, response.text
                    return response.json()['file_id']
                project_id=await upload('project.docx','project',docx('Описание проекта. Информационные сюжеты: не менее 70 секунд.'))
                certificate_id=await upload('one/certificate.docx','materials',docx('Справка за апрель 2026',[
                    ['№','Тема','Формат','Хронометраж','Дата','Время'],
                    ['1','Новости района','Информационный сюжет','1.10','01.04.2026','09:00']]))
                file_id=await upload('one/01.mp4','materials',b'video')
                assert (await client.post(f'/api/batches/{batch_id}/start')).status_code==202
                await app.state.batch_runner.tasks[batch_id]
                first=(await client.get(f'/api/batches/{batch_id}')).json()
                assert first['batch']['execution_status']=='completed',first
                assert {d['document_id'] for d in first['documents']}=={project_id,certificate_id}
                assert first['project'] is not None,first
                assert len(first['certificates'][0]['rows'])==1
                row_id=first['certificates'][0]['rows'][0]['row_id']
                assert not first['matches'][0]['confirmed']
                assert first['matches'][0]['candidates'][0]['row_id']==row_id
                assert not any(c['check_id']=='duration_minimum' for c in first['checks'])
                invalid=await client.post(f'/api/batches/{batch_id}/matches',json={'file_id':file_id,'row_id':'missing'})
                assert invalid.status_code==422
                confirmed=await client.post(f'/api/batches/{batch_id}/matches',json={'file_id':file_id,'row_id':row_id})
                assert confirmed.status_code==200
                await app.state.batch_runner.tasks[batch_id]
                result=(await client.get(f'/api/batches/{batch_id}/result.json')).json()
                assert result['matches'][0]['confirmed']
                duration=next(c for c in result['checks'] if c['check_id']=='duration_minimum')
                assert duration['status']=='failed',result
                assert duration['observed']['value']==69.64
                assert duration['evidence_refs']
                assert result['verdict']=='failed'
                assert (await client.get(f'/api/batches/{batch_id}/report.pdf')).content.startswith(b'%PDF')
                # Removing a binding also removes its old conclusions after rechecking.
                await client.post(f'/api/batches/{batch_id}/matches',json={'file_id':file_id,'row_id':None})
                await app.state.batch_runner.tasks[batch_id]
                unbound=(await client.get(f'/api/batches/{batch_id}')).json()
                assert not unbound['matches'][0]['confirmed']
                assert not any(c['check_id']=='duration_minimum' for c in unbound['checks'])
                return batch_id
    batch_id=asyncio.run(run())
    assert len(calls)==1
    from app.batches.service import BatchStore
    store=BatchStore(settings.batch_runtime)
    saved=store.result(store.get(batch_id))
    assert saved.media[0].transcript=='Полный текст без сокращения.'
    assert len(saved.certificates[0].rows)==1


def test_old_registry_and_media_are_migrated_without_data_loss(tmp_path):
    import sqlite3
    from app.batches.service import BatchStore
    store=BatchStore(tmp_path)
    legacy={'batch_id':'old','period':'2026-04','state':'running','complete_set':False,'files':[
        {'file_id':'f','relative_path':'01.mp4','category':'materials','kind':'video','size':17,'status':'running'}]}
    with sqlite3.connect(store.db) as db:
        db.execute('INSERT INTO batches VALUES (?,?)',('old',json.dumps(legacy)))
    path=store.media_path('old','f');path.parent.mkdir(parents=True)
    path.write_text(json.dumps({'file_id':'f','relative_path':'01.mp4','status':'completed','segments':[],
        'transcription':{'status':'success','text':'Original full text'}}),encoding='utf-8')
    recovered=BatchStore(tmp_path)
    batch=recovered.get('old')
    assert (batch.execution_status,batch.year,batch.month)==('interrupted',2026,4)
    assert batch.files[0].execution_status=='queued'
    assert batch.files[0].size_bytes==17
    assert recovered.media('old','f').transcript=='Original full text'


def test_broken_document_is_a_processing_error_and_remains_retryable(tmp_path):
    app=create_app(Settings(_env_file=None,batch_runtime=tmp_path/'runtime',log_file=tmp_path/'log'))
    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                batch_id=(await client.post('/api/batches',json={'period':'2026-04'})).json()['batch_id']
                await client.post(f'/api/batches/{batch_id}/files',params={'path':'broken.docx','category':'project'},content=b'broken')
                await client.post(f'/api/batches/{batch_id}/start')
                await app.state.batch_runner.tasks[batch_id]
                result=(await client.get(f'/api/batches/{batch_id}')).json()
                assert result['batch']['execution_status']=='partial'
                assert result['batch']['files'][0]['execution_status']=='failed'
                assert result['verdict']=='error'
                assert any(c['check_id']=='processing_error' and c['status']=='error' for c in result['checks'])
                assert (await client.post(f'/api/batches/{batch_id}/retry')).status_code==202
                await app.state.batch_runner.tasks[batch_id]
    asyncio.run(run())
