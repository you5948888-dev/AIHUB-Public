# ============================================================
# AIHUB - AI Agent 工作流编排平台 - Dockerfile
# ============================================================
# 基于 Python 3.12 构建镜像（CPU 模式）。
# 构建命令：
#   docker build -t aihub .
# 运行命令：
#   docker run -p 8090:8090 --env-file .env aihub
# ============================================================

FROM python:3.12-slim

# 设置工作目录
WORKDIR /app

# 安装系统依赖（PDF 解析、Word 转换等需要）
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libgl1-mesa-glx \
    libglib2.0-0 \
    poppler-utils \
    && rm -rf /var/lib/apt/lists/*

# 先复制依赖文件，利用 Docker 缓存层加速构建
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock

# 复制项目源码
COPY . .

# 创建运行时所需目录
RUN mkdir -p knowledge_base/uploads vectorstore .cache/converted_docs

# 暴露服务端口（与 config.yaml 的 server.port 保持一致）
EXPOSE 8090

# 健康检查：/ready 在依赖不可用时返回 503；镜像不含 curl，用标准库。
HEALTHCHECK --interval=30s --timeout=10s --retries=3 --start-period=30s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/ready')" || exit 1

# 启动命令：优先读 config.yaml 的 server 段，HOST / PORT 环境变量可覆盖。
CMD ["python", "app/main.py"]
