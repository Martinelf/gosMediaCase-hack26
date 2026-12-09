"""Print dependency/readiness status, never credentials."""
import importlib.util
import json
import shutil
from ..app.config import load_settings


def main():
    settings=load_settings()
    report={
        'storage_exists':settings.storage_root.is_dir(),
        'tools':{name:bool(shutil.which(binary)) for name,binary in [('ffmpeg',settings.ffmpeg),('ffprobe',settings.ffprobe),('libreoffice',settings.soffice)]},
        'packages':{name:importlib.util.find_spec(name) is not None for name in ['fastapi','pydantic','docx','fitz','gigaam','torch','torchaudio','jiwer','sklearn']},
        'gigachat_credentials_configured':bool(settings.gigachat_credentials or settings.gigachat_token),
        'cloud_enabled':settings.allow_cloud,
        'asr_enabled':settings.asr_enabled,
        'asr_model':settings.asr_model,
        'asr_device':settings.asr_device,
    }
    print(json.dumps(report,ensure_ascii=False,indent=2))


if __name__=='__main__': main()
