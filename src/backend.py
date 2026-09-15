import os
import json
import logging
import time
import docker
import subprocess
import yaml
import tempfile
from flask import Flask, jsonify, request
from flasgger import Swagger
from werkzeug.exceptions import HTTPException

# Set Timezone
os.environ['TZ'] = os.getenv('TZ', 'UTC')

app = Flask(__name__)
swagger = Swagger(app)
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

def get_client(max_retries=3):
    """Return Docker client with retries. Centralizes creation and connection check."""
    socket_path = '/var/run/docker.sock'
    for attempt in range(max_retries):
        if not os.path.exists(socket_path):
            if attempt == max_retries - 1:
                logger.error("Docker socket %s does not exist", socket_path)
                raise ApiError(503, "Docker socket unavailable")
            time.sleep(1)
            continue

        try:
            client = docker.from_env()
            client.ping()
            return client
        except (docker.errors.DockerException, OSError) as error:
            logger.warning("Docker connection attempt %d/%d failed: %s", attempt + 1, max_retries, error)
            if attempt == max_retries - 1:
                logger.error("Unable to connect to Docker daemon after retries")
                raise ApiError(503, "Docker daemon unavailable") from error
            time.sleep(2 ** attempt)
    raise ApiError(503, "Docker daemon unavailable")


# Global client with lazy retry on first use (startup preflight still in Dockerfile)
_client = None
def get_docker_client():
    global _client
    if _client is None or not _client.ping():
        _client = get_client()
    return _client


class ApiError(Exception):
    def __init__(self, status_code, message):
        self.status_code = status_code
        self.message = message
        super().__init__(message)


def node_hostname_map(client=None):
    """Fetch swarm nodes once and return a NodeID-to-hostname map."""
    if client is None:
        client = get_docker_client()
    return {
        node.id: node.attrs.get('Description', {}).get('Hostname', node.id)
        for node in client.nodes.list()
    }


@app.errorhandler(ApiError)
def handle_api_error(error):
    return jsonify({"status": "error", "message": error.message}), error.status_code


@app.errorhandler(docker.errors.NotFound)
def handle_not_found(error):
    return jsonify({"status": "error", "message": "Docker resource not found"}), 404


@app.errorhandler(docker.errors.APIError)
def handle_docker_api_error(error):
    logger.exception("Docker API request failed")
    return jsonify({"status": "error", "message": "Docker daemon rejected the request"}), 502


@app.errorhandler(docker.errors.DockerException)
def handle_docker_connection_error(error):
    logger.exception("Docker daemon is unavailable")
    return jsonify({"status": "error", "message": "Docker daemon is unavailable"}), 503


@app.errorhandler(HTTPException)
def handle_http_error(error):
    return jsonify({"status": "error", "message": error.description}), error.code


@app.errorhandler(Exception)
def handle_unexpected_error(error):
    logger.exception("Unexpected server error")
    return jsonify({"status": "error", "message": "Internal server error"}), 500


def optional_json_body():
    if not request.data:
        return {}
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ApiError(400, "Request body must be a JSON object")
    return data

