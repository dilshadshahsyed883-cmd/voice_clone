FROM pytorch/pytorch:2.6.0-cuda12.4-cudnn9-runtime
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HF_HUB_DISABLE_TELEMETRY=1 HF_HOME=/opt/hf
RUN apt-get update && apt-get install -y --no-install-recommends git ffmpeg libsndfile1 ca-certificates && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && pip check
ARG MODEL_REVISION=1e4698ca7cbb41ff030c4185f0927a3b42d76924
RUN python -c "from huggingface_hub import snapshot_download; snapshot_download('ResembleAI/chatterbox-turbo', revision='${MODEL_REVISION}', local_dir='/opt/models/chatterbox-turbo')"
ENV HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 CHATTERBOX_MODEL_DIR=/opt/models/chatterbox-turbo
COPY worker.py .
RUN python -m compileall -q worker.py && python -c "from chatterbox.tts_turbo import ChatterboxTurboTTS"
EXPOSE 8000
HEALTHCHECK NONE
CMD ["python","-m","uvicorn","worker:app","--host","::","--port","8000","--workers","1"]
