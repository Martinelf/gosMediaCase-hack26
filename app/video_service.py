import asyncio
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from .config import Settings
from .logging_config import logger
from .providers import CallBudget, Provider, ProviderError
from .quality import russian_prose
from .transcription import transcribe_video
from .video_media import load_frame, prepare_video, timecode
from .video_models import VideoJobStatus, VideoResult, VideoSegment, VideoTranscript


TERMINAL = {'completed', 'partial', 'failed', 'cancelled'}


def result_files(job_id: str) -> dict[str, str]:
    """Два независимых результата — описание по интервалам и транскрипт речи."""
    base = f'/api/videos/{job_id}'
    return {'description_md': f'{base}/description?format=md',
            'description_json': f'{base}/description?format=json',
            'transcript_txt': f'{base}/transcript?format=txt',
            'transcript_json': f'{base}/transcript?format=json'}


def transcript_warnings(transcript: VideoTranscript) -> list[str]:
    if transcript.status == 'success':
        return ['Речь расшифрована отдельным файлом: описание интервалов составлено только по кадрам.']
    if transcript.status == 'empty':
        return ['Речь в аудио не распознана: транскрипт пуст, описание видеоряда это не затрагивает.']
    if transcript.status == 'disabled':
        return ['Расшифровка речи отключена (ASR_ENABLED=false).']
    if transcript.status == 'no_audio':
        return ['В видео нет аудиодорожки: транскрипт недоступен.']
    return ['Транскрипт недоступен: ' + (transcript.warnings[0] if transcript.warnings else 'сбой распознавания речи.')]



@dataclass
class VideoJob:
    owner: str
    request_id: str
    directory: tempfile.TemporaryDirectory
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    status: str = 'queued'
    created: float = field(default_factory=time.monotonic)
    finished: float | None = None
    completed: int = 0
    total: int = 0
    result: VideoResult | None = None
    error: dict | None = None
    task: asyncio.Task | None = None
    cached_segments: dict = field(default_factory=dict)
    cached_transcript: VideoTranscript | None = None
    checkpoint: object = None

    def snapshot(self):
        return VideoJobStatus(job_id=self.id, request_id=self.request_id, status=self.status,
            completed_segments=self.completed, total_segments=self.total,
            elapsed_seconds=round((self.finished or time.monotonic()) - self.created, 2),
            result=self.result, error=self.error)


