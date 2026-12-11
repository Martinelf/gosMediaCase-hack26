import asyncio
import io
import time
import zipfile

import httpx
import pytest
from PIL import Image

import app.folder_checks as fc
from app.folder_checks import Decision, RemapSuggestion, RemapSummary, conclude, make_thumbnail, pick_evenly
from app.images import PreparedImage
from app.main import create_app
from app.video_media import Frame, Interval, VideoInfo
from app.video_models import ClipDescription, VideoTranscript


def jpeg_bytes():
    buffer = io.BytesIO()
    Image.new('RGB', (1280, 720), (190, 40, 50)).save(buffer, 'JPEG')
    return buffer.getvalue()


class Recorder:
    """Collects (name, start, end) spans to prove that work overlapped."""
    def __init__(self):
        self.spans = []
        self.active = 0
        self.peak = 0

    async def span(self, name, delay):
        started = time.monotonic()
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            await asyncio.sleep(delay)
        finally:
            self.active -= 1
            self.spans.append((name, started, time.monotonic()))

    def overlap(self, first, second):
        a = [s for s in self.spans if s[0] == first]
        b = [s for s in self.spans if s[0] == second]
        return any(x[1] < y[2] and y[1] < x[2] for x in a for y in b)


@pytest.fixture
def env(settings, monkeypatch, tmp_path):
    recorder = Recorder()
    config = {'delay': 0.15, 'intervals': 3}

    class Provider:
        async def describe_video(self, frames, start, end, budget):
            await recorder.span('vision', config['delay'])
            return ClipDescription(description='В кадре обсуждение темы.')

        async def response(self, model, instructions, content, schema, budget, **kwargs):
            return Decision(status='match', reason='Тема подтверждена.',
                            evidence=['[00:05] в кадре зал заседаний', '[00:20] «обсуждаем туризм в Сибири»'])

    async def fake_probe(path, _settings):
        return VideoInfo(duration=200.0 if path.stat().st_size >= 10 else 40.0, width=1280, height=720,
                         stream_index=0, has_audio=True)

    async def fake_prepare(path, directory, _settings):
        await recorder.span(f'frames:{path.stat().st_size}', config['delay'])
        info = await fake_probe(path, _settings)
        frames = [Frame(time=float(i * 5), path=tmp_path / f'{i}.jpg') for i in range(config['intervals'])]
        return info, frames, [Interval(start=f.time, end=f.time + 5, frames=[f]) for f in frames]

    async def fake_transcribe(path, info, directory, _settings, client):
        await recorder.span(f'asr:{path.stat().st_size}', config['delay'])
        return VideoTranscript(status='success', text='Обсуждение туризма в Сибири.', timeline='[00:00–00:29] Обсуждение туризма.')

    monkeypatch.setattr(fc, 'probe', fake_probe)
    monkeypatch.setattr(fc, 'prepare_video', fake_prepare)
    monkeypatch.setattr(fc, 'transcribe_video', fake_transcribe)
    monkeypatch.setattr(fc, 'load_frame', lambda f: PreparedImage(data=jpeg_bytes(), mime='image/jpeg', width=1280, height=720))
    return {'settings': settings, 'provider': Provider(), 'recorder': recorder, 'config': config}


async def run_check(env, after=None, media='both'):
    app = create_app(env['settings'], env['provider'])
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            job_id = (await client.post('/api/folder-checks', json={'media': media, 'models': 'yandex'})).json()['id']
            await client.post(f'/api/folder-checks/{job_id}/prepare')
            await client.post(f'/api/folder-checks/{job_id}/files?name=01.mp4', content=b'0123456789')
            await client.post(f'/api/folder-checks/{job_id}/files?name=02.mp4', content=b'01234')
            assert (await client.post(f'/api/folder-checks/{job_id}/start', json=[])).status_code == 202
            for _ in range(200):
                state = (await client.get(f'/api/folder-checks/{job_id}')).json()
                if state['status'] != 'running':
                    break
                await asyncio.sleep(0.05)
            if after:
                await after(client, job_id, state)
            return state