class ServiceClass:
    @staticmethod
    def _global_service_node_count(service, nodes):
        """Improved count of active nodes eligible for global service.
        Better constraint parser supporting ==/!=, node.role/hostname/labels,
        engine.labels, node.platform.os/arch, node.id. Tolerant of missing fields.
        """
        placement = (
            service.attrs.get('Spec', {})
            .get('TaskTemplate', {})
            .get('Placement', {})
        )
        constraints = placement.get('Constraints', []) or []
        eligible = 0

        for node in nodes:
            spec = node.attrs.get('Spec', {})
            if spec.get('Availability') != 'active':
                continue

            description = node.attrs.get('Description', {})
            engine = description.get('Engine', {})
            platform = description.get('Platform', {})
            node_labels = spec.get('Labels', {}) or {}
            engine_labels = engine.get('EngineLabels', {}) or {}
            matches = True

            for constraint in constraints:
                # Robust split on == or != (preserve spaces for values with spaces)
                if '==' in constraint:
                    key, expected = [x.strip() for x in constraint.split('==', 1)]
                    operator = '=='
                elif '!=' in constraint:
                    key, expected = [x.strip() for x in constraint.split('!=', 1)]
                    operator = '!='
                else:
                    continue

                if key == 'node.role':
                    actual = spec.get('Role')
                elif key == 'node.hostname':
                    actual = description.get('Hostname')
                elif key == 'node.id':
                    actual = node.id
                elif key.startswith('node.labels.'):
                    label_key = key.removeprefix('node.labels.')
                    actual = node_labels.get(label_key)
                elif key.startswith('engine.labels.'):
                    label_key = key.removeprefix('engine.labels.')
                    actual = engine_labels.get(label_key)
                elif key.startswith('node.platform.'):
                    pkey = key.removeprefix('node.platform.')
                    actual = platform.get(pkey.upper() if pkey in ('os', 'arch') else pkey)
                else:
                    continue

                if actual is None:
                    matches = False
                    break

                actual_str = str(actual).strip()
                expected_str = expected.strip()
                if operator == '==':
                    matches = matches and (actual_str == expected_str)
                else:
                    matches = matches and (actual_str != expected_str)
                if not matches:
                    break

            if matches:
                eligible += 1

        return eligible

    @staticmethod
    def list_services():
        logger.debug("Listing all services")
        client = get_docker_client()
        nodes = client.nodes.list()
        node_hostnames_by_id = node_hostname_map(client)
        result = []
        for svc in client.services.list():
            mode = svc.attrs.get('Spec', {}).get('Mode', {})
            desired = (
                mode.get('Replicated', {}).get('Replicas', 0)
                if 'Replicated' in mode
                else ServiceClass._global_service_node_count(svc, nodes)
            )
            running_tasks = [
                task for task in svc.tasks()
                if task.get('Status', {}).get('State') == 'running'
            ]
            task_hostnames = {
                node_hostnames_by_id.get(task.get('NodeID'), 'unknown')
                for task in running_tasks
            }
            image_ref = svc.attrs.get('Spec', {}).get('TaskTemplate', {}).get('ContainerSpec', {}).get('Image', '')
            result.append({
                "name": svc.name,
                "image": image_ref,
                "image_digest": image_ref.split("@", 1)[1] if "@" in image_ref else "",
                "replicas": {"desired": desired, "running": len(running_tasks)},
                "mode": 'Replicated' if 'Replicated' in mode else 'Global',
                "nodes": sorted(task_hostnames)
            })
        return result

    @staticmethod
    def get_service_tasks(name_or_id):
        logger.debug(f"Getting tasks for service: {name_or_id}")
        client = get_docker_client()
        svc = client.services.get(name_or_id)
        node_hostnames_by_id = node_hostname_map(client)
        result = []
        for task in svc.tasks():
            st = task.get('Status', {}) or {}
            state = st.get('State', 'unknown')
            msg = (st.get('Message') or '').strip()
            err = (st.get('Err') or '').strip()
            # v1.56 TaskStatus: State enum includes rejected/failed; Message is
            # often generic "preparing" while Err holds the scheduler reason
            # (e.g. "no suitable node"). Tasks are cluster-global (GET /tasks)
            # so the reason is available even when the task was scheduled on
            # another swarm node — we just need to surface Err.
            if state in ('rejected', 'failed', 'orphaned') and err:
                message = err if msg.lower() == 'preparing' or not msg or err in msg else f"{msg} — {err}"
                # if msg is generic "preparing", prefer Err alone
                if msg.lower() == 'preparing':
                    message = err
            else:
                if msg and err and err not in msg:
                    message = f"{msg} — {err}"
                else:
                    message = msg or err
            result.append({
                "id": task['ID'],
                "node": node_hostnames_by_id.get(task.get('NodeID'), 'unknown'),
                "status": state,
                "timestamp": st.get('Timestamp', ''),
                "message": message
            })
        return sorted(result, key=lambda task: task['timestamp'], reverse=True)

    @staticmethod
    def delete_service(name_or_id):
        logger.info(f"Deleting service: {name_or_id}")
        client = get_docker_client()
        client.services.get(name_or_id).remove()
        return True

    @staticmethod
    def rollback_service(name_or_id):
        logger.info(f"Rolling back service: {name_or_id}")
        client = get_docker_client()
        svc = client.services.get(name_or_id)
        if 'PreviousSpec' not in svc.attrs:
            raise ApiError(422, "No previous specification to rollback to")
        # Per v1.56.yaml POST /services/{id}/update:
        # - query `version` required, `rollback=previous` triggers server-side
        #   rollback; `body` is required true ServiceSpec but is ignored when
        #   rollback=previous (v1.56.yaml:13220). An empty/incomplete body
        #   causes 400 "mismatched Runtime and *Spec fields", so send
        #   PreviousSpec as a valid ServiceSpec. SDK high-level
        #   Service.update() only exposes rollback_config, not the rollback
        #   query, so use low-level API with PreviousSpec JSON.
        version = svc.attrs.get('Version', {}).get('Index', svc.version)
        prev_spec = svc.attrs['PreviousSpec']
        try:
            url = client.api._url('/services/{0}/update', svc.id)
            # Body must be valid ServiceSpec (PreviousSpec) per spec required:true
            resp = client.api._post(
                url,
                params={'version': version, 'rollback': 'previous'},
                data=json.dumps(prev_spec),
                headers={'Content-Type': 'application/json'}
            )
            client.api._raise_for_status(resp)
            logger.info("Rollback succeeded for %s via SDK", name_or_id)
            return True
        except Exception as err:
            # Docker daemon may return 400/500 for missing PreviousSpec or
            # internal error; map known "no previous spec" to 422
            msg = ""
            try:
                # Try to extract daemon message from APIError if available
                if hasattr(err, 'explanation'):
                    msg = str(err.explanation)
                elif hasattr(err, 'response') and err.response is not None:
                    try:
                        msg = err.response.text
                    except Exception:
                        msg = str(err)
                else:
                    msg = str(err)
                # Also include stderr if it was a CalledProcessError fallback (not used now)
                stderr = getattr(err, 'stderr', '') or ""
                msg = (msg + " " + stderr).lower()
            except Exception:
                msg = str(err).lower()
            logger.error("Rollback failed for %s: %s", name_or_id, err)
            if "no previous" in msg or "previous spec" in msg:
                raise ApiError(422, "No previous specification to rollback to") from err
            raise ApiError(502, "Docker daemon rejected rollback request") from err

    @staticmethod
    def update_service(name_or_id, image=None):
        client = get_docker_client()
        svc = client.services.get(name_or_id)
        if image:
            logger.info(f"Updating service {name_or_id} with image {image}")
            return ServiceClass.force_pull_update(name_or_id, image)
        logger.info(f"Updating service: {name_or_id}")
        svc.update(force_update=True)
        return True

    @staticmethod
    def scale_service(name_or_id, num):
        logger.info(f"Scaling service: {name_or_id} to {num} replicas")
        client = get_docker_client()
        client.services.get(name_or_id).scale(num)
        return True

    @staticmethod
    def _get_image_digest(image):
        """Return the registry manifest digest for an image reference."""
        try:
            result = subprocess.run(
                ["/usr/bin/docker", "manifest", "inspect", "--verbose", image],
                capture_output=True,
                text=True,
                check=True,
                timeout=30,
            )
            parsed = json.loads(result.stdout)
            if isinstance(parsed, list):
                if not parsed:
                    logger.error("Registry did not return a manifest digest for image %s", image)
                    raise ApiError(502, "Registry did not return a manifest digest")
                first = parsed[0] if isinstance(parsed[0], dict) else {}
                digest = first.get("Descriptor", {}).get("digest")
                if not digest:
                    # fallback: search any entry for a digest
                    for entry in parsed:
                        if isinstance(entry, dict):
                            candidate = entry.get("Descriptor", {}).get("digest") or entry.get("digest")
                            if candidate:
                                digest = candidate
                                break
            elif isinstance(parsed, dict):
                digest = parsed.get("Descriptor", {}).get("digest") or parsed.get("digest")
            else:
                digest = None
            if not digest or not digest.startswith("sha256:"):
                logger.error("Registry did not return a manifest digest for image %s", image)
                raise ApiError(502, "Registry did not return a manifest digest")
            return digest
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, json.JSONDecodeError) as e:
            stderr = getattr(e, "stderr", "") or ""
            logger.error("Error getting registry manifest digest for %s: %s %s", image, e, stderr.strip())
            raise ApiError(502, "Could not resolve the image manifest digest") from e

    @staticmethod
    def force_pull_update(name_or_id, image=None):
        logger.info(f"Force pulling update for service: {name_or_id}")
        client = get_docker_client()
        svc = client.services.get(name_or_id)
        current_image = svc.attrs.get('Spec', {}).get('TaskTemplate', {}).get('ContainerSpec', {}).get('Image', '')
        if image and "@" in image:
            logger.info("Updating service %s with supplied digest-pinned image %s", name_or_id, image)
            svc.update(image=image)
            return True
        image = (image or current_image).split("@", 1)[0]
        if not image:
            raise ApiError(422, "Service has no image reference")
        new_digest = ServiceClass._get_image_digest(image)
        logger.info(f"Updating service {name_or_id} with digest {new_digest}")
        svc.update(image=f"{image}@{new_digest}")
        return True