class VideoJobs:
    def __init__(self, settings: Settings, provider: Provider, client: httpx.AsyncClient | None = None):
        self.settings, self.provider, self.client = settings, provider, client
        self.jobs: dict[str, VideoJob] = {}
        self.slots = asyncio.Semaphore(settings.video_max_concurrency)
        self.janitor = asyncio.create_task(self._cleanup_loop())

    def prune(self):
        now = time.monotonic()
        for key, job in list(self.jobs.items()):
            if job.finished is not None and now - job.finished >= self.settings.video_job_ttl_seconds:
                self.jobs.pop(key, None)

    async def _cleanup_loop(self):
        while True:
            await asyncio.sleep(30)
            self.prune()

    def reserve(self, owner, request_id):
        self.prune()
        if len(self.jobs) >= self.settings.video_max_jobs:
            raise ProviderError('video_jobs_full', 'Очередь видео заполнена. Повторите позже.', 503)
        job = VideoJob(owner, request_id, tempfile.TemporaryDirectory(prefix='visual-video-'))
        self.jobs[job.id] = job
        return job

    async def discard(self, job):
        self.jobs.pop(job.id, None)
        await asyncio.to_thread(job.directory.cleanup)

    def start(self, job):
        job.task = asyncio.create_task(self._run(job))

    def get(self, job_id, owner):
        self.prune()
        job = self.jobs.get(job_id)
        return job if job and job.owner == owner else None

    async def cancel(self, job):
        if job.task and not job.task.done():
            job.task.cancel()
            await asyncio.gather(job.task, return_exceptions=True)
        if job.status not in TERMINAL:
            job.status = 'cancelled'
            job.finished = time.monotonic()
            job.error = {'code': 'video_cancelled', 'message': 'Обработка видео остановлена.'}
            await asyncio.to_thread(job.directory.cleanup)
        return job.snapshot()

    async def close(self):
        self.janitor.cancel()
        tasks = [j.task for j in self.jobs.values() if j.task and not j.task.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(self.janitor, *tasks, return_exceptions=True)
        for job in self.jobs.values():
            await asyncio.to_thread(job.directory.cleanup)
        self.jobs.clear()

    async def _run(self, job):
        budget = CallBudget(self.settings.max_provider_calls)
        try:
            async with asyncio.timeout(self.settings.request_timeout_seconds):
                await asyncio.wait_for(self.slots.acquire(), self.settings.max_queue_wait_seconds)
                try:
                    job.status = 'preparing'
                    directory = Path(job.directory.name)
                    info, cuts, intervals = await prepare_video(directory / 'input.bin', directory, self.settings)
                    job.total = len(intervals)
                    job.status = 'analyzing'
                    limiter = asyncio.Semaphore(self.settings.video_parallelism)

                    async def describe(index, interval):
                        async with limiter:
                            started = time.monotonic()
                            key = (round(interval.start, 4), round(interval.end, 4))
                            cached = job.cached_segments.get(key)
                            if cached and cached.status == 'success':
                                job.completed += 1
                                return cached
                            frames = [(f.time, await asyncio.to_thread(load_frame, f)) for f in interval.frames]
                            status, raw, warning = 'success', '', ''
                            try:
                                answer = await self.provider.describe_video(frames, interval.start, interval.end, budget)
                                text, raw = answer.description, answer._raw_response
                                if not russian_prose(text):
                                    status, warning = 'raw', 'Модель вернула описание на некорректном языке; текст показан как получен.'
                            except ProviderError as exc:
                                raw, warning = exc.raw_response, exc.message
                                status = 'raw' if raw else 'error'
                                text = raw or 'Описание интервала недоступно: ' + exc.message
                            job.completed += 1
                            logger.info('video.segment_completed', extra={'fields': {
                                'job_id': job.id, 'segment_index': index, 'start_seconds': interval.start, 'end_seconds': interval.end,
                                'frame_count': len(frames), 'result_status': status,
                                'duration_ms': int((time.monotonic()-started)*1000)}})
                            segment = VideoSegment(start_seconds=round(interval.start, 4), end_seconds=round(interval.end, 4),
                                start=timecode(interval.start), end=timecode(interval.end), description=text,
                                status=status, frame_times=[t for t, _ in frames], raw_response=raw, warning=warning)
                            if job.checkpoint:
                                job.checkpoint('segment', segment, info.duration)
                            return segment

                    # Расшифровка речи идёт параллельно с платными запросами по кадрам.
                    async def transcript_work():
                        if job.cached_transcript and job.cached_transcript.status in ('success', 'empty', 'no_audio'):
                            return job.cached_transcript
                        transcript = await transcribe_video(directory / 'input.bin', info, directory, self.settings, self.client)
                        if job.checkpoint:
                            job.checkpoint('transcript', transcript, info.duration)
                        return transcript
                    transcript_task = asyncio.create_task(transcript_work())
                    tasks = [asyncio.create_task(describe(i, interval)) for i, interval in enumerate(intervals)]
                    try:
                        segments = await asyncio.gather(*tasks)
                    except BaseException:
                        for task in tasks:
                            task.cancel()
                        transcript_task.cancel()
                        await asyncio.gather(*tasks, transcript_task, return_exceptions=True)
                        raise
                    transcription = await transcript_task
                    partial = any(x.status != 'success' for x in segments) or transcription.status == 'error'
                    job.result = VideoResult(status='partial' if partial else 'success', duration_seconds=info.duration,
                        segments=segments, description='\n\n'.join(f'**{s.start}–{s.end}:** {s.description}' for s in segments),
                        transcription=transcription, files=result_files(job.id),
                        sampled_frames=sum(len(x.frames) for x in intervals), scene_changes=len(cuts),
                        provider_calls=budget.used, usage=budget.summary(),
                        processing_time_ms=int((time.monotonic()-job.created)*1000), warnings=[
                            *transcript_warnings(transcription),
                            'Описание составлено по выбранным кадрам; короткие действия между ними могут быть пропущены.'])
                    job.status = 'partial' if partial else 'completed'
                finally:
                    self.slots.release()
        except asyncio.CancelledError:
            job.status = 'cancelled'
            job.error = {'code': 'video_cancelled', 'message': 'Обработка видео остановлена.'}
            raise
        except TimeoutError:
            job.status = 'failed'
            job.error = {'code': 'video_timeout', 'message': 'Превышено время обработки или ожидания видео.'}
            logger.warning('video.timeout')
        except ProviderError as exc:
            job.status = 'failed'
            job.error = {'code': exc.code, 'message': exc.message, 'details': exc.details}
            logger.error('video.failed', extra={'fields': {'error_code': exc.code, 'details': exc.details}})
        except Exception:
            job.status = 'failed'
            job.error = {'code': 'video_internal_error', 'message': 'Не удалось обработать видео. Подробности в серверном логе.'}
            logger.exception('video.internal_error')
        finally:
            job.finished = time.monotonic()
            await asyncio.to_thread(job.directory.cleanup)
            logger.info('yandex.usage_summary', extra={'fields': {**budget.summary(), 'media': 'video', 'job_id': job.id}})
            logger.info('video.completed', extra={'fields': {'job_id': job.id, 'status': job.status,
                'completed_segments': job.completed, 'total_segments': job.total,
                'transcription_status': job.result.transcription.status if job.result else '',
                'duration_ms': int((job.finished-job.created)*1000)}})
