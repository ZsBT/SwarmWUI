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

# Registry authentication support: optional mount at /app/registry.json
# Expected format is Docker config.json style:
#   {"auths": {"my.registry.com": {"auth": "<base64 user:pass>"}, ...}}
# or legacy {"auths": {"my.registry.com": {"username": "...", "password": "..."}}}
REGISTRY_JSON_PATH = os.getenv("REGISTRY_JSON_PATH", "/app/registry.json")
_REGISTRY_CLI_CONFIG_DIR = "/tmp/registry-docker-config"


def _registry_json_path():
    return os.getenv("REGISTRY_JSON_PATH", REGISTRY_JSON_PATH)


def _load_registry_raw():
    """Load raw JSON from registry json path if it exists. Returns dict or None."""
    path = _registry_json_path()
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            logger.warning("Registry config %s is not a JSON object", path)
            return None
        return data
    except json.JSONDecodeError as e:
        logger.warning("Registry config %s is not valid JSON: %s", path, e)
        return None
    except OSError as e:
        logger.warning("Cannot read registry config %s: %s", path, e)
        return None


def _prepare_cli_docker_config():
    """Ensure DOCKER_CONFIG dir contains a config.json copy of registry.json.

    Docker CLI (manifest inspect, stack deploy) reads $DOCKER_CONFIG/config.json
    or ~/.docker/config.json. Swarmpy mounts private registry creds at
    /app/registry.json, so we mirror it to a DOCKER_CONFIG location.
    Returns the config dir path or None.
    """
    raw = _load_registry_raw()
    if raw is None:
        return None
    try:
        os.makedirs(_REGISTRY_CLI_CONFIG_DIR, exist_ok=True)
        cfg_path = os.path.join(_REGISTRY_CLI_CONFIG_DIR, "config.json")
        # Write atomically to avoid half-written reads
        tmp = cfg_path + ".tmp"
        with open(tmp, "w") as out:
            json.dump(raw, out)
        os.replace(tmp, cfg_path)
        return _REGISTRY_CLI_CONFIG_DIR
    except Exception as e:
        logger.warning("Failed to prepare CLI docker config from %s: %s", _registry_json_path(), e)
        return None


def _docker_cli_env():
    """Environment for docker CLI subprocesses with registry auth if available."""
    env = os.environ.copy()
    cfg_dir = _prepare_cli_docker_config()
    if cfg_dir:
        env["DOCKER_CONFIG"] = cfg_dir
    return env