class NodeClass:
    @staticmethod
    def list_nodes():
        logger.debug("Listing all nodes")
        client = get_docker_client()
        result = []
        for node in client.nodes.list():
            description = node.attrs.get('Description', {})
            status = node.attrs.get('Status', {})
            spec = node.attrs.get('Spec', {})
            result.append({
                "id": node.id,
                "hostname": description.get('Hostname', node.id),
                "status": status.get('State', 'unknown'),
                "availability": spec.get('Availability', 'unknown'),
                "labels": spec.get('Labels', {}) or {}
            })
        return result

    @staticmethod
    def update_node(name_or_id, availability):
        logger.info(f"Updating node {name_or_id} to {availability}")
        client = get_docker_client()
        node = client.nodes.get(name_or_id)
        node.update(node_spec={
            "Role": node.attrs['Spec']['Role'],
            "Availability": availability,
            "Labels": node.attrs['Spec'].get('Labels', {})
        })
        return True

    @staticmethod
    def add_label(node_id, key, value):
        logger.info(f"Adding label {key}={value} to node {node_id}")
        client = get_docker_client()
        node = client.nodes.get(node_id)
        labels = node.attrs.get('Spec', {}).get('Labels', {}).copy()
        labels[key] = value
        node.update(node_spec={
            "Role": node.attrs['Spec']['Role'],
            "Availability": node.attrs['Spec']['Availability'],
            "Labels": labels
        })
        return True

    @staticmethod
    def remove_label(node_id, key):
        logger.info(f"Removing label {key} from node {node_id}")
        client = get_docker_client()
        node = client.nodes.get(node_id)
        labels = node.attrs.get('Spec', {}).get('Labels', {}).copy()
        if key in labels:
            del labels[key]
        node.update(node_spec={
            "Role": node.attrs['Spec']['Role'],
            "Availability": node.attrs['Spec']['Availability'],
            "Labels": labels
        })
        return True

