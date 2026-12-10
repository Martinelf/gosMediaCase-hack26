import asyncio
import io
import json
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest
from PIL import Image

from app.main import create_app
from app.providers import ProviderError, YandexProvider
from app.video_media import Frame, Interval, VideoInfo, plan_intervals, prepare_video, probe, sample_times
from app.video_models import ClipDescription, TranscriptSegment, VideoTranscript


@pytest.fixture(scope='module')
def real_clip(tmp_path_factory):
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('Native FFmpeg is not installed')
    path = tmp_path_factory.mktemp('video-fixture') / 'test.mp4'
    subprocess.run(['ffmpeg','-hide_banner','-v','error','-f','lavfi','-i',
        'testsrc2=size=160x90:rate=5:duration=15','-f','lavfi','-i','color=c=red:s=160x90:r=5:d=15',
        '-f','lavfi','-i','color=c=blue:s=160x90:r=5:d=15','-filter_complex',
        '[0:v][1:v][2:v]concat=n=3:v=1:a=0','-c:v','libx264','-pix_fmt','yuv420p','-y',str(path)],
        check=True, capture_output=True, timeout=30)
    return path


@pytest.fixture
def fake_preparation(monkeypatch, tmp_path):
    frames=[]
    for i, t in enumerate([.4,5,9.6]):
        path=tmp_path / f'{i}.jpg'
        Image.new('RGB',(64,48),(i*100,40,80)).save(path)
        frames.append(Frame(t,path))
    async def prepare(*args):
        return VideoInfo(10,64,48,0),[],[Interval(0,10,frames)]
    monkeypatch.setattr('app.video_service.prepare_video',prepare)
    monkeypatch.setattr('app.video_api.media_ready',lambda settings:True)
    return frames


def run_job(settings, provider, content=b'video bytes', **kwargs):
    async def run():
        app=create_app(settings,provider)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                response=await client.post('/api/videos',content=content,headers={'Content-Type':'video/mp4'})
                assert response.status_code==202, response.text
                job=app.state.video_jobs.jobs[response.json()['job_id']]
                directory=Path(job.directory.name)
                await job.task
                result=await client.get('/api/videos/'+job.id)
                return result.json(),not directory.exists()
    return asyncio.run(run())


def test_native_scene_detection_samples_long_shots_and_cleans_files(settings, real_clip, tmp_path):
    async def run():
        directory=tmp_path/'frames';directory.mkdir()
        return await prepare_video(real_clip,directory,settings)
    info,cuts,intervals=asyncio.run(run())
    assert info.duration==45
    assert any(abs(t-15)<.3 for t in cuts) and any(abs(t-30)<.3 for t in cuts)
    assert intervals[0].start==0 and intervals[-1].end==45
    assert all(a.end==b.start for a,b in zip(intervals,intervals[1:]))
    assert all(1<=len(x.frames)<=settings.video_frames_per_segment for x in intervals)
    assert any(4 < f.time < 11 for f in intervals[0].frames)
    assert all(f.path.exists() for interval in intervals for f in interval.frames)


def test_native_video_job_full_api_usage_and_cleanup(settings, real_clip):
    calls=[]
    def handler(request):
        payload=json.loads(request.content)
        assert request.url.path.endswith('/chat/completions')
        user=payload['messages'][1]['content']
        assert sum(item['type']=='image_url' for item in user)>=2
        assert 'Аудио не передано' in payload['messages'][0]['content']
        assert 'по лицу' in payload['messages'][0]['content']
        calls.append(payload)
        return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{
            'content':json.dumps({'description':'В кадре видны цветные объекты. Между снимками меняются их расположение и фон.'},ensure_ascii=False)}}],
            'usage':{'prompt_tokens':200,'completion_tokens':40,'total_tokens':240}})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as upstream:
            app=create_app(settings,YandexProvider(settings,upstream))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                    response=await client.post('/api/videos',content=real_clip.read_bytes(),headers={'Content-Type':'video/mp4'})
                    assert response.status_code==202
                    job=app.state.video_jobs.jobs[response.json()['job_id']]
                    directory=Path(job.directory.name)
                    await job.task
                    data=(await client.get('/api/videos/'+job.id)).json()
                    assert not directory.exists()
                    transcript=await client.get(data['result']['files']['transcript_txt'])
                    assert transcript.status_code==200 and 'нет аудиодорожки' in transcript.text
                    other=httpx.ASGITransport(app=app,client=('another-host',123))
                    async with httpx.AsyncClient(transport=other,base_url='http://test') as stranger:
                        assert (await stranger.get('/api/videos/'+job.id)).status_code==404
                    return data
    settings.vision_api='chat_completions'
    data=asyncio.run(run())
    assert data['status']=='completed', data
    result=data['result'];assert result['duration_seconds']==45
    assert result['segments'][0]['start']=='00:00' and result['segments'][-1]['end']=='00:45'
    assert result['provider_calls']==len(calls)==len(result['segments'])
    assert result['usage']['tokens']['total_tokens']==len(calls)*240
    assert result['description'].startswith('**00:00–')
    # У клипа нет аудиодорожки: транскрипт честно помечен, описание не затронуто.
    assert result['transcription']['status']=='no_audio'
    assert any('нет аудиодорожки' in warning for warning in result['warnings'])
    assert set(result['files'])=={'description_md','description_json','transcript_txt','transcript_json'}
    logs=[json.loads(line) for line in settings.log_file.read_text(encoding='utf-8').splitlines()]
    summaries=[r for r in logs if r['event']=='yandex.usage_summary' and r.get('media')=='video']
    assert summaries[-1]['provider_calls']==len(calls)
    assert summaries[-1]['request_id']==data['request_id']
    assert 'В кадре видны цветные объекты' not in settings.log_file.read_text(encoding='utf-8')


