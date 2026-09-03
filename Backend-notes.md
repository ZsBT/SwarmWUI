# Coding details of the backend

The backend source file is `src/backend.py`; its API documentation is maintained in the repository-root `Backend.md`.

### Logging Strategy
- Use standard `logging` module.
- All interactions with Docker daemon (via SDK or `subprocess`) must be logged.
- Logs should be structured for easy debugging.

### Refined Operation Handling
- For blocking operations (e.g., `docker stack deploy`), implement a mechanism to track job status or return appropriate HTTP 202/timeout responses.

### Classes

**`DockerClient`**
Thin wrapper around the brand docker class. Holds the SDK client instance.

**`StackClass`**
All Docker stack operations.

Methods:
- `list_stacks()` — aggregates services by namespace label → `[{name, services}]`
- `delete_stack(name)` — removes all services in the namespace
- `deploy_stack(name, compose_yaml)` — writes YAML to a tempfile, calls `docker stack deploy --detach=true` via `subprocess`

**`NodeClass`**
All Docker node operations.

Methods:
- `list_nodes()` — lists all swarm nodes, including their status, availability, and labels.
- `update_node(name_or_id, availability)` — changes a node's availability (active, pause, drain).
- `add_label(node_id, key, value)` — adds or updates a label on a node.
- `remove_label(node_id, key)` — removes a label from a node.

**`ServiceClass`**
All Docker service operations.

Methods:
- `list_services()` — `docker service ls` equivalent. 
- `get_service_tasks(name_or_id)` — `docker service ps` equivalent; resolves NodeID → hostname from one request-local node map, and reports unknown/missing task metadata safely. Includes `timestamp` from `Status.Timestamp` when available.
- `delete_service(name_or_id)` — `svc.remove()`
- `rollback_service(name_or_id)` — checks `PreviousSpec` exists, calls `svc.update(rollback_config=...)`
- `update_service(name_or_id, image)` — if an image is provided, resolves and deploys that requested image; otherwise calls `svc.update(force_update=True)`
- `scale_service(name_or_id, num)` — calls `svc.scale(num)`
- `force_pull_update(name_or_id, image=None)` — resolves a supplied tag (or the service's current tag) to a registry manifest digest with `docker manifest inspect --verbose`, then pins the service to that digest. A supplied digest-pinned image is passed through unchanged. It does not use `docker inspect .Id`, which is a local image ID rather than a registry manifest digest.

---
### Logging
- Added `logging.info` to all backend functions to trace activities, including digest in force-pull update logs.
- Registry digest lookup has a 30-second subprocess timeout and logs CLI failures without exposing them in API responses.
- Stack deployment CLI calls have a 120-second timeout and always remove their temporary compose file.
- Flask error handlers return JSON responses for validation, missing Docker resources, daemon failures, and unexpected server errors. `GET /healthz` calls `client.ping()` so the container health check verifies Docker connectivity.
- Docker client initialization checks for `/var/run/docker.sock` and catches connection failures. The container preflights the backend in its main shell process, which exits with status code `7` instead of allowing Gunicorn worker-import handling to obscure the startup failure.