class StackClass:
    @staticmethod
    def list_stacks():
        logger.debug("Listing all stacks")
        client = get_docker_client()
        # Aggregates services by namespace label
        stacks = {}
        for svc in client.services.list():
            namespace = svc.attrs.get('Spec', {}).get('Labels', {}).get('com.docker.stack.namespace', 'default')
            if namespace not in stacks:
                stacks[namespace] = []
            stacks[namespace].append(svc.name)
        return [{"name": ns, "services": svcs} for ns, svcs in stacks.items()]

    @staticmethod
    def delete_stack(name):
        logger.info(f"Deleting stack: {name}")
        client = get_docker_client()
        # Removes all services in the namespace
        for svc in client.services.list(filters={'label': f'com.docker.stack.namespace={name}'}):
            svc.remove()
        return True

    @staticmethod
    def deploy_stack(name, compose_yaml):
        """Synchronous stack deploy (replaces fire-and-forget). Validates YAML, uses timeout,
        cleans up temp file, raises ApiError on failure. Fulfills TODO item.
        """
        if not name or not isinstance(name, str) or not name.replace('-', '').replace('_', '').isalnum():
            raise ApiError(422, "Invalid stack name")
        logger.info(f"Deploying stack: {name}")

        client = get_docker_client()  # ensure connected
        tmp_path = None
        try:
            # Basic YAML validation
            try:
                yaml.safe_load(compose_yaml)
            except yaml.YAMLError as e:
                raise ApiError(400, f"Invalid compose YAML: {e}") from e

            with tempfile.NamedTemporaryFile(mode='w', suffix='.yml', delete=False) as tmp:
                tmp.write(compose_yaml)
                tmp_path = tmp.name

            result = subprocess.run(
                ["/usr/bin/docker", "stack", "deploy", "-c", tmp_path, name],
                capture_output=True,
                text=True,
                check=True,
                timeout=90,
            )
            logger.info(f"Stack {name} deployed successfully.")
            return True
        except yaml.YAMLError as e:
            raise ApiError(400, f"Invalid compose YAML: {str(e)}") from e
        except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
            stderr = getattr(e, "stderr", "") or getattr(e, "output", "") or str(e)
            logger.error("Error deploying stack %s: %s\n%s", name, e, stderr.strip())
            raise ApiError(502, f"Stack deploy failed: {stderr.strip() or str(e)}") from e
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

