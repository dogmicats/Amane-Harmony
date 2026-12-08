FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    AMANE_DATA=/amane-data \
    DATA_DIR=/data \
    PORT=8770

# 3.0.0 单容器集成轻量化多模态与媒体处理依赖（零外置 AI/向量容器）：
# - ffmpeg：章节/轻小说/亮点关键帧抽取与内封字幕抽轨
# - Pillow + NumPy + sqlite-vec：一片一色动态氛围光色卡与 64d 视觉特征
# - onnxruntime + tokenizers：内置 SigLIP 2 ONNX INT8 运行时（模型权重按需下载至 /data/models/siglip2/，不打进镜像）
RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# 服务端核心与 12 个公开扩展 + 中文检索出厂词表
COPY server.py extensions.json ./
COPY core/ ./core/
COPY api/ ./api/
COPY data/ ./data/
COPY ext/ ./ext/

RUN useradd --create-home --uid 10001 amane 2>/dev/null || adduser -D -u 10001 amane; \
    mkdir -p /data && chown -R 10001:10001 /data /app

USER 10001
EXPOSE 8770

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8770/api/user/ping',timeout=3).status==200 else 1)"

CMD ["python", "server.py"]
