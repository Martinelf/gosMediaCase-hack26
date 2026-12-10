import shutil
from pathlib import Path
import wave
import io
import struct
import sys
from types import SimpleNamespace
import pytest
from ai_service.app.config import Settings
from ai_service.app.transcription.media import probe, GigaAMTranscriber, audio_windows
from ai_service.app.schemas.contract import AnalyzeRequest
from ai_service.app.service import AnalysisService


@pytest.mark.skipif(not shutil.which('ffmpeg') or not shutil.which('ffprobe'),reason='FFmpeg/FFprobe required')
def test_real_audio_io_and_cache_with_synthetic_model(tmp_path):
    path=tmp_path/'silent.wav'
    with wave.open(str(path),'wb') as audio:
        audio.setnchannels(1); audio.setsampwidth(2); audio.setframerate(16000)
        audio.writeframes(b'\x00\x00'*int(16000*1.25))
    settings=Settings(storage_root=tmp_path,cache_root=tmp_path/'cache',asr_enabled=False)
    info=probe(path,settings)
    assert info.duration_sec==1.25
    class Model:
        calls=0
        def transcribe(self,path):
            self.calls+=1
            with wave.open(path,'rb') as audio:
                assert audio.getframerate()==16000 and audio.getnchannels()==1
            return 'Синтетический текст'
    model=Model()
    transcriber=GigaAMTranscriber(settings); transcriber.model=model
    first,hit=transcriber.transcribe(path,info)
    assert not hit and first[0].end==1.25
    second,hit=transcriber.transcribe(path,info)
    assert hit and second==first and model.calls==1
    settings.asr_model='changed-model'
    transcriber.transcribe(path,info)
    assert model.calls==2
    # Actual IO but unavailable recognizer -> explicit error with measured duration.
    service=AnalysisService(settings)
    result=service.analyze(AnalyzeRequest(file_path='silent.wav',declared_type='news',declared_title='x',criteria={},min_duration_sec=70))
    assert result.status=='error' and result.duration_sec==1.25
    assert any(c.name=='duration' and c.status=='violation' for c in result.checks)


def wav_stream(pcm):
    stream = io.BytesIO()
    with wave.open(stream, 'wb') as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(pcm)
    stream.seek(0)
    return wave.open(stream, 'rb')


def test_pause_boundaries_preserve_every_sample_including_quiet_speech_and_tail():
    loud = struct.pack('<h', 10000)
    quiet = struct.pack('<h', 50)
    pcm = loud * (24 * 16000) + quiet * 16000 + loud * (42 * 16000 + 137)
    with wav_stream(pcm) as audio:
        windows = list(audio_windows(audio, 29))
    assert 24 < windows[1][0] / 16000 < 25
    assert b''.join(raw for _, raw in windows) == pcm
    assert all(0 < len(raw) <= 29 * 16000 * 2 for _, raw in windows)
    assert windows[-1][0] + len(windows[-1][1]) // 2 == len(pcm) // 2


def test_continuous_speech_covers_the_last_partial_window_without_deduplicating():
    pcm = struct.pack('<h', 12000) * (65 * 16000 + 3)
    with wav_stream(pcm) as audio:
        windows = list(audio_windows(audio, 29))
    assert [offset for offset, _ in windows] == [0, 29 * 16000, 58 * 16000]
    assert b''.join(raw for _, raw in windows) == pcm


@pytest.mark.parametrize('seconds', [0, -1, 30, float('nan'), float('inf')])
def test_invalid_window_is_rejected(seconds):
    from ai_service.app.utils.files import ProcessingError
    with wav_stream(b'\x00\x00' * 160) as audio, pytest.raises(ProcessingError):
        list(audio_windows(audio, seconds))


def test_model_load_failure_is_not_reported_as_a_loaded_model(monkeypatch, tmp_path):
    import ai_service.app.transcription.media as media
    def fail(*args, **kwargs):
        raise RuntimeError('DefaultCPUAllocator: not enough memory')
    monkeypatch.setitem(sys.modules, 'gigaam', SimpleNamespace(load_model=fail))
    monkeypatch.setattr(media, 'version', lambda name: 'test')
    asr = GigaAMTranscriber(Settings(cache_root=tmp_path, asr_enabled=True, asr_local_only=False))
    asr.load()
    assert asr.model is None and 'Недостаточно памяти' in asr.error

    # A model returned by the library is not usable until precision setup succeeds.
    class Model:
        def float(self):
            raise RuntimeError('Precision setup failed')
    monkeypatch.setitem(sys.modules, 'gigaam', SimpleNamespace(load_model=lambda *args, **kwargs: Model()))
    asr.load()
    assert asr.model is None and asr.error


def test_local_only_uses_existing_checkpoint_and_tokenizer(monkeypatch, tmp_path):
    import ai_service.app.transcription.media as media
    root = tmp_path / 'gigaam'
    root.mkdir()
    checkpoint = root / 'v3_e2e_ctc.ckpt'
    checkpoint.write_bytes(b'local-weights')
    tokenizer = root / 'v3_e2e_ctc_tokenizer.model'
    tokenizer.write_bytes(b'local-tokenizer')
    calls = []
    class Model:
        cfg = SimpleNamespace()
        def float(self): return self
        def eval(self): return self
    def load(source, **kwargs):
        calls.append(source)
        return Model()
    monkeypatch.setitem(sys.modules, 'gigaam', SimpleNamespace(load_model=load))
    monkeypatch.setattr(media, 'version', lambda name: 'test')
    settings = Settings(cache_root=tmp_path, asr_enabled=True, asr_model='v3_e2e_ctc', asr_local_only=True)
    asr = GigaAMTranscriber(settings)
    asr.load()
    assert asr.model is not None and not asr.error
    assert calls == [str(checkpoint.resolve())]

    for missing in (tokenizer, checkpoint):
        missing.unlink()
        asr = GigaAMTranscriber(settings)
        asr.load()
        assert asr.model is None and 'Скачивание отключено' in asr.error
    assert len(calls) == 1  # Missing files never trigger a model download.
