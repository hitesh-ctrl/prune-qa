# Build from the repo root: docker build -f mock_upstream/Dockerfile -t prune-qa-mock .
FROM python:3.13-slim
WORKDIR /app
COPY mock_upstream/ mock_upstream/
USER nobody
ENV PORT=8080
CMD ["python", "-m", "mock_upstream.server"]
