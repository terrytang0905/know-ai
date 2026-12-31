ARG DOCKER_LIBRARY_MIRROR=docker.m.daocloud.io/library
FROM ${DOCKER_LIBRARY_MIRROR}/python:3.12-slim
ARG EXTRAS=infra
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple

WORKDIR /app
COPY pyproject.toml ./
COPY know_ai ./know_ai
RUN if [ -n "${PIP_INDEX_URL}" ]; then \
      pip install --no-cache-dir -i "${PIP_INDEX_URL}" -e ".[${EXTRAS}]"; \
    else \
      pip install --no-cache-dir -e ".[${EXTRAS}]"; \
    fi
ENV PYTHONPATH=/app
EXPOSE 8001
CMD ["python3", "-m", "know_ai.server", "--host", "0.0.0.0", "--port", "8001"]
