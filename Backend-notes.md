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
All Docker service operations (now uses centralized client).

Methods:
- `list_services()` — `docker service ls` equivalent; improved global replica calculation.
- `get_service_tasks(name_or_id)` — `docker service ps` equivalent; resolves NodeID → hostname safely.
- `rollback_service(name_or_id)` — checks for PreviousSpec, uses `svc.update(rollback=True)` after reload (fixed).
- `update_service`, `scale_service`, `force_pull_update` — use centralized client.
- `_global_service_node_count` — improved parser (supports node.platform.*, node.id, better ==/!= splitting, tolerant of missing fields).

**Centralized client**: `get_docker_client()` with 3 retries, exponential backoff, ping validation. Replaces global `client`. Startup preflight remains in Dockerfile. Now refreshes private registry auth on each call if `/app/registry.json` was mounted after startup.

**Stack deploy**: Now synchronous (`docker stack deploy` without `--detach`, YAML validation via `safe_load`, temp file always cleaned, proper 4xx/5xx errors). Timeout 90s. Replaces previous threaded fire-and-forget. Now runs with `env=_docker_cli_env()` so a mounted registry config is used.

**Registry auth** (`/app/registry.json`):
- Helpers: `_registry_json_path()` (env `REGISTRY_JSON_PATH` override), `_load_registry_raw()`, `_prepare_cli_docker_config()` (mirrors to `/tmp/registry-docker-config/config.json` and sets `DOCKER_CONFIG`), `_docker_cli_env()`, `_inject_registry_auth(client)` (tolerant base64 decode, skips invalid entries, merges into `api._auth_configs` with hostname-port fallback).
- Patch: `docker.auth.get_config_header` wrapped to match `localhost` ↔ `localhost:5000` (strip port, re-encode with correct `serveraddress`).
- Used by: `get_client`/`get_docker_client` (inject on creation + refresh), `ServiceClass._get_image_digest` (env), `ServiceClass.force_pull_update`/`update_service` (inject before `svc.update`), `ServiceClass.rollback_service` (adds `X-Registry-Auth` header for PreviousSpec image), `StackClass.deploy_stack` (env).
- Mount: `docker run -v /host/registry.json:/app/registry.json:ro -v /var/run/docker.sock:/var/run/docker.sock ...` or Swarm config/secret. File format is Docker `config.json` style `{"auths":{"reg":{"auth":"..."} }}`; `username/password` and `identitytoken` also accepted.

---
### Logging & Error Handling
- All methods now route through `get_docker_client()`.
- Stack deploy and rollback log clearly; errors raised as `ApiError` with appropriate status.
- Subprocess timeouts consistent. `logger.warning` on retry attempts.
- Updated after changes (version 1.3). See TODO.md for remaining items (full POST /stack validation endpoint, unit tests, tracked jobs).