def test_transcript_success_is_reported_next_to_interval_description(settings,provider,fake_preparation,monkeypatch):
    async def describe(frames,start,end,budget):
        budget.consume()
        return ClipDescription(description='В кадре видны цветные объекты.')
    provider.describe_video=describe
    transcript=VideoTranscript(status='success',model='v3_e2e_ctc',device='cpu',
        segments=[TranscriptSegment(start_seconds=0,end_seconds=10,start='00:00',end='00:10',text='Тестовая речь.')],
        text='Тестовая речь.',timeline='[00:00–00:10] Тестовая речь.')
    async def fake(*args,**kwargs):
        return transcript.model_copy(deep=True)
    monkeypatch.setattr('app.video_service.transcribe_video',fake)
    data,cleaned=run_job(settings,provider)
    assert cleaned and data['status']=='completed'
    result=data['result']
    assert result['transcription']['segments'][0]['text']=='Тестовая речь.'
    assert result['transcription']['timeline']=='[00:00–00:10] Тестовая речь.'
    assert any('отдельным файлом' in warning for warning in result['warnings'])
    # Описание интервалов не смешивается с речью.
    assert 'Тестовая речь' not in result['description']


def test_transcript_failure_keeps_description_and_marks_partial(settings,provider,fake_preparation,monkeypatch):
    async def describe(frames,start,end,budget):
        budget.consume()
        return ClipDescription(description='В кадре видны цветные объекты.')
    provider.describe_video=describe
    async def broken(*args,**kwargs):
        return VideoTranscript(status='error',
            warnings=['Нет связи с сервисом распознавания речи (ai-service).'])
    monkeypatch.setattr('app.video_service.transcribe_video',broken)
    data,cleaned=run_job(settings,provider)
    assert cleaned and data['status']=='partial'
    result=data['result']
    assert result['transcription']['status']=='error'
    assert result['segments'][0]['status']=='success' and result['description'].startswith('**00:00')
    assert any('Транскрипт недоступен' in warning for warning in result['warnings'])


@pytest.mark.parametrize('code,raw,expected',[
    ('invalid_model_output','PRIVATE_VIDEO_TEXT <script>alert(1)</script>','raw'),
    ('provider_timeout','','error')])
def test_segment_failure_preserves_raw_or_marks_missing(settings,provider,fake_preparation,code,raw,expected):
    async def describe(frames,start,end,budget):
        budget.consume()
        exc=ProviderError(code,'Ошибка внешней модели.');exc.raw_response=raw;raise exc
    provider.describe_video=describe
    data,cleaned=run_job(settings,provider)
    assert cleaned and data['status']=='partial'
    segment=data['result']['segments'][0]
    assert segment['status']==expected
    assert segment['description']==raw if raw else 'Описание интервала недоступно' in segment['description']
    assert raw not in settings.log_file.read_text(encoding='utf-8') if raw else True


def test_video_cancel_stops_call_and_deletes_input(settings,provider,fake_preparation):
    entered=asyncio.Event()
    async def describe(frames,start,end,budget):
        budget.consume();entered.set();await asyncio.Event().wait()
    provider.describe_video=describe
    async def run():
        app=create_app(settings,provider)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                response=await client.post('/api/videos',content=b'data',headers={'Content-Type':'video/mp4'})
                job=app.state.video_jobs.jobs[response.json()['job_id']]
                directory=Path(job.directory.name)
                await asyncio.wait_for(entered.wait(),3)
                response=await client.delete('/api/videos/'+job.id)
                assert response.json()['status']=='cancelled'
                assert not directory.exists()
    asyncio.run(run())


@pytest.mark.parametrize('duration', [661, 720, 1800])
def test_video_up_to_thirty_minutes_is_accepted(settings, monkeypatch, duration):
    async def command(*args):
        return json.dumps({'streams': [{'index': 0, 'codec_type': 'video', 'width': 640,
            'height': 480, 'duration': str(duration), 'avg_frame_rate': '30/1'}],
            'format': {'duration': str(duration)}}), ''
    monkeypatch.setattr('app.video_media.command', command)
    assert asyncio.run(probe(Path('dummy'), settings)).duration == duration


