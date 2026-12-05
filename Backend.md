# Backend.md overview

This file summarizes tech details about the requests and responses of the
REST API server. Gives enough info to know how to call the endpoint and
what response can be expected.

## Backend Architecture

- Self-documented API endpoint: a swagger or something
- Programming language: Python
- Prepare for a multi-node docker swarm environment
- All responses are in JSON format
- Container respects TZ environment variable
- The container is served by Gunicorn (two workers, four threads per worker, 60-second worker timeout).
- **Validation**: JSON operation bodies and compose YAML should be validated before invoking Docker.
- **Long-running operations**: Consider asynchronous job status tracking for `deploy` operations.

### API Error Responses

All error responses will follow this format:
```json
{"status": "error", "message": "Reason for failure"}
```

Malformed request bodies return `400`; invalid field values return `422`; missing Docker resources return `404`; Docker daemon operation failures return `502`; and an unavailable Docker daemon returns `503`.

### Replica structure

All endpoints return replicas as:
```json
{"desired": 2, "running": 2}
```

### Key implementation notes

- **Stacks are label-based**: `com.docker.stack.namespace` label on each service.
- **Image updates are digest-pinned**: the Docker CLI resolves the requested tag to its remote registry manifest digest; the service is updated to `image@sha256:...`. Local Docker image IDs are not used as registry digests.
- **Node hostname resolution**: uses node names instead of IDs.
- **Node lookup efficiency**: service and task listing fetches swarm nodes once per request and resolves task node IDs from that map.
- **Centralized Docker client**: `get_docker_client()` with retries and ping validation on all operations.
- **Health check**: `GET /healthz` verifies connectivity to the Docker daemon and returns `{"status": "ok"}`.
- **Task timestamp**: `task["Status"]["Timestamp"]` — ISO8601 string, included as-is.
- **Stack deploy**: synchronous (blocks until complete or errors); basic YAML + name validation.
- **Private registry auth**: optional mount at `/app/registry.json` (or `$REGISTRY_JSON_PATH`) in Docker `config.json` format (`{"auths":{"my.registry.com":{"auth":"<base64 user:pass>"}}}`) — also accepts `username/password` or `identitytoken` entries. Mounted file is mirrored to `$DOCKER_CONFIG/config.json` for CLI calls (`manifest inspect`, `stack deploy`) and injected into the SDK client so `POST /service/.../pull` and `POST /service/.../rollback` send `X-Registry-Auth`. Invalid base64 entries are skipped with a warning so one bad registry does not break the others. Host:port variants are tolerated (`localhost` auth matches `localhost:5000`).

---

## REST API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| GET | `/` | Serves `static/index.html` |
| GET | `/healthz` | Verifies Docker daemon connectivity |
| GET | `/stack` | List all stacks |
| GET | `/stack/{name}` | List services in a stack |
| DELETE | `/stack/{name}` | Delete a stack |
| POST | `/stack` | Parse/validate compose YAML (body: `application/yaml`) |
| POST | `/stack/{name}` | Deploy a stack (body: `application/yaml`) |
| GET | `/service` | List all services |
| GET | `/service/{name_or_id}` | List tasks for a service |
| DELETE | `/service/{name_or_id}` | Delete a service |
| POST | `/service/{name_or_id}/rollback` | Rollback service |
| POST | `/service/{name_or_id}/update` | Update service (body: `{"image": "..."}`) |
| POST | `/service/{name_or_id}/scale/{num}` | Scale service to `num` replicas |
| POST | `/service/{name_or_id}/pull` | Force pull latest digest + redeploy |
| GET | /node | List all nodes |
| POST | /node/{name_or_id} | Change node availability (online, drain, etc) |
| POST | /node/{name_or_id}/label | Add or update a docker node label |
| DELETE | /node/{name_or_id}/label/{key} | Delete a docker node label |

## Example JSON requests/responses for all endpoints:

### GET /stack
```json
[{"name": "web", "services": ["frontend", "backend"]}]
```

### POST /stack/{name}
Request body: `(Compose YAML)`
Response: `{"status": "success"}`

### DELETE /stack/{name}
Response: `{"status": "success"}`

### GET /service
```json
[{"name": "frontend", "image": "nginx:alpine", "replicas": {"desired": 2, "running": 2}, "nodes": ["worker1", "worker2"]}]
```

### GET /service/{name_or_id}
```json
[{"id": "task1", "node": "worker1", "status": "running", "timestamp": "2026-08-05T...", "message": "started"}]
```
`message` is `Status.Message` (or `Status.Err`) — failure/rejection reason, e.g. `task: non-zero exit (137)` or placement `no suitable node`.

### DELETE /service/{name_or_id}
Response: `{"status": "success"}`

### POST /service/{name_or_id}/rollback
If `/app/registry.json` contains auth for the previous image's registry, the rollback `POST /services/{id}/update?rollback=previous` includes `X-Registry-Auth`.
Response: `{"status": "success"}`

### POST /service/{name_or_id}/update
Request body: `{"image": "nginx:latest"}` (image optional). If body is empty or image is not provided, this triggers a **Force Update** of the service.

When `image` is supplied as a tag, that requested tag is resolved at its registry and deployed with the resulting immutable manifest digest. A supplied `image@sha256:...` reference is already immutable and is deployed as supplied.
Response: `{"status": "success"}`

### POST /service/{name_or_id}/scale/{num}
Response: `{"status": "success"}`

### POST /service/{name_or_id}/pull
Resolves the current service image tag to its latest remote registry manifest digest, updates the service specification to use this digest (pinning), and triggers a rolling update. The lookup has a 30-second timeout. If `/app/registry.json` is present, the CLI lookup uses `DOCKER_CONFIG` and the subsequent `service update` sends `X-Registry-Auth` for private registries.
Response: `{"status": "success"}`

### GET /node
```json
[{"id": "node1", "hostname": "swarm-manager", "status": "ready", "availability": "active"}]
```

### POST /node/{name_or_id}
Request body: `{"availability": "drain"}`
Response: `{"status": "success"}`

## Coding details in Backend-notes.md
