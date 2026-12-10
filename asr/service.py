from pathlib import Path
from .config import Settings
from .models import TranscribeResponse
from .transcription import GigaAMTranscriber, probe, transcript_text
from .utils import ProcessingError


class TranscriptionService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.asr = GigaAMTranscriber(settings)

    def transcribe_file(self, path: Path):
        """Полная расшифровка присланного файла: используется сервисом обработки видео."""
        if not self.settings.asr_enabled:
            raise ProcessingError('Распознавание речи отключено (AI_ASR_ENABLED=false).')
        self.asr.load()
        if self.asr.model is None:
            raise ProcessingError(self.asr.error or 'GigaAM ещё не загружена.')
        info = probe(path, self.settings)
        if not any(stream.get('codec_type') == 'audio' for stream in info.streams):
            raise ProcessingError('В файле нет аудиодорожки — распознавать нечего.')
        segments, cached = self.asr.transcribe(path, info)
        return TranscribeResponse(model=self.settings.asr_model, device=self.settings.asr_device,
                                  language=self.settings.asr_language,
                                  duration_sec=info.duration_sec, segments=segments,
                                  text=transcript_text(segments), cached=cached,
                                  warnings=[] if segments else ['Речь не распознана: в аудио нет различимой речи.'])
