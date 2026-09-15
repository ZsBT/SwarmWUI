## Frontend Architecture

- Vue + Bootstrap. No authentication.
- Single HTML file + JS + CSS. No build step. All dependencies via CDN.

### Layout

- Light/Dark theme. Toggle button on the top right corner.
- Menu: node, stack, service. When clicked, the relevant modal shows up.
- Lists are tables with sortable operational columns: hostname/status/availability for nodes, name/service count for stacks, and name/image/desired replicas for services.

#### Footer
- Contains links to Swagger documentation and the project repository.

#### Node modal
- lists the swarm nodes
- we can change a node availability here.
- we can add/remove docker node labels here.

#### Stack modal
- a button for opening the Deploy Stack modal
- stack list. upon a click, the service modal shows up with the services in this stack. 

#### Service modal
- lists ALL services (if not coming from the Stack Modal), with replicas (e.g. 0/1)
- show the nodes where containers are running
- if actual replica number is less than required number, make the line red. else green
- show the name and docker image
- upon click, task modal shows up for the service
- feature to scale the service (change desired number of replicas)
- feature to force-pull the latest image digest and redeploy the service (via `POST /service/{name}/pull`)
- feature to rollback the service

### Task modal
- shows the tasks for that service, sorted by timestamp desc by default
- columns: Node, Status, Timestamp, Message (Status.Message/Err — failure or rejection reason, e.g. `task: non-zero exit`)

### Refresh lists in the modals
- Only the active tab is refreshed, including after switching tabs.
- Auto-refresh every 1m by default.
- Auto-refresh can be turned off.
- Refresh button.

### Tooltips

All action buttons carry a tooltip.

### Feedback and request handling

- API failures are shown as time-limited status notifications instead of being silently ignored.
- Dynamic URL path values are encoded before requests are made, so Docker names and label keys are handled safely.