@pytest.mark.parametrize('duration', [1800.1,1801,2000])
def test_over_thirty_minutes_is_rejected_before_model(settings,monkeypatch,duration):
    async def command(*args):
        return json.dumps({'streams':[{'index':0,'codec_type':'video','width':640,'height':480,
            'duration':str(duration),'avg_frame_rate':'30/1'}],'format':{'duration':str(duration)}}),''
    monkeypatch.setattr('app.video_media.command',command)
    with pytest.raises(ProviderError) as error:
        asyncio.run(probe(Path('dummy'),settings))
    assert error.value.code=='video_too_long'


def test_chunked_upload_size_and_invalid_type_cleanup(settings,provider,fake_preparation):
    settings.video_max_upload_mb=1
    async def chunks():
        for _ in range(19):yield b'x'*65536
    async def run():
        app=create_app(settings,provider)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                assert (await client.post('/api/videos',content=b'',headers={'Content-Type':'video/mp4'})).status_code==422
                assert (await client.post('/api/videos',content=b'data',headers={'Content-Type':'image/png'})).status_code==415
                response=await client.post('/api/videos',content=chunks(),headers={'Content-Type':'video/mp4'})
                assert response.status_code==413
                assert not app.state.video_jobs.jobs
                assert (await client.get('/api/videos/not-a-job')).status_code==404
    asyncio.run(run())


def test_no_cut_video_is_split_and_sampling_covers_entire_duration(settings):
    intervals=plan_intervals(600,[],20)
    assert len(intervals)==30 and intervals[0]==(0,20) and intervals[-1]==(580,600)
    for start,end in intervals:
        times=sample_times(start,end,[],settings)
        assert times[0]<start+1 and times[-1]>end-1
        assert max(b-a for a,b in zip(times,times[1:]))<=5
    assert len(sample_times(0,20,list(range(1,20)),settings))<=settings.video_frames_per_segment


def test_corrupt_video_has_honest_error_and_no_model_call(settings,provider):
    if not shutil.which('ffmpeg'):pytest.skip('Native FFmpeg not installed')
    data,cleaned=run_job(settings,provider,content=b'not a video')
    assert data['status']=='failed' and data['error']['code']=='video_decode_failed'
    assert provider.calls==[] and cleaned


def test_exact_ten_minute_file_is_accepted(settings,tmp_path):
    if not shutil.which('ffmpeg'):pytest.skip('Native FFmpeg not installed')
    path=tmp_path/'ten-minutes.mp4'
    subprocess.run(['ffmpeg','-hide_banner','-v','error','-f','lavfi','-i',
        'color=c=green:s=32x32:r=1:d=600','-c:v','libx264','-pix_fmt','yuv420p','-y',str(path)],
        check=True,capture_output=True,timeout=30)
    info=asyncio.run(probe(path,settings))
    assert info.duration==600


def test_video_job_expiry_and_missing_tools(settings,provider,monkeypatch):
    async def run():
        app=create_app(settings,provider)
        async with app.router.lifespan_context(app):
            manager=app.state.video_jobs
            job=manager.reserve('owner','request')
            directory=Path(job.directory.name)
            manager.start(job)
            # Cancellation before the worker gets scheduled must still remove its upload directory.
            snapshot=await manager.cancel(job)
            assert snapshot.status=='cancelled' and not directory.exists()
            job.finished-=settings.video_job_ttl_seconds+1
            assert manager.get(job.id,'owner') is None
            monkeypatch.setattr('app.video_api.media_ready',lambda settings:False)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                response=await client.post('/api/videos',content=b'data',headers={'Content-Type':'video/mp4'})
                assert response.status_code==503 and response.json()['error']['code']=='video_tools_missing'
    asyncio.run(run())


def test_video_endpoint_auth_and_cross_origin_guard(settings,provider,fake_preparation):
    settings.service_token='local-test-token'
    async def run():
        app=create_app(settings,provider)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                assert (await client.post('/api/videos',content=b'data')).status_code==401
                assert (await client.get('/api/videos/unknown',headers={'Authorization':'Bearer local-test-token',
                    'Origin':'https://another-site.example'})).status_code==403
                assert not app.state.video_jobs.jobs
                page=await client.get('/video')
                assert page.status_code==200 and 'folder.js' in page.text
                assert "media-src 'self' blob:" in page.headers['Content-Security-Policy']
    asyncio.run(run())


def test_dense_cuts_keep_regular_coverage(settings):
    times=sample_times(0,30,[i*.25 for i in range(1,32)],settings)
    assert len(times)<=8
    assert max(b-a for a,b in zip(times,times[1:]))<=5
