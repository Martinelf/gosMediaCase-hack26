"""Load real ASR weights before starting the API, without shell-embedded Python."""
import shutil
import sys

from ..app.config import load_settings
from ..app.transcription.media import GigaAMTranscriber


def main():
    settings = load_settings()
    for name in (settings.ffmpeg, settings.ffprobe):
        if not shutil.which(name):
            sys.exit(f'Missing executable: {name}. Install FFmpeg and add its bin directory to PATH.')
    if not settings.asr_enabled:
        sys.exit('Speech recognition is disabled. Set AI_ASR_ENABLED=true.')
    try:
        import gigaam  # noqa: F401
    except ImportError as exc:
        sys.exit(f'GigaAM dependency is unavailable: {exc}. Run .\\ai_service\\run.ps1 -Install.')
    print(f'Loading {settings.asr_model}: device={settings.asr_device}, '
          f'language={settings.asr_language}, precision=float32, local_only={settings.asr_local_only}...', flush=True)
    asr = GigaAMTranscriber(settings)
    asr.load()
    if asr.model is None:
        sys.exit(asr.error)
    print(f'GigaAM loaded: {settings.asr_model}, device={settings.asr_device}, '
          f'language={settings.asr_language}, precision=float32, window<={settings.chunk_sec}s, '
          f'package={asr.package_version}', flush=True)


if __name__ == '__main__':
    main()
