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
- **Validation**: Strict input validation for all POST bodies (especially YAML).
- **Long-running operations**: Consider asynchronous job status tracking for `deploy` operations.

### API Error Responses

All error responses will follow this format:
```json
{"status": "error", "message": "Reason for failure"}
```

### Replica structure

All endpoints return replicas as:
```json
{"desired": 2, "running": 2}
```

### Key implementation notes

- **Stacks are label-based**: `com.docker.stack.namespace` label on each service.
- for **`force_pull_update` , consider digest pinning**: 
- **Node hostname resolution**: use node names instead of ID-s
- **Task timestamp**: `task["Status"]["Timestamp"]` — ISO8601 string, included as-is.

---

## REST API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| GET | `/` | Serves `static/index.html` |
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
[{"id": "task1", "node": "worker1", "status": "running", "timestamp": "2026-08-05T..."}]
```

### DELETE /service/{name_or_id}
Response: `{"status": "success"}`

### POST /service/{name_or_id}/rollback
Response: `{"status": "success"}`

### POST /service/{name_or_id}/update
Request body: `{"image": "nginx:latest"}` (image optional). If body is empty or image is not provided, this triggers a **Force Update** of the service.
Response: `{"status": "success"}`

### POST /service/{name_or_id}/scale/{num}
Response: `{"status": "success"}`

### POST /service/{name_or_id}/pull
Fetches the latest remote image digest, updates the service specification to use this digest (pinning), and triggers a rolling update.
Response: `{"status": "success"}`

### GET /node
```json
[{"id": "node1", "hostname": "swarm-manager", "status": "ready", "availability": "active"}]
```

### POST /node/{name_or_id}
Request body: `{"availability": "drain"}`
Response: `{"status": "success"}`

## Coding details in Backend-notes.md