def test_frames_speech_files_and_intervals_run_in_parallel(env):
    state = asyncio.run(run_check(env))
    recorder = env['recorder']
    assert state['status'] == 'completed'
    # Frame extraction and speech recognition of one file overlap.
    assert recorder.overlap('frames:10', 'asr:10')
    # Two files are processed together.
    assert recorder.overlap('frames:10', 'frames:5')
    # Intervals of the vision model are described concurrently.
    assert recorder.peak >= 4
    vision = [s for s in recorder.spans if s[0] == 'vision']
    assert any(a is not b and a[1] < b[2] and b[1] < a[2] for a in vision for b in vision)


def test_results_carry_evidence_progress_thumbnails_and_reports(env):
    captured = {}

    async def after(client, job_id, state):
        thumb = state['rows'][0]['thumbnails'][0]
        image = await client.get(thumb['url'])
        captured['image'] = (image.status_code, image.headers['content-type'])
        captured['missing'] = (await client.get(f'/api/folder-checks/{job_id}/thumbs/1/99')).status_code
        pdf = await client.get(f'/api/folder-checks/{job_id}/report.pdf')
        captured['pdf'] = (pdf.status_code, pdf.content[:5])
        xlsx = await client.get(f'/api/folder-checks/{job_id}/report.xlsx')
        captured['xlsx'] = (xlsx.status_code, xlsx.content)
        captured['json'] = (await client.get(f'/api/folder-checks/{job_id}/result.json')).status_code

    state = asyncio.run(run_check(env, after))
    row = state['rows'][0]
    assert row['status'] == 'green' and row['state'] == 'done' and row['progress'] == 1.0
    assert row['headline'] and row['agreement'] is None
    assert row['models']['yandex']['evidence'][0].startswith('[00:05]')
    assert 1 <= len(row['thumbnails']) <= 6
    assert state['summary'] == {'green': 1, 'yellow': 1, 'red': 0}  # 02.mp4 is shorter than 02:47
    assert state['progress'] == {'stage': 'done', 'current': 1000, 'total': 1000}
    assert captured['image'] == (200, 'image/jpeg')
    assert captured['missing'] == 404
    assert captured['pdf'] == (200, b'%PDF-')
    assert captured['json'] == 200
    status, data = captured['xlsx']
    assert status == 200 and zipfile.ZipFile(io.BytesIO(data)).testzip() is None
    from openpyxl import load_workbook
    book = load_workbook(io.BytesIO(data))
    assert book.sheetnames == ['Сводка', 'Сюжеты', 'Доказательства']
    assert book['Сюжеты'].max_row == 3
    assert any('[00:05]' in str(c.value) for r in book['Доказательства'].iter_rows() for c in r)


def test_reports_wait_for_finished_check(env):
    async def run():
        app = create_app(env['settings'], env['provider'])
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                job_id = (await client.post('/api/folder-checks', json={})).json()['id']
                assert (await client.get(f'/api/folder-checks/{job_id}/report.pdf')).status_code == 409
                assert (await client.get(f'/api/folder-checks/{job_id}/report.xlsx')).status_code == 409
    asyncio.run(run())


def test_services_report_readiness(env):
    env['settings'].asr_enabled = False

    async def run():
        app = create_app(env['settings'], env['provider'])
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                response = await client.get('/api/folder-checks/services')
                return {s['id']: s for s in response.json()['services']}
    services = asyncio.run(run())
    assert set(services) == {'asr', 'yandex', 'sber'}
    assert services['asr']['status'] == 'off'
    assert services['yandex']['status'] == 'ok'
    assert services['sber']['status'] == 'error'


def test_cancel_stops_a_running_check(env):
    env['config']['delay'] = 5

    async def run():
        app = create_app(env['settings'], env['provider'])
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
                job_id = (await client.post('/api/folder-checks', json={'media': 'both'})).json()['id']
                await client.post(f'/api/folder-checks/{job_id}/prepare')
                await client.post(f'/api/folder-checks/{job_id}/files?name=01.mp4', content=b'0123456789')
                await client.post(f'/api/folder-checks/{job_id}/start', json=[])
                await asyncio.sleep(0.2)
                started = time.monotonic()
                cancelled = (await client.post(f'/api/folder-checks/{job_id}/cancel')).json()
                await asyncio.sleep(0.1)
                final = (await client.get(f'/api/folder-checks/{job_id}')).json()
                return cancelled['status'], final['status'], time.monotonic() - started
    first, final, elapsed = asyncio.run(run())
    assert first == 'cancelled' and final == 'cancelled' and elapsed < 2