@app.route('/service', methods=['GET'])
def get_services():
    """
    List all services
    ---
    responses:
      200:
        description: A list of services
    """
    return jsonify(ServiceClass.list_services())

@app.route('/service/<name_or_id>', methods=['GET'])
def get_service_tasks(name_or_id):
    """
    Get tasks for a service
    ---
    parameters:
      - name: name_or_id
        in: path
        type: string
        required: true
    responses:
      200:
        description: A list of tasks
    """
    return jsonify(ServiceClass.get_service_tasks(name_or_id))

@app.route('/service/<name_or_id>', methods=['DELETE'])
def delete_service(name_or_id):
    """
    Delete a service
    ---
    parameters:
      - name: name_or_id
        in: path
        type: string
        required: true
    responses:
      200:
        description: Success
    """
    ServiceClass.delete_service(name_or_id)
    return jsonify({"status": "success"})

@app.route('/service/<name_or_id>/rollback', methods=['POST'])
def rollback_service(name_or_id):
    """
    Rollback a service
    ---
    parameters:
      - name: name_or_id
        in: path
        type: string
        required: true
    responses:
      200:
        description: Success
    """
    ServiceClass.rollback_service(name_or_id)
    return jsonify({"status": "success"})

@app.route('/service/<name_or_id>/update', methods=['POST'])
def update_service(name_or_id):
    """
    Update a service
    ---
    parameters:
      - name: name_or_id
        in: path
        type: string
        required: true
      - name: body
        in: body
        schema:
          type: object
          properties:
            image:
              type: string
    responses:
      200:
        description: Success
    """
    image = optional_json_body().get('image')
    if image is not None and (not isinstance(image, str) or not image.strip()):
        raise ApiError(422, "image must be a non-empty string")
    ServiceClass.update_service(name_or_id, image)
    return jsonify({"status": "success"})

