# Use a lightweight Python base image
FROM python:3.11-slim

# Install Docker CLI
RUN apt-get update && apt-get install -y \
    curl \
    docker-cli \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# Set labels for better maintainability
LABEL maintainer="github/ZsBT"
LABEL version="1.3"
LABEL description="Docker Swarm management UI"

# Set working directory
WORKDIR /app

# Copy requirements and install dependencies
RUN pip install --no-cache-dir docker flask flasgger gunicorn pyyaml

# Copy backend code and frontend static file
COPY src/backend.py .
COPY src/index.html ./static/index.html

# Expose port
EXPOSE 5000

# Set environment variable defaults
ENV TZ=Europe/Amsterdam

HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
  CMD curl -f -H "Accept: application/json" http://localhost:5000/healthz || exit 1

# Run the backend application
CMD ["sh", "-c", "python -c 'import backend' && exec gunicorn --bind 0.0.0.0:5000 --workers 2 --threads 4 --timeout 60 backend:app"]

# docker build --progress=plain -t swarmpy .
# docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -p 5000:5000 swarmpy