def test_decision_accepts_loose_evidence_shapes():
    assert Decision(status='match', reason='ok', evidence='[00:01] кадр').evidence == ['[00:01] кадр']
    assert Decision(status='match', reason='ok', evidence=None).evidence == []
    parsed = Decision(status='match', reason='ok', evidence=[{'time': '00:01', 'text': 'кадр'}, 'строка'])
    assert parsed.evidence[1] == 'строка' and '00:01' in parsed.evidence[0]
    assert Decision(status='match', reason='ok').evidence == []


def test_conclusion_shows_disagreement_between_models():
    row = {'models': {'yandex': {'status': 'match'}, 'sber': {'status': 'mismatch'}},
           'actual_seconds': 100, 'source_warnings': []}
    conclude(row, short=False, expected=90)
    assert row['agreement'] == 'disagree' and row['status'] == 'yellow'
    assert 'расходятся' in row['headline']

    both_bad = {'models': {'yandex': {'status': 'mismatch'}, 'sber': {'status': 'mismatch'}},
                'actual_seconds': 100, 'source_warnings': []}
    conclude(both_bad, short=False, expected=90)
    assert both_bad['agreement'] == 'agree' and both_bad['status'] == 'red'

    fine = {'models': {'yandex': {'status': 'match'}, 'sber': {'status': 'match'}},
            'actual_seconds': 200, 'source_warnings': []}
    conclude(fine, short=False, expected=90)  # longer than the certificate is fine
    assert fine['status'] == 'green'


def test_thumbnail_helpers():
    data = make_thumbnail(jpeg_bytes())
    image = Image.open(io.BytesIO(data))
    assert max(image.size) <= fc.THUMBNAIL_SIZE
    assert make_thumbnail(b'not an image') is None
    assert pick_evenly(list(range(3)), 6) == [0, 1, 2]
    picked = pick_evenly(list(range(100)), 6)
    assert len(picked) == 6 and picked[0] == 0 and picked[-1] == 99


def test_cross_match_detects_swapped_files_and_persists_to_sqlite(env, tmp_path):
    class SwappedProvider:
        async def describe_video(self, frames, start, end, budget):
            return ClipDescription(description='Описание фрагмента.')

        async def response(self, model, instructions, content, schema, budget, **kwargs):
            if schema is RemapSummary:
                return RemapSummary(suggestions=[
                    RemapSuggestion(file='01.mp4', current_number=1, suggested_number=2,
                                    actual_topic='Неделя космоса', reason='Тема и хронометраж 167с совпадают со строкой 2.'),
                    RemapSuggestion(file='02.mp4', current_number=2, suggested_number=1,
                                    actual_topic='Туризм в Сибири', reason='Тема и хронометраж 184с совпадают со строкой 1.'),
                ])
            return Decision(status='mismatch', reason='Тема не соответствует строке.', evidence=['[00:10] другой сюжет'])

    env['provider'] = SwappedProvider()
    state = asyncio.run(run_check(env))
    assert len(state['remap_suggestions']) == 2
    assert state['rows'][0]['suggested_match']['suggested_number'] == 2
    assert state['rows'][1]['suggested_match']['suggested_number'] == 1

    import sqlite3
    db = tmp_path / 'runtime' / 'folder-checks' / 'checks.sqlite3'
    assert db.exists()
    with sqlite3.connect(db) as conn:
        row = conn.execute('SELECT verdict, remap_json FROM folder_checks WHERE job_id = ?', (state['id'],)).fetchone()
        assert row is not None and row[0] == 'red' and '01.mp4' in row[1]
        files = conn.execute('SELECT COUNT(*) FROM folder_file_results WHERE job_id = ?', (state['id'],)).fetchone()[0]
        assert files == 2
