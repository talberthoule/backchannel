FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

RUN apt-get update && apt-get install -y --no-install-recommends \
    libsndfile1 ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
ENV DATA_DIR=/app/data

COPY requirements.txt requirements-sortformer.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY scripts/install_sortformer.py scripts/
# "auto" resolves to CPU wheels during image builds (no GPU is visible at
# build time); pass PYTORCH_INDEX_URL=cu130 to bake NVIDIA CUDA wheels in.
ARG INSTALL_SORTFORMER=true
ARG PYTORCH_INDEX_URL=auto
ENV INSTALL_SORTFORMER=${INSTALL_SORTFORMER}
ENV PYTORCH_INDEX_URL=${PYTORCH_INDEX_URL}
RUN python scripts/install_sortformer.py

# The GPU host supplies the driver. ONNX still needs the matching user-space
# libraries even when Sortformer is disabled or uses CPU-only torch wheels.
# Magika depends on the CPU distribution. Put the GPU build first in a
# separate, root-owned prefix so neither wheel overwrites the other's files.
ARG ONNX_GPU=false
ENV PYTHONPATH=/opt/onnx-gpu/lib/python3.12/site-packages
RUN if [ "$ONNX_GPU" = "true" ]; then \
        pip install --no-cache-dir --prefix=/opt/onnx-gpu \
            'onnxruntime-gpu[cuda,cudnn]==1.32.0' 'nvidia-cublas>=13,<14' \
        && find "$PYTHONPATH" /usr/local/lib/python3.12/site-packages \
            -type d -path '*/nvidia/*/lib' > /etc/ld.so.conf.d/backchannel-nvidia.conf \
        && ldconfig \
        && python -c "import onnxruntime as ort; assert 'CUDAExecutionProvider' in ort.get_available_providers()"; \
    fi

# Both ONNX files ship with the source. Avoid overwriting them from a
# moving URL or copying developers' local caches into the image.
COPY models/silero_vad.onnx models/voxceleb_resnet152_LM.onnx models/
COPY scripts/ scripts/
COPY alembic.ini ./
COPY alembic/ alembic/
COPY app/ app/
COPY tests/ tests/

RUN groupadd --gid 10001 backchannel \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin backchannel \
    && install -d -o 10001 -g 10001 -m 0700 /app/data
ENV HOME=/home/backchannel PYTHONDONTWRITEBYTECODE=1
USER 10001:10001

CMD ["python", "scripts/start_backend.py"]
