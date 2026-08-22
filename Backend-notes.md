# Coding details of the backend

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
- `get_service_tasks(name_or_id)` — `docker service ps` equivalent; resolves NodeID → hostname. includes `timestamp` from `Status.Timestamp`
- `delete_service(name_or_id)` — `svc.remove()`
- `rollback_service(name_or_id)` — checks `PreviousSpec` exists, calls `svc.update(rollback_config=...)`
- `update_service(name_or_id, image)` — if image provided, delegates to `force_pull_update`; otherwise `svc.update(force_update=True)`
- `scale_service(name_or_id, num)` — calls `svc.scale(num)`
- `force_pull_update(name_or_id)` — makes a service forcibly pull the newest docker image, using `subprocess` calls.

---
### Logging
- Added `logging.info` to all backend functions to trace activities, including digest in force-pull update logs.



