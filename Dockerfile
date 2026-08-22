# Use a lightweight Python base image
FROM python:3.11-slim

# Install Docker CLI
RUN apt-get update && apt-get install -y \
    curl \
    docker.io \
    && rm -rf /var/lib/apt/lists/*

# Set labels for better maintainability
LABEL maintainer="SwarmWUI Team"
LABEL version="1.0"
LABEL description="Docker Swarm management UI"

# Set working directory
WORKDIR /app

# Copy requirements and install dependencies
RUN pip install --no-cache-dir docker flask flasgger pyyaml

# Copy backend code and frontend static file
COPY backend.py .
COPY index.html ./static/index.html

# Expose port
EXPOSE 5000

# Set environment variable defaults
ENV TZ=Europe/Amsterdam

# Add a healthcheck
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
  CMD curl -f http://localhost:5000/ || exit 1

# Run the backend application
CMD ["python", "backend.py"]

# docker run --rm -v /var/run/docker.sock:/var/run/docker.sock -p 5000:5000 swarmpy

