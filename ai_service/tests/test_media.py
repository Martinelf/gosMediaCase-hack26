import shutil
from pathlib import Path
import wave
import pytest
from ai_service.app.config import Settings
from ai_service.app.transcription.media import probe, GigaAMTranscriber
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
