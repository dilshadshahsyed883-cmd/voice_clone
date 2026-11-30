# syntax=docker/dockerfile:1
FROM pytorch/pytorch:2.7.1-cuda12.6-cudnn9-devel
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HF_HUB_DISABLE_TELEMETRY=1 HF_HUB_DISABLE_XET=1 HF_HOME=/opt/hf \
    CHATTERBOX_MODEL_DIR=/opt/models/chatterbox-flash CHATTERBOX_DATA_DIR=/tmp/chatterbox-flash \
    CHATTERBOX_FLASH_ENGINE=torch CHATTERBOX_FLASH_BATCH_SIZE=2
RUN apt-get update && apt-get install -y --no-install-recommends \
    git ffmpeg libsndfile1 espeak-ng ca-certificates build-essential && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY overrides.txt .
# Follow upstream's documented torch 2.7 ABI override rather than modifying its model code.
RUN python -m pip install --no-cache-dir uv==0.8.22 \
    && git clone https://github.com/resemble-ai/chatterbox-flash.git /tmp/flash-source \
    && git -C /tmp/flash-source checkout 74e05baa8ce574bf2cc571702391a21f1b0d48c5 \
    && uv pip install --system --no-cache --overrides overrides.txt \
       --extra-index-url https://download.pytorch.org/whl/cu126 --index-strategy unsafe-best-match \
       'torch==2.7.1+cu126' 'torchaudio==2.7.1+cu126' 'torchvision==0.22.1+cu126' \
       'chatterbox-tts==0.1.7' 'flashinfer-python==0.6.11.post3' /tmp/flash-source 'fastapi==0.115.12' 'uvicorn==0.34.3' 'soundfile==0.13.1' \
    && cp /tmp/flash-source/LICENSE /opt/CHATTERBOX_FLASH_LICENSE \
    && rm -rf /tmp/flash-source \
    && python -c "import torch,torchaudio,torchvision; assert torch.version.cuda == '12.6'; assert torch.__version__.startswith('2.7.1'); assert torchaudio.__version__.startswith('2.7.1'); assert torchvision.__version__.startswith('0.22.1')" \
    && python -m pip freeze > /opt/python-dependencies.txt
COPY model_assets.py .
RUN python model_assets.py fetch && rm -rf /opt/hf/hub /opt/hf/xet /opt/models/chatterbox-flash/.cache
ENV HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_DATASETS_OFFLINE=1
COPY worker.py .
RUN --network=none python model_assets.py verify \
    && python -m compileall -q worker.py model_assets.py \
    && python -c "import worker; from chatterbox_flash import ChatterboxFlashTTS; import flashinfer; from chatterbox_flash.engines.flashinfer import flashinfer_available; assert flashinfer_available()" \
    && ffmpeg -version >/dev/null && nvcc --version
# Model load must work offline; actual CUDA graph/inference qualified by the startup check on Salad.
RUN --network=none python -c "import torch; from chatterbox_flash import ChatterboxFlashTTS; m=ChatterboxFlashTTS.from_local('/opt/models/chatterbox-flash',device='cpu',dtype=torch.float32); assert m.sr == 24000"
LABEL org.opencontainers.image.source="https://github.com/dilshadshahsyed883-cmd/voice_clone" \
      org.opencontainers.image.title="Chatterbox Flash GPU candidate" \
      ai.chatterbox.model.revision="4385507288b8197e6dab8b4e6b1603328d549d9d"
EXPOSE 8000
HEALTHCHECK NONE
CMD ["python","-m","uvicorn","worker:app","--host","::","--port","8000","--workers","1"]
