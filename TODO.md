# TODO

- [ ] Implement the documented `POST /stack` compose-validation endpoint and `GET /stack/{name}` endpoint, or remove them from the API specification if they are not intended to be supported.
- [ ] Validate compose YAML, content type, stack names, and non-negative replica counts before calling Docker.
- [ ] Replace fire-and-forget stack deployment with tracked jobs that return `202 Accepted` and expose deployment status; ensure temporary compose files are removed even when deployment fails.
- [x] Return consistent JSON error responses with appropriate HTTP statuses (for example, validation errors and missing resources), rather than converting Docker failures into empty successful lists or generic `500` errors.
- [x] Narrow broad exception handling and use `logger.exception` where stack traces are useful for diagnosing Docker failures.
- [x] Calculate global-service desired replicas from eligible nodes.
- [x] Make task listing tolerant of missing node IDs, removed nodes, and incomplete Docker task status fields.
- [ ] Verify and harden rollback behavior against the Docker SDK, including a clear response when no previous service specification exists.
- [x] Run the application with a production WSGI server, apply subprocess timeouts consistently, and add a dedicated health endpoint.
- [ ] Add unit tests for validation, Docker SDK error mapping, global-service placement calculations, and image-resolution behavior, plus mocked integration tests for Docker CLI/API workflows.
