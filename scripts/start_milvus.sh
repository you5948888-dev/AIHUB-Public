#!/bin/bash

echo "启动Milvus..."

# 检查Docker是否运行
if ! docker info > /dev/null 2>&1; then
    echo "错误: Docker未运行"
    exit 1
fi

# 启动Milvus
docker-compose -f docker-compose.milvus.yml up -d

echo "等待Milvus启动..."
sleep 10

# 检查Milvus状态
if curl -s http://localhost:9091/healthz > /dev/null; then
    echo "Milvus启动成功!"
    echo "  - Milvus: http://localhost:19530"
    echo "  - Milvus UI: http://localhost:9091"
    echo "  - MinIO: http://localhost:9001"
else
    echo "Milvus启动失败，请检查日志"
    docker-compose -f docker-compose.milvus.yml logs
fi
