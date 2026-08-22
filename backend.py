import os
import json
import logging
import docker
import subprocess
import yaml
import tempfile
import threading
from flask import Flask, jsonify, request
from flasgger import Swagger

# Set Timezone
os.environ['TZ'] = os.getenv('TZ', 'UTC')

app = Flask(__name__)
swagger = Swagger(app)
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Assumes /var/run/docker.sock is mounted
client = docker.from_env()

class ServiceClass:
    @staticmethod
    def list_services():
        logger.debug("Listing all services")
        try:
            services = client.services.list()
            result = []
            for svc in services:
                mode = svc.attrs.get('Spec', {}).get('Mode', {})
                if 'Replicated' in mode:
                    desired = mode['Replicated'].get('Replicas', 0)
                else:
                    desired = len(client.nodes.list()) # For Global, desired = number of nodes

                tasks = svc.tasks()
                running_tasks = [t for t in tasks if t['Status']['State'] == 'running']
                running = len(running_tasks)

                # Get node hostnames for running tasks
                node_hostnames = []
                for t in running_tasks:
                    try:
                        node_id = t['NodeID']
                        node = client.nodes.get(node_id)
                        hostname = node.attrs['Description']['Hostname']
                        if hostname not in node_hostnames:
                            node_hostnames.append(hostname)
                    except Exception as e:
                        logger.error(f"Error getting node for task {t['ID']}: {e}")

                image_ref = svc.attrs.get('Spec', {}).get('TaskTemplate', {}).get('ContainerSpec', {}).get('Image', '')
                
                image_digest = ""
                if "@" in image_ref:
                    image_digest = image_ref.split("@", 1)[1]

                result.append({
                    "name": svc.name,
                    "image": image_ref,
                    "image_digest": image_digest,
                    "replicas": {"desired": desired, "running": running},
                    "mode": 'Replicated' if 'Replicated' in mode else 'Global',
                    "nodes": node_hostnames
                })
            return result
        except Exception as e:
            logger.error(f"Error listing services: {e}")
            return []

    @staticmethod
    def get_service_tasks(name_or_id):
        logger.debug(f"Getting tasks for service: {name_or_id}")
        try:
            svc = client.services.get(name_or_id)
            tasks = svc.tasks()
            result = []
            for t in tasks:
                node = client.nodes.get(t['NodeID'])
                result.append({
                    "id": t['ID'],
                    "node": node.attrs['Description']['Hostname'],
                    "status": t['Status']['State'],
                    "timestamp": t['Status']['Timestamp']
                })
            return sorted(result, key=lambda x: x['timestamp'], reverse=True)
        except Exception as e:
            logger.error(f"Error getting service tasks: {e}")
            return []

    @staticmethod
    def delete_service(name_or_id):
        logger.info(f"Deleting service: {name_or_id}")
        try:
            svc = client.services.get(name_or_id)
            svc.remove()
            return True
        except Exception as e:
            logger.error(f"Error deleting service: {e}")
            return False

    @staticmethod
    def rollback_service(name_or_id):
        logger.info(f"Rolling back service: {name_or_id}")
        try:
            svc = client.services.get(name_or_id)
            # Rollback logic via update with rollback config
            svc.update(rollback='previous')
            return True
        except Exception as e:
            logger.error(f"Error rolling back service: {e}")
            return False

    @staticmethod
    def update_service(name_or_id, image=None):
        try:
            svc = client.services.get(name_or_id)
            if image:
                logger.info(f"Updating service {name_or_id} with image {image}")
                return ServiceClass.force_pull_update(name_or_id, image)
            else:
                logger.info(f"Updating service: {name_or_id}")
                svc.update(force_update=True)
            return True
        except Exception as e:
            logger.error(f"Error updating service: {e}")
            return False

    @staticmethod
    def scale_service(name_or_id, num):
        logger.info(f"Scaling service: {name_or_id} to {num} replicas")
        try:
            svc = client.services.get(name_or_id)
            svc.scale(num)
            return True
        except Exception as e:
            logger.error(f"Error scaling service: {e}")
            return False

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
            digest = json.loads(result.stdout).get("Descriptor", {}).get("digest")
            if not digest or not digest.startswith("sha256:"):
                logger.error("Registry did not return a manifest digest for image %s", image)
                return None
            return digest
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, json.JSONDecodeError) as e:
            stderr = getattr(e, "stderr", "") or ""
            logger.error("Error getting registry manifest digest for %s: %s %s", image, e, stderr.strip())
            return None

    @staticmethod
    def force_pull_update(name_or_id, image=None):
        logger.info(f"Force pulling update for service: {name_or_id}")
        try:
            svc = client.services.get(name_or_id)
            current_image = svc.attrs.get('Spec', {}).get('TaskTemplate', {}).get('ContainerSpec', {}).get('Image', '')
            if image and "@" in image:
                logger.info("Updating service %s with supplied digest-pinned image %s", name_or_id, image)
                svc.update(image=image)
                return True

            image = (image or current_image).split("@", 1)[0]
            if not image:
                logger.error("Service %s has no image reference", name_or_id)
                return False
            
            new_digest = ServiceClass._get_image_digest(image)
            
            if not new_digest:
                logger.error("Could not determine new image digest")
                return False

            # A manifest digest, unlike a local image ID, is a valid immutable
            # service image reference. Swarm pulls it on the target nodes.
            logger.info(f"Updating service {name_or_id} with digest {new_digest}")
            svc.update(image=f"{image}@{new_digest}")
            
            return True
        except Exception as e:
            logger.error(f"Error force pulling update: {e}")
            return False