@app.route('/service/<name_or_id>/scale/<int:num>', methods=['POST'])
def scale_service(name_or_id, num):
    """
    Scale a service
    ---
    parameters:
      - name: name_or_id
        in: path
        type: string
        required: true
      - name: num
        in: path
        type: integer
        required: true
    responses:
      200:
        description: Success
    """
    if num < 0:
        raise ApiError(422, "replica count must be non-negative")
    ServiceClass.scale_service(name_or_id, num)
    return jsonify({"status": "success"})

@app.route('/service/<name_or_id>/pull', methods=['POST'])
def force_pull_update(name_or_id):
    """
    Force pull update for a service
    ---
    parameters:
      - name: name_or_id
        in: path
        type: string
        required: true
    responses:
      200:
        description: Success
    """
    ServiceClass.force_pull_update(name_or_id)
    return jsonify({"status": "success"})

@app.route('/node', methods=['GET'])
def get_nodes():
    """
    List all nodes
    ---
    responses:
      200:
        description: A list of nodes
    """
    return jsonify(NodeClass.list_nodes())

@app.route('/node/<name_or_id>', methods=['POST'])
def update_node(name_or_id):
    """
    Update node availability
    ---
    parameters:
      - name: name_or_id
        in: path
        type: string
        required: true
      - name: body
        in: body
        schema:
          type: object
          properties:
            availability:
              type: string
    responses:
      200:
        description: Success
    """
    availability = optional_json_body().get('availability')
    if availability not in {'active', 'pause', 'drain'}:
        raise ApiError(422, "availability must be active, pause, or drain")
    NodeClass.update_node(name_or_id, availability)
    return jsonify({"status": "success"})

@app.route('/node/<node_id>/label', methods=['POST'])
def add_node_label(node_id):
    """
    Add/Update node label
    ---
    parameters:
      - name: node_id
        in: path
        type: string
        required: true
      - name: body
        in: body
        schema:
          type: object
          properties:
            key:
              type: string
            value:
              type: string
    responses:
      200:
        description: Success
    """
    data = optional_json_body()
    key = data.get('key')
    value = data.get('value')
    if not isinstance(key, str) or not key or not isinstance(value, str) or not value:
        raise ApiError(422, "key and value must be non-empty strings")
    NodeClass.add_label(node_id, key, value)
    return jsonify({"status": "success"})

@app.route('/node/<node_id>/label/<key>', methods=['DELETE'])
def delete_node_label(node_id, key):
    """
    Delete node label
    ---
    parameters:
      - name: node_id
        in: path
        type: string
        required: true
      - name: key
        in: path
        type: string
        required: true
    responses:
      200:
        description: Success
    """
    NodeClass.remove_label(node_id, key)
    return jsonify({"status": "success"})


@app.route('/stack', methods=['GET'])
def list_stacks():
    """
    List all stacks
    ---
    responses:
      200:
        description: A list of stacks
    """
    return jsonify(StackClass.list_stacks())

@app.route('/stack/<name>', methods=['DELETE'])
def delete_stack(name):
    """
    Delete a stack
    ---
    parameters:
      - name: name
        in: path
        type: string
        required: true
    responses:
      200:
        description: Success
    """
    StackClass.delete_stack(name)
    return jsonify({"status": "success"})

@app.route('/stack/<name>', methods=['POST'])
def deploy_stack(name):
    """
    Deploy a stack (now synchronous with validation)
    ---
    parameters:
      - name: name
        in: path
        type: string
        required: true
    responses:
      200:
        description: Success
    """
    if not request.data:
        raise ApiError(400, "Empty compose YAML")
    compose_yaml = request.data.decode('utf-8')
    StackClass.deploy_stack(name, compose_yaml)
    return jsonify({"status": "success"})

@app.route('/', methods=['GET'])
def index():
    return app.send_static_file('index.html')


@app.route('/healthz', methods=['GET'])
def healthz():
    get_docker_client().ping()
    return jsonify({"status": "ok"})

def main():
    app.run(host='0.0.0.0', port=5000)


if __name__ == '__main__':
    main()