def _inject_registry_auth(client):
    """Inject credentials from registry json into a docker client.

    Uses docker.auth.AuthConfig tolerant parsing: invalid base64 entries are
    skipped with a warning so one bad registry does not break the rest.
    Merged into api_client._auth_configs so ServiceApiMixin.update_service
    automatically sends X-Registry-Auth.
    """
    raw = _load_registry_raw()
    if raw is None:
        return
    path = _registry_json_path()
    # Normalize: file may be {"auths": {...}} or just a flat map of
    # registries without the outer wrapper (be tolerant).
    if "auths" not in raw and "credsStore" not in raw and "credHelpers" not in raw:
        maybe = {}
        for k, v in raw.items():
            if isinstance(v, dict) and any(x in v for x in ("auth", "username", "password", "identitytoken", "email")):
                maybe[k] = v
        if maybe:
            raw = {"auths": maybe}
        else:
            logger.debug("No auths section in %s", path)
            return
    # Collect valid auths tolerantly (skip entries with invalid base64)
    auths_in = raw.get("auths", {}) if isinstance(raw.get("auths"), dict) else {}
    valid_auths = {}
    for reg, entry in list(auths_in.items()):
        if not isinstance(entry, dict):
            logger.warning("Ignoring non-object auth entry for %s in %s", reg, path)
            continue
        if "identitytoken" in entry:
            valid_auths[reg] = {"IdentityToken": entry["identitytoken"]}
            continue
        if "auth" in entry:
            auth_str = entry.get("auth") or ""
            # auth should be base64(user:pass) without whitespace
            cleaned = "".join(str(auth_str).split())
            if not cleaned:
                logger.warning("Empty auth for %s in %s", reg, path)
                continue
            try:
                # Pad to multiple of 4 for tolerant decode; docker's decode_auth
                # uses standard base64 and will error on mod-1 lengths, so we
                # handle missing padding explicitly.
                pad = len(cleaned) % 4
                if pad:
                    # Length mod 1 is never valid base64; will still fail and be skipped
                    cleaned_padded = cleaned + ("=" * (4 - pad))
                else:
                    cleaned_padded = cleaned
                # Use docker's helper to split into username/password
                username, password = docker.auth.decode_auth(cleaned_padded)
                valid_auths[reg] = {
                    "username": username,
                    "password": password,
                    "email": entry.get("email"),
                    "serveraddress": reg,
                }
            except Exception as e:
                # If cleaned_padded still invalid (e.g. mod-1), try original
                # without our padding to give docker's own error message
                try:
                    username, password = docker.auth.decode_auth(cleaned)
                    valid_auths[reg] = {
                        "username": username,
                        "password": password,
                        "email": entry.get("email"),
                        "serveraddress": reg,
                    }
                except Exception as e2:
                    logger.warning("Skipping invalid auth for %s in %s: %s", reg, path, e2)
                    continue
        elif "username" in entry:
            valid_auths[reg] = {
                "username": entry.get("username"),
                "password": entry.get("password"),
                "email": entry.get("email"),
                "serveraddress": reg,
            }
        else:
            logger.debug("Auth entry for %s has no auth/username, skipping", reg)
            continue
    if not valid_auths and not raw.get("credsStore") and not raw.get("credHelpers"):
        logger.warning("No valid auth entries in %s", path)
        return
    # Build an AuthConfig from valid entries (already decoded)
    try:
        # Preserve credsStore/credHelpers if present
        cfg_dict = {"auths": valid_auths}
        if raw.get("credsStore"):
            cfg_dict["credsStore"] = raw["credsStore"]
        if raw.get("credHelpers"):
            cfg_dict["credHelpers"] = raw["credHelpers"]
        new_cfg = docker.auth.AuthConfig(cfg_dict, credstore_env=getattr(getattr(client, "api", client), "credstore_env", None))
        # AuthConfig stores decoded entries directly; ensure 'auths' holds our dict
        # (AuthConfig.__init__ just stores the dict as-is, no re-parse)
        api = getattr(client, "api", client)
        existing = getattr(api, "_auth_configs", None)
        if existing is None or getattr(existing, "is_empty", False):
            # Start from filesystem defaults then merge (preserves ~/.docker/config.json)
            try:
                default_cfg = docker.auth.load_config(credstore_env=getattr(api, "credstore_env", None))
                if default_cfg and not default_cfg.is_empty:
                    existing = default_cfg
                else:
                    existing = docker.auth.AuthConfig({}, credstore_env=getattr(api, "credstore_env", None))
            except Exception:
                existing = docker.auth.AuthConfig({}, credstore_env=getattr(api, "credstore_env", None))
            api._auth_configs = existing
        # Merge valid entries into existing
        if "auths" not in existing:
            existing["auths"] = {}
        for reg, val in valid_auths.items():
            existing["auths"][reg] = val
            # Also store hostname variant for lookups that strip https?
            # docker's resolve does convert_to_hostname, so store both forms helps
            host = docker.auth.convert_to_hostname(reg)
            if host != reg:
                existing["auths"][host] = val
        if cfg_dict.get("credsStore"):
            existing["credsStore"] = cfg_dict["credsStore"]
        if cfg_dict.get("credHelpers"):
            ch = existing.get("credHelpers") or {}
            ch.update(cfg_dict["credHelpers"])
            existing["credHelpers"] = ch
        logger.info("Loaded registry auth for %s from %s", ", ".join(sorted(valid_auths.keys())), path)
    except Exception as e:
        logger.warning("Failed to inject registry auth from %s: %s", path, e)


# Patch docker auth header lookup to be tolerant of :port variants
# e.g. auth stored for "localhost" should also match "localhost:5000"
_original_get_config_header = docker.auth.get_config_header

