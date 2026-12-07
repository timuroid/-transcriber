FROM python:3.12-slim-bookworm@sha256:b1233897230b2046795042a642dc2a1849774c60469bb57d1a90622b501443a0
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/opt/playwright \
    HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HOME=/home/transcriber
WORKDIR /app
COPY code/requirements.txt /app/code/requirements.txt
RUN python -m pip install --no-cache-dir torch==2.8.0 torchaudio==2.8.0 \
        --index-url https://download.pytorch.org/whl/cpu \
    && python -m pip install --no-cache-dir -r code/requirements.txt \
    && python -m pip check
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg sox libsox-dev libsox-fmt-all ca-certificates \
    && python -m playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --uid 10001 --create-home transcriber \
    && install -d -m 700 -o transcriber -g transcriber /data \
    && install -d -m 755 /models /home/transcriber/.wespeaker/en
COPY code/ /app/code/
USER transcriber
EXPOSE 8784
CMD ["python", "code/service.py"]
