FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
ARG PYPI_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ENV PYTHONPATH=/app \
    PIP_INDEX_URL=${PYPI_INDEX_URL} \
    UV_INDEX_URL=${PYPI_INDEX_URL}
COPY pyproject.toml uv.lock README.md ./
RUN pip install --no-cache-dir --index-url "${PYPI_INDEX_URL}" uv \
    && uv export --no-dev --format requirements-txt -o /tmp/requirements.txt \
    && uv pip install --system --index-url "${PYPI_INDEX_URL}" --requirements /tmp/requirements.txt \
    && rm -rf /root/.cache

COPY app ./app
COPY scripts ./scripts
# 阶段一 P0 修复：Skill 定义随镜像发布，不依赖宿主机目录挂载。
# 缺少此目录时容器内注册表为空，所有 Skill 调用会返回 SKILL_DISABLED。
COPY skill_definitions ./skill_definitions
RUN mkdir -p /app/storage /app/resources \
    && python -m compileall -q app

ENV SKILLS_ROOT=/app/skill_definitions

EXPOSE 8000
CMD ["sh", "-c", "python scripts/migrate.py && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1"]
