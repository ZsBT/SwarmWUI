# TODO

- [ ] Implement the documented `POST /stack` compose-validation endpoint and `GET /stack/{name}` endpoint, or remove them from the API specification if they are not intended to be supported.
- [x] Validate compose YAML, stack names (basic), and handle non-negative replicas (in scale). Content-type and full schema validation still TODO.
- [x] Replace fire-and-forget stack deployment with synchronous call (returns success or 4xx/5xx immediately). Temp files always cleaned. Tracked jobs/202 status is future work.
- [x] Return consistent JSON error responses with appropriate HTTP statuses.
- [x] Narrow broad exception handling and use `logger.exception` where stack traces are useful for diagnosing Docker failures.
- [x] Calculate global-service desired replicas from eligible nodes (improved parser with platform support and tolerance).
- [x] Make task listing tolerant of missing node IDs, removed nodes, and incomplete Docker task status fields.
- [x] Verify and harden rollback behavior against the Docker SDK (PreviousSpec check + rollback=True).
- [x] Run the application with a production WSGI server, apply subprocess timeouts consistently, and add a dedicated health endpoint.
- [ ] Add unit tests for validation, Docker SDK error mapping, global-service placement calculations, and image-resolution behavior, plus mocked integration tests for Docker CLI/API workflows.
