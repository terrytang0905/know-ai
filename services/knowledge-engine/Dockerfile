FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml ./
COPY know_ai ./know_ai
ENV PYTHONPATH=/app
EXPOSE 8001
CMD ["python3", "-m", "know_ai.server", "--host", "0.0.0.0", "--port", "8001"]