class NodeClass:
    @staticmethod
    def list_nodes():
        logger.debug("Listing all nodes")
        try:
            nodes = client.nodes.list()
            result = []
            for node in nodes:
                result.append({
                    "id": node.id,
                    "hostname": node.attrs['Description']['Hostname'],
                    "status": node.attrs['Status']['State'],
                    "availability": node.attrs['Spec']['Availability'],
                    "labels": node.attrs['Spec'].get('Labels', {})
                })
            return result
        except Exception as e:
            logger.error(f"Error listing nodes: {e}")
            return []

    @staticmethod
    def update_node(name_or_id, availability):
        logger.info(f"Updating node {name_or_id} to {availability}")
        try:
            node = client.nodes.get(name_or_id)
            node.update(node_spec={
                "Role": node.attrs['Spec']['Role'],
                "Availability": availability,
                "Labels": node.attrs['Spec'].get('Labels', {})
            })
            return True
        except Exception as e:
            logger.error(f"Error updating node {name_or_id}: {e}")
            return False

    @staticmethod
    def add_label(node_id, key, value):
        logger.info(f"Adding label {key}={value} to node {node_id}")
        try:
            node = client.nodes.get(node_id)
            labels = node.attrs.get('Spec', {}).get('Labels', {}).copy()
            labels[key] = value
            node.update(node_spec={
                "Role": node.attrs['Spec']['Role'],
                "Availability": node.attrs['Spec']['Availability'],
                "Labels": labels
            })
            return True
        except Exception as e:
            logger.error(f"Error adding label to node {node_id}: {e}")
            return False

    @staticmethod
    def remove_label(node_id, key):
        logger.info(f"Removing label {key} from node {node_id}")
        try:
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
        except Exception as e:
            logger.error(f"Error removing label from node {node_id}: {e}")
            return False

class StackClass:
    @staticmethod
    def list_stacks():
        logger.debug("Listing all stacks")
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
        try:
            # Removes all services in the namespace
            for svc in client.services.list(filters={'label': f'com.docker.stack.namespace={name}'}):
                svc.remove()
            return True
        except Exception as e:
            logger.error(f"Error deleting stack {name}: {e}")
            return False

    @staticmethod
    def _async_deploy(name, compose_yaml):
        logger.info(f"Deploying stack: {name}")
        try:
            with tempfile.NamedTemporaryFile(mode='w', suffix='.yml', delete=False) as tmp:
                tmp.write(compose_yaml)
                tmp_path = tmp.name
            
            subprocess.run(["/usr/bin/docker", "stack", "deploy", "--detach=true", "-c", tmp_path, name], check=True)
            os.remove(tmp_path)
            logger.info(f"Stack {name} deployed successfully.")
        except Exception as e:
            logger.error(f"Error deploying stack {name}: {e}")

    @staticmethod
    def deploy_stack(name, compose_yaml):
        logger.info(f"Queuing deployment for stack: {name}")
        # Fire and forget
        thread = threading.Thread(target=StackClass._async_deploy, args=(name, compose_yaml))
        thread.start()
        return True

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
    if ServiceClass.delete_service(name_or_id):
        return jsonify({"status": "success"})
    return jsonify({"status": "error", "message": "Failed to delete"}), 500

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
    if ServiceClass.rollback_service(name_or_id):
        return jsonify({"status": "success"})
    return jsonify({"status": "error", "message": "Failed to rollback"}), 500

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
    image = request.json.get('image')
    if ServiceClass.update_service(name_or_id, image):
        return jsonify({"status": "success"})
    return jsonify({"status": "error", "message": "Failed to update"}), 500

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
    if ServiceClass.scale_service(name_or_id, num):
        return jsonify({"status": "success"})
    return jsonify({"status": "error", "message": "Failed to scale"}), 500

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
    if ServiceClass.force_pull_update(name_or_id):
        return jsonify({"status": "success"})
    return jsonify({"status": "error", "message": "Failed to force pull"}), 500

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
    availability = request.json.get('availability')
    if NodeClass.update_node(name_or_id, availability):
        return jsonify({"status": "success"})
    return jsonify({"status": "error", "message": "Failed to update node"}), 500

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
    data = request.json
    key = data.get('key')
    value = data.get('value')
    if NodeClass.add_label(node_id, key, value):
        return jsonify({"status": "success"})
    return jsonify({"status": "error", "message": "Failed to add label"}), 500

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
    if NodeClass.remove_label(node_id, key):
        return jsonify({"status": "success"})
    return jsonify({"status": "error", "message": "Failed to delete label"}), 500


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
    if StackClass.delete_stack(name):
        return jsonify({"status": "success"})
    return jsonify({"status": "error", "message": "Failed to delete stack"}), 500

@app.route('/stack/<name>', methods=['POST'])
def deploy_stack(name):
    """
    Deploy a stack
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
    compose_yaml = request.data.decode('utf-8')
    if StackClass.deploy_stack(name, compose_yaml):
        return jsonify({"status": "success"})
    return jsonify({"status": "error", "message": "Failed to deploy stack"}), 500

@app.route('/', methods=['GET'])
def index():
    return app.send_static_file('index.html')

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000)
