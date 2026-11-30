# syntax=docker/dockerfile:1
FROM pytorch/pytorch:2.6.0-cuda12.4-cudnn9-runtime
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HUB_DISABLE_TELEMETRY=1 HF_HUB_DISABLE_XET=1 HF_HOME=/opt/hf \
    CHATTERBOX_MODEL_DIR=/opt/models/chatterbox-turbo
RUN apt-get update && apt-get install -y --no-install-recommends \
    git ffmpeg libsndfile1 ca-certificates build-essential && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cu124 \
    torch==2.6.0+cu124 torchaudio==2.6.0+cu124 \
    && python -m pip install --no-cache-dir -r requirements.txt \
    && python -m pip check \
    && python -c "import torch,torchaudio; assert torch.version.cuda == '12.4', torch.version.cuda; assert torchaudio.__version__.startswith('2.6.0')" \
    && python -m pip freeze > /opt/python-dependencies.txt
COPY model_assets.py .
RUN python model_assets.py fetch && rm -rf /opt/hf/hub /opt/hf/xet /opt/models/chatterbox-turbo/.cache
ENV HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_DATASETS_OFFLINE=1
COPY worker.py .
RUN --network=none python model_assets.py verify \
    && python -m compileall -q worker.py model_assets.py \
    && python -c "import worker; from chatterbox.tts_turbo import ChatterboxTurboTTS; from transformers import AutoTokenizer; t=AutoTokenizer.from_pretrained('/opt/models/chatterbox-turbo',local_files_only=True); assert len(t)==50276, len(t)" \
    && ffmpeg -version >/dev/null
# Check model and all runtime dependencies really load without network access.
RUN --network=none python -c "from chatterbox.tts_turbo import ChatterboxTurboTTS; m=ChatterboxTurboTTS.from_local('/opt/models/chatterbox-turbo',device='cpu'); assert m.sr == 24000"
LABEL org.opencontainers.image.source="https://github.com/dilshadshahsyed883-cmd/voice_clone" \
      org.opencontainers.image.title="Chatterbox Turbo GPU worker" \
      ai.chatterbox.model.revision="1e4698ca7cbb41ff030c4185f0927a3b42d76924"
EXPOSE 8000
HEALTHCHECK NONE
CMD ["python","-m","uvicorn","worker:app","--host","::","--port","8000","--workers","1"]
