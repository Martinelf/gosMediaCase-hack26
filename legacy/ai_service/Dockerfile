FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    AI_STORAGE_ROOT=/storage AI_CACHE_ROOT=/cache \
    TORCH_HOME=/cache/torch HF_HOME=/cache/huggingface \
    TESSDATA_PREFIX=/usr/share/tesseract-ocr/5/tessdata
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg libreoffice-writer tesseract-ocr tesseract-ocr-rus tesseract-ocr-eng \
    libsndfile1 git g++ ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /service
COPY requirements.txt requirements-asr.txt ./
RUN pip install --no-cache-dir torch==2.8.0 torchaudio==2.8.0 --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir -r requirements-asr.txt
COPY app ./app
COPY prompts ./prompts
RUN useradd --uid 10001 --create-home analyst && mkdir -p /storage /cache \
    && chown -R analyst:analyst /cache
USER analyst
EXPOSE 8001
HEALTHCHECK --interval=30s --timeout=5s --start-period=300s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8001/health',timeout=4)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8001", "--workers", "1"]