def _patched_get_config_header(client, registry):
    try:
        hdr = _original_get_config_header(client, registry)
        if hdr:
            return hdr
    except Exception:
        # Original may fail for DockerClient wrapper without _auth_configs
        pass
    if not registry:
        return None
    try:
        # Find the AuthConfig object (client may be APIClient or DockerClient)
        auths = None
        for obj in (client, getattr(client, "api", None)):
            if obj is None:
                continue
            cand = getattr(obj, "_auth_configs", None)
            # cand may be a MagicMock in tests; treat MagicMock as not real
            # Real AuthConfig has 'is_empty' property and dict behaviour
            if cand is not None and hasattr(cand, "is_empty"):
                # Distinguish MagicMock (which has is_empty as MagicMock) from real
                # by checking if is_empty is a bool property vs MagicMock
                try:
                    is_empty_val = cand.is_empty
                    # Real is_empty is bool
                    if isinstance(is_empty_val, bool):
                        if not is_empty_val:
                            auths = cand
                            break
                        else:
                            # empty but still a valid object, keep looking
                            if auths is None:
                                auths = cand
                    else:
                        # MagicMock case - ignore
                        continue
                except Exception:
                    continue
            elif isinstance(cand, dict) and cand.get("auths"):
                auths = cand
                break
        if auths is None or getattr(auths, "is_empty", True):
            return None
        auth_dict = auths.get("auths", {}) if isinstance(auths, dict) else getattr(auths, "auths", {})
        if ":" in registry:
            host = registry.split(":", 1)[0]
            for cand in (host, docker.auth.convert_to_hostname(host)):
                cfg = auth_dict.get(cand)
                if cfg:
                    cfg_copy = dict(cfg)
                    cfg_copy["serveraddress"] = registry
                    return docker.auth.encode_header(cfg_copy)
            reg_host = docker.auth.convert_to_hostname(host)
            for key, cfg in auth_dict.items():
                key_host = key.split(":", 1)[0] if ":" in key else key
                if docker.auth.convert_to_hostname(key_host) == reg_host:
                    cfg_copy = dict(cfg)
                    cfg_copy["serveraddress"] = registry
                    return docker.auth.encode_header(cfg_copy)
        else:
            reg_host = docker.auth.convert_to_hostname(registry)
            for key, cfg in auth_dict.items():
                if ":" in key:
                    key_host = key.split(":", 1)[0]
                    if docker.auth.convert_to_hostname(key_host) == reg_host:
                        cfg_copy = dict(cfg)
                        cfg_copy["serveraddress"] = registry
                        return docker.auth.encode_header(cfg_copy)
    except Exception as e:
        logger.debug("Patched auth lookup fallback failed for %s: %s", registry, e)
    return None

docker.auth.get_config_header = _patched_get_config_header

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
            # Inject private registry auth from /app/registry.json if present
            try:
                _inject_registry_auth(client)
            except Exception as e:
                logger.debug("Registry auth injection failed: %s", e)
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
    if _client is None:
        _client = get_client()
        return _client
    try:
        if not _client.ping():
            _client = get_client()
            return _client
    except Exception:
        _client = get_client()
        return _client
    # Refresh auth if registry.json was mounted after startup
    try:
        _inject_registry_auth(_client)
    except Exception:
        pass
    # Ensure CLI config is up to date for subprocesses
    try:
        _prepare_cli_docker_config()
    except Exception:
        pass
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
        try:
            _inject_registry_auth(client)
        except Exception:
            pass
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
            # Include X-Registry-Auth for private registries if PreviousSpec
            # image matches a registry in /app/registry.json
            headers = {'Content-Type': 'application/json'}
            try:
                prev_image = prev_spec.get('TaskTemplate', {}).get('ContainerSpec', {}).get('Image', '')
                if prev_image:
                    registry, _ = docker.auth.resolve_repository_name(prev_image)
                    hdr = docker.auth.get_config_header(client.api, registry)
                    if hdr:
                        # docker SDK expects base64url-encoded JSON; handle bytes/str
                        headers['X-Registry-Auth'] = hdr.decode('utf-8') if isinstance(hdr, (bytes, bytearray)) else str(hdr)
            except Exception:
                pass
            # Body must be valid ServiceSpec (PreviousSpec) per spec required:true
            resp = client.api._post(
                url,
                params={'version': version, 'rollback': 'previous'},
                data=json.dumps(prev_spec),
                headers=headers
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
        try:
            _inject_registry_auth(client)
        except Exception:
            pass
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
        """Return the registry manifest digest for an image reference.

        If /app/registry.json is mounted, Docker CLI is invoked with
        DOCKER_CONFIG pointing at a mirrored config.json so private
        registries can be inspected without a manual docker login.
        """
        try:
            result = subprocess.run(
                ["/usr/bin/docker", "manifest", "inspect", "--verbose", image],
                capture_output=True,
                text=True,
                check=True,
                timeout=30,
                env=_docker_cli_env(),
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
        # Ensure registry auth is current (covers mount after startup)
        try:
            _inject_registry_auth(client)
        except Exception:
            pass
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
                env=_docker_cli_env(),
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
