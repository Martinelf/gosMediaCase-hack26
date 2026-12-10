import asyncio
import json
from pathlib import Path
import httpx
from app.main import create_app
from app.config import Settings
from app.batches.service import BatchStore


def test_batch_upload_persistence_and_partial_exports(tmp_path):
    settings = Settings(_env_file=None, batch_runtime=tmp_path/'runtime', log_file=tmp_path/'service.log', asr_enabled=False)
    app = create_app(settings)
    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                created = await client.post('/api/batches', json={'period':'2026-09'})
                assert created.status_code == 201
                id = created.json()['batch_id']
                async def upload(path, data):
                    return await client.post(f'/api/batches/{id}/files', params={'path':path,'category':'materials'}, content=data)
                a = await upload('one/01.mp4', b'first')
                b = await upload('two/01.mp4', b'second')
                c = await upload('three/copy.mp4', b'first')
                d = await upload('unknown.xyz', b'unknown')
                temp = await upload('~$temp.docx', b'temp')
                assert [x.status_code for x in (a,b,c,d,temp)] == [201]*5
                assert a.json()['file_id'] != b.json()['file_id']
                assert c.json()['duplicate_of'] == a.json()['file_id']
                assert d.json()['disposition'] == 'unsupported' and temp.json()['disposition'] == 'ignored'
                assert (await upload('../escape.mp4', b'x')).status_code == 422
                response = await client.get(f'/api/batches/{id}/result.json')
                assert response.json()['verdict'] == 'not_run'
                assert response.json()['coverage']['materials_total'] == 2
                pdf = await client.get(f'/api/batches/{id}/report.pdf')
                assert pdf.status_code == 200 and pdf.content.startswith(b'%PDF')
                return id
    id = asyncio.run(run())
    assert len(BatchStore(tmp_path/'runtime').get(id).files) == 5


def test_interrupted_job_is_recoverable(tmp_path):
    from app.contracts import Batch, InputFile
    store = BatchStore(tmp_path)
    batch = Batch(batch_id='test', year=2026, month=1, execution_status='running', files=[InputFile(file_id='f',relative_path='a.mp4',category='materials',kind='video',execution_status='running')])
    store.save(batch)
    recovered = BatchStore(tmp_path).get('test')
    assert recovered.execution_status == 'interrupted'
    assert recovered.files[0].execution_status == 'queued'

def test_retry_reuses_successful_segments_and_transcript(tmp_path, monkeypatch):
    from PIL import Image
    from app.video_media import Frame, Interval, VideoInfo
    from app.video_models import ClipDescription, VideoTranscript
    from app.providers import ProviderError
    image = tmp_path/'frame.jpg'
    Image.new('RGB',(16,16)).save(image)
    frames = [Frame(1,image)]
    async def prepare(*args):
        return VideoInfo(20,16,16,0,has_audio=True), [], [Interval(0,10,frames), Interval(10,20,frames)]
    monkeypatch.setattr('app.video_service.prepare_video', prepare)
    speech_calls = []
    async def speech(*args):
        speech_calls.append(1)
        return VideoTranscript(status='success', text='Complete transcript')
    monkeypatch.setattr('app.video_service.transcribe_video', speech)
    class Provider:
        def __init__(self): self.calls = []
        async def describe_video(self, frames, start, end, budget):
            self.calls.append(start)
            if start == 10 and self.calls.count(10) == 1:
                raise ProviderError('temporary', 'Temporary failure')
            return ClipDescription(description='На экране показан сюжет.')
    provider = Provider()
    settings = Settings(_env_file=None, batch_runtime=tmp_path/'runtime',log_file=tmp_path/'service.log')
    app = create_app(settings, provider)
    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                id = (await client.post('/api/batches',json={'period':'2026-01'})).json()['batch_id']
                await client.post(f'/api/batches/{id}/files',params={'path':'one.mp4','category':'materials'},content=b'video')
                await client.post(f'/api/batches/{id}/start')
                await app.state.batch_runner.tasks[id]
                first = (await client.get(f'/api/batches/{id}')).json()
                assert first['batch']['execution_status'] == 'partial'
                assert (await client.post(f'/api/batches/{id}/retry')).status_code == 202
                await app.state.batch_runner.tasks[id]
                second = (await client.get(f'/api/batches/{id}')).json()
                assert second['batch']['execution_status'] == 'completed'
                assert second['media'][0]['transcription']['text'] == 'Complete transcript'
    asyncio.run(run())
    assert provider.calls.count(0) == 1 and provider.calls.count(10) == 2
    assert len(speech_calls) == 1


def test_audio_material_probed_and_transcribed_without_frames(tmp_path, monkeypatch):
    import io
    import wave
    import shutil
    import pytest
    from app.video_models import VideoTranscript
    if not shutil.which('ffprobe'):
        pytest.skip('ffprobe unavailable')
    data = io.BytesIO()
    with wave.open(data, 'wb') as audio:
        audio.setnchannels(1); audio.setsampwidth(2); audio.setframerate(16000)
        audio.writeframes(b'\x00\x00' * 16000)
    calls=[]
    async def speech(path, info, directory, settings, client):
        calls.append(info.duration)
        return VideoTranscript(status='success', text='Complete audio transcript')
    monkeypatch.setattr('app.batches.service.transcribe_video', speech)
    settings=Settings(_env_file=None, batch_runtime=tmp_path/'runtime',log_file=tmp_path/'service.log')
    app=create_app(settings)
    async def run():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                id=(await client.post('/api/batches',json={'period':'2026-03'})).json()['batch_id']
                file=(await client.post(f'/api/batches/{id}/files',params={'path':'audio.wav','category':'materials'},content=data.getvalue())).json()
                await client.post(f'/api/batches/{id}/start')
                await app.state.batch_runner.tasks[id]
                result=(await client.get(f'/api/batches/{id}')).json()
                assert result['media'][0]['status']=='success' and result['media'][0]['frame_segments']==[]
                transcript=await client.get(f"/api/batches/{id}/files/{file['file_id']}/transcript")
                assert transcript.text=='Complete audio transcript'
    asyncio.run(run())
    assert calls == [1.0]
