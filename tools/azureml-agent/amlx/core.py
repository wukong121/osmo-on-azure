"""Azure ML operations used by both the CLI and the MCP server. Every function returns plain
JSON-serializable data (dicts / lists), so agents and humans see the same results."""

from __future__ import annotations

import functools
import os
import tempfile
import time
from pathlib import Path
from typing import Any

from . import config

ACTIVE = {"NotStarted", "Queued", "Preparing", "Provisioning", "Starting", "Running", "Finalizing",
          "CancelRequested"}
DONE = {"Completed", "Failed", "Canceled", "NotResponding", "Paused"}


# --------------------------------------------------------------------------- clients

@functools.lru_cache(maxsize=1)
def client():
    from azure.ai.ml import MLClient
    from azure.identity import DefaultAzureCredential

    cfg = config.load()
    config.require(cfg, "subscription_id", "resource_group", "workspace")
    return MLClient(DefaultAzureCredential(exclude_interactive_browser_credential=True),
                    subscription_id=cfg["subscription_id"], resource_group_name=cfg["resource_group"],
                    workspace_name=cfg["workspace"])


@functools.lru_cache(maxsize=1)
def mlflow_client():
    import mlflow
    from mlflow.tracking import MlflowClient

    mlflow.set_tracking_uri(client().workspaces.get(client().workspace_name).mlflow_tracking_uri)
    return MlflowClient()


def _status(s) -> str | None:
    """JobStatus enum or string -> "Running", "Completed", ..."""
    if s is None:
        return None
    s = str(getattr(s, "value", s))
    return s.split(".")[-1].title().replace("_", "") if s.startswith("JobStatus.") else s


def _job_summary(j) -> dict:
    props = getattr(j, "creation_context", None)
    return {
        "name": j.name,
        "display_name": getattr(j, "display_name", None),
        "status": _status(j.status),
        "experiment": getattr(j, "experiment_name", None),
        "compute": getattr(j, "compute", None),
        "type": getattr(j, "type", None),
        "created": str(props.created_at) if props and props.created_at else None,
        "studio_url": getattr(j, "studio_url", None),
        "tags": dict(getattr(j, "tags", None) or {}),
    }


def _environment(image: str | None, environment: str | None):
    from azure.ai.ml.entities import Environment

    if environment:
        return environment if (":" in environment or "@" in environment) else f"{environment}@latest"
    if not image:
        raise ValueError("give an environment (name[:version]) or a container image")
    return Environment(image=image)


def _inputs(data: dict[str, str] | None) -> dict:
    """{"name": "asset[:version]" | "azureml://..." | "https://..."} -> read-only mounted inputs."""
    from azure.ai.ml import Input

    out = {}
    for key, ref in (data or {}).items():
        path = ref if "://" in ref or ref.startswith("azureml:") else f"azureml:{ref}"
        if path.startswith("azureml:") and "://" not in path and ":" not in path[len("azureml:"):]:
            path += "@latest"
        out[key] = Input(type="uri_folder", path=path, mode="ro_mount")
    return out


# --------------------------------------------------------------------------- workspace / capacity

def status() -> dict:
    """Workspace, computes (with instance types and active jobs) and the configured defaults."""
    c = client()
    cfg = config.load()
    ws = c.workspaces.get(c.workspace_name)
    active: dict[str, list[str]] = {}
    for i, j in enumerate(c.jobs.list()):
        if _status(j.status) in ACTIVE:
            active.setdefault(getattr(j, "compute", None) or "?", []).append(f"{j.name} ({_status(j.status)})")
        if i >= 100:
            break
    computes = []
    for listed in c.compute.list():
        comp = c.compute.get(listed.name)  # the list omits instance types
        props = getattr(comp, "properties", None) or {}
        types = {}
        for name, it in (props.get("instanceTypes") or {}).items():
            lim = (it.get("resources") or {}).get("limits") or {}
            types[name] = {"gpu": lim.get("nvidia.com/gpu") or 0, "cpu": lim.get("cpu"), "memory": lim.get("memory")}
        computes.append({
            "name": comp.name,
            "type": comp.type,
            "state": str(getattr(comp, "provisioning_state", "")).split(".")[-1].title(),
            "kind": props.get("underlyingClusterType"),
            "instance_types": types or None,
            "default_instance_type": props.get("defaultInstanceType"),
            "active_jobs": active.get(comp.name, []),
        })
    return {
        "workspace": ws.name, "location": ws.location, "resource_group": c.resource_group_name,
        "studio": f"https://ml.azure.com/?wsid={ws.id}",
        "defaults": {k: cfg.get(k) for k in ("compute", "instance_type", "image", "experiment")},
        "computes": computes,
    }


# --------------------------------------------------------------------------- dev containers

def _services(ssh_key: str | None, tensorboard_dir: str | None) -> dict:
    from azure.ai.ml.entities import (JupyterLabJobService, SshJobService, TensorBoardJobService,
                                      VsCodeJobService)

    services: dict[str, Any] = {"jupyter": JupyterLabJobService(), "vscode": VsCodeJobService()}
    if ssh_key:
        keys = []  # comma-separated public key files or literal keys (e.g. dev box + laptop)
        for item in [k.strip() for k in ssh_key.split(",") if k.strip()]:
            f = Path(os.path.expanduser(item))
            keys.append(f.read_text().strip() if f.exists() else item)
        services["ssh"] = SshJobService(ssh_public_keys="\n".join(keys))
    if tensorboard_dir:
        services["tensorboard"] = TensorBoardJobService(log_dir=tensorboard_dir)
    return services


def dev_start(name: str | None = None, hours: float = 8, code: str | None = None, image: str | None = None,
              environment: str | None = None, compute: str | None = None, instance_type: str | None = None,
              data: dict[str, str] | None = None, setup: str | None = None, ssh_key: str | None = None,
              tensorboard_dir: str | None = None, wait: bool = True, timeout: int = 900) -> dict:
    """Start a dev container: an interactive job that keeps a GPU container running for `hours` with
    JupyterLab, VS Code (browser / desktop), SSH and optionally TensorBoard. Data assets are mounted
    read-only under ${{inputs.<name>}}; `code` (a local folder) is uploaded as the working directory;
    anything written to ./outputs is kept with the job."""
    from azure.ai.ml import command
    from azure.ai.ml.entities import JobResourceConfiguration

    cfg = config.load()
    compute = compute or cfg.get("compute")
    config.require({"compute": compute}, "compute")
    keep = f"sleep {int(hours * 3600)}"
    # SSH sessions (user azureuser = uid 0, HOME=/root) start without the job's environment: link the
    # working directory to ~/work and each mounted data asset to ~/work/inputs/<name>
    links = ["mkdir -p /home/azureuser inputs", 'ln -sfn "$PWD" /home/azureuser/work', 'ln -sfn "$PWD" /root/work']
    links += [f"ln -sfn ${{{{inputs.{k}}}}} inputs/{k}" for k in (data or {})]
    prelude = " && ".join(links)
    cmd = f"{prelude} ; ({setup}) ; {keep}" if setup else f"{prelude} ; {keep}"
    job = command(
        command=cmd,
        code=code,
        environment=_environment(image or cfg.get("image"), environment),
        compute=compute,
        inputs=_inputs(data),
        experiment_name="dev-containers",
        display_name=name or f"dev-{time.strftime('%m%d-%H%M')}",
        tags={"amlx": "dev-container", "hours": str(hours)},
        services=_services(ssh_key or cfg.get("ssh_public_key"), tensorboard_dir),
    )
    it = instance_type or cfg.get("instance_type")
    if it:
        job.resources = JobResourceConfiguration(instance_type=it)
    created = client().jobs.create_or_update(job)
    out = _job_summary(created)
    if wait:
        out.update(dev_connect(created.name, timeout=timeout))
    return out


def dev_connect(name: str, timeout: int = 0) -> dict:
    """Connection details of a running dev container (waits up to `timeout` seconds for it to run)."""
    c = client()
    deadline = time.time() + timeout
    while True:
        j = c.jobs.get(name)
        if _status(j.status) == "Running" or _status(j.status) in DONE or time.time() >= deadline:
            break
        time.sleep(10)
    out: dict[str, Any] = {"name": name, "status": _status(j.status)}
    if _status(j.status) != "Running":
        out["hint"] = "not running yet: check again with dev_connect / `amlx dev connect`"
        return out
    services = {}
    for _ in range(12):  # endpoints appear a little after the job starts running
        try:
            raw = c.jobs.show_services(name, node_index=0) or {}
        except Exception:  # noqa: BLE001
            raw = {}
        services = {k: {"type": getattr(v, "type", None), "endpoint": getattr(v, "endpoint", None),
                        "status": getattr(v, "status", None)} for k, v in raw.items()}
        if services and all(s["endpoint"] or k == "ssh" for k, s in services.items()):
            break
        time.sleep(10)
    out["services"] = services
    if "ssh" in services:
        out["ssh"] = (f"az ml job connect-ssh --name {name} -g {c.resource_group_name} -w {c.workspace_name} "
                      f"--private-key-file-path ~/.ssh/id_rsa")
        out["vscode_remote_ssh"] = ("amlx dev ssh-config " + name + " [--jump <host in the workspace network>] "
                                    "-> add to ~/.ssh/config, then VS Code: Remote-SSH: Connect to Host; "
                                    "code is in ~/work, data in ~/work/inputs")
        out["jupyterlab_over_ssh"] = f"amlx dev jupyter {name} -> forward the printed port (VS Code does it automatically)"
    out["note"] = ("browser / vscode:// endpoints need the workspace's network (private endpoint) and a sign-in "
                   "with the job owner's account; SSH (above) works from any machine through a jump host")
    return out


def _proxy_endpoint(name: str) -> str:
    raw = client().jobs.show_services(name, node_index=0) or {}
    for svc in raw.values():
        if getattr(svc, "type", None) == "SSH":
            ep = (getattr(svc, "properties", None) or {}).get("ProxyEndpoint")
            if ep:
                return ep
    raise ValueError(f"{name} has no running SSH service (start it with `amlx dev start`)")


def _connector() -> tuple[str, str]:
    """The Azure CLI python and the ml extension's SSH-over-websocket connector on this machine."""
    import glob
    import shutil

    conn = sorted(glob.glob(os.path.expanduser("~/.azure/cliextensions/ml/azext_mlv2/manual/custom/_ssh_connector.py")))
    if not conn:
        raise ValueError("Azure CLI ml extension not found (az extension add -n ml)")
    py = "/opt/az/bin/python3" if Path("/opt/az/bin/python3").exists() else (shutil.which("python3") or "python3")
    return py, conn[0]


def dev_ssh_config(name: str, jump: str | None = None, identity: str = "~/.ssh/id_rsa",
                   alias: str | None = None) -> dict:
    """An OpenSSH config block for a dev container, for VS Code Remote-SSH / ssh / scp. The connection is
    tunneled over the job's websocket proxy and authenticated with the Azure CLI login of the machine
    running the proxy (the job owner), so no browser sign-in is involved. `jump`: a host inside the
    workspace's network (with az login + the ml extension) to run the proxy on, for laptops outside it."""
    ep = _proxy_endpoint(name)
    py, conn = _connector()
    alias = alias or f"aml-{name}"
    proxy = f"{py} {conn} {ep}"
    if jump:
        proxy = f"ssh {jump} {proxy}"
    block = "\n".join([
        f"Host {alias}",
        f"    HostName {name}",
        "    User azureuser",
        f"    IdentityFile {identity}",
        f"    ProxyCommand {proxy}",
        "    ServerAliveInterval 30",
    ])
    return {"name": name, "alias": alias, "ssh_config": block,
            "usage": f"append to ~/.ssh/config; `ssh {alias}` or VS Code 'Remote-SSH: Connect to Host' -> {alias}, "
                     "open folder /home/azureuser/work",
            "note": "the laptop's public key must be one of the job's SSH keys (config ssh_public_key, comma-separated)"}


def dev_jupyter(name: str, port: int = 8888, host: str | None = None) -> dict:
    """Start JupyterLab inside the dev container, listening on localhost only (reachable only through
    the SSH tunnel), in ~/work. Uses the SSH host alias from `amlx dev ssh-config` (default
    aml-<name>; connect once interactively first to accept the container's host key)."""
    import subprocess

    host = host or f"aml-{name}"
    # setsid: detach from the SSH session, which would otherwise take the server down when it closes
    remote = (f"cd /home/azureuser/work && if ! curl -s -o /dev/null http://127.0.0.1:{port}/lab; then "
              f"setsid nohup jupyter lab --no-browser --ip=127.0.0.1 --port={port} --ServerApp.token= "
              f"--ServerApp.password= --allow-root > /tmp/jupyterlab.log 2>&1 < /dev/null & "
              f"for i in $(seq 1 30); do curl -s -o /dev/null http://127.0.0.1:{port}/lab && break; sleep 1; done; fi; "
              f"curl -s -o /dev/null -w 'jupyterlab http %{{http_code}}' http://127.0.0.1:{port}/lab")
    r = subprocess.run(["ssh", "-o", "BatchMode=yes", host, remote], capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"ssh {host} failed (add `amlx dev ssh-config {name}` to ~/.ssh/config and "
                           f"connect once with `ssh {host}`): {r.stderr.strip()[-400:]}")
    return {"name": name, "jupyterlab": f"http://localhost:{port}/lab", "listening": r.stdout.strip(),
            "forward": f"ssh -N -L {port}:127.0.0.1:{port} {host}   (or let VS Code Remote-SSH forward it)"}


def dev_list() -> list[dict]:
    return [d for d in list_jobs(limit=50, active_only=True) if d["tags"].get("amlx") == "dev-container"]


# --------------------------------------------------------------------------- jobs

def submit(command: str | None = None, code: str | None = None, image: str | None = None,
           environment: str | None = None, compute: str | None = None, instance_type: str | None = None,
           data: dict[str, str] | None = None, env: dict[str, str] | None = None,
           experiment: str | None = None, name: str | None = None, tags: dict[str, str] | None = None,
           yaml_file: str | None = None, set_values: dict[str, Any] | None = None,
           tensorboard_dir: str | None = None) -> dict:
    """Submit a training job: either from a job YAML (yaml_file, optional set_values overrides such as
    {"compute": "flex-h100"}), or from a command line + code folder + container image / environment."""
    from azure.ai.ml import command as command_job, load_job
    from azure.ai.ml.entities import JobResourceConfiguration

    cfg = config.load()
    if yaml_file:
        job = load_job(yaml_file, params_override=[{k: v} for k, v in (set_values or {}).items()])
        if compute:
            job.compute = compute
        if experiment:
            job.experiment_name = experiment
        if name:
            job.display_name = name
    else:
        if not command:
            raise ValueError("give a command or a job YAML file")
        job = command_job(
            command=command, code=code,
            environment=_environment(image or cfg.get("image"), environment),
            compute=compute or cfg.get("compute"), inputs=_inputs(data),
            environment_variables=env or {}, experiment_name=experiment or cfg.get("experiment"),
            display_name=name, tags=tags or {},
            services=_services(None, tensorboard_dir) if tensorboard_dir else None,
        )
        it = instance_type or cfg.get("instance_type")
        if it:
            job.resources = JobResourceConfiguration(instance_type=it)
    if tags:
        job.tags = {**(job.tags or {}), **tags}
    return _job_summary(client().jobs.create_or_update(job))


def job_status(name: str) -> dict:
    j = client().jobs.get(name)
    out = _job_summary(j)
    try:
        run = mlflow_client().get_run(name)
        out["start"] = run.info.start_time
        out["end"] = run.info.end_time
        out["latest_metrics"] = dict(run.data.metrics)
    except Exception:  # noqa: BLE001 - metrics are optional
        pass
    err = getattr(j, "error", None) or (getattr(j, "properties", None) or {}).get("error")
    if not err and out["status"] == "Failed":
        try:  # the run history keeps the failure reason (e.g. user error with the exit code)
            d = client().jobs._runs_operations.get_run_details(name)
            e = getattr(d, "error", None)
            err = getattr(getattr(e, "error", None), "message", None) or (str(e) if e else None)
        except Exception:  # noqa: BLE001
            pass
    if err:
        out["error"] = str(err)[:2000]
        out["hint"] = "read the tail of the log with job logs for the root cause"
    return out


def list_jobs(limit: int = 20, experiment: str | None = None, active_only: bool = False) -> list[dict]:
    out = []
    for i, j in enumerate(client().jobs.list()):
        if i >= 300:
            break
        if experiment and getattr(j, "experiment_name", None) != experiment:
            continue
        if active_only and _status(j.status) not in ACTIVE:
            continue
        out.append(_job_summary(j))
        if len(out) >= limit:
            break
    return out


def cancel(name: str) -> dict:
    client().jobs.begin_cancel(name)
    return {"name": name, "status": "CancelRequested"}


def logs(name: str, tail: int = 200, which: str = "std_log") -> dict:
    """Tail of the job's user log (user_logs/std_log*.txt). Read through the short-lived links the
    run history service hands out (the same source as `az ml job stream`), so it works while the job
    runs and needs no data-plane role on the workspace storage."""
    import urllib.request

    details = client().jobs._runs_operations.get_run_details(name)
    files = {k: v for k, v in (getattr(details, "log_files", None) or {}).items() if "user_logs" in k}
    picked = sorted(k for k in files if which in k)
    if not picked:
        return {"name": name, "log": None, "available": sorted(files),
                "hint": "no user log yet; logs appear shortly after the job starts running"}
    text = urllib.request.urlopen(files[picked[0]], timeout=60).read().decode(errors="replace")
    lines = text.splitlines()
    return {"name": name, "file": picked[0], "lines": len(lines), "log": "\n".join(lines[-tail:])}


def metrics(name: str, keys: list[str] | None = None, history: bool = False, points: int = 50) -> dict:
    """Latest metric values of a job (MLflow), optionally the (downsampled) history of given keys."""
    mc = mlflow_client()
    run = mc.get_run(name)
    latest = dict(run.data.metrics)
    if keys:
        latest = {k: v for k, v in latest.items() if any(x in k for x in keys)}
    out: dict[str, Any] = {"name": name, "latest": latest}
    if history:
        hist = {}
        for k in (latest if keys else list(latest)[:5]):
            h = mc.get_metric_history(name, k)
            stride = max(1, len(h) // points)
            hist[k] = [(m.step, round(m.value, 5)) for m in h[::stride]]
        out["history"] = hist
    return out


# --------------------------------------------------------------------------- assets

def register_model(job: str, path: str, model_name: str, description: str | None = None,
                   tags: dict[str, str] | None = None) -> dict:
    """Register a folder written by a job (relative to the job's outputs, e.g. "outputs/model") as a
    new version of model `model_name`, linked to the job (lineage)."""
    from azure.ai.ml.constants import AssetTypes
    from azure.ai.ml.entities import Model

    path = path.strip("/")
    m = client().models.create_or_update(Model(
        name=model_name, path=f"azureml://jobs/{job}/outputs/artifacts/paths/{path}/",
        type=AssetTypes.CUSTOM_MODEL, description=description,
        tags={**(tags or {}), "source_job": job}))
    return {"name": m.name, "version": m.version, "path": m.path, "tags": dict(m.tags or {})}


def list_assets(kind: str, limit: int = 30, include_curated: bool = False) -> list[dict]:
    """kind: data | models | environments. Environments: the workspace's own (custom images) unless
    include_curated (Azure ML's prebuilt "AzureML-*" environments)."""
    c = client()
    ops = {"data": c.data, "models": c.models, "environments": c.environments}[kind]
    out = []
    for a in ops.list():
        if a.name.startswith(("CliV2AnonymousEnvironment", "DefaultNcclEnvironment")):
            continue  # created implicitly for jobs that reference an image directly
        if kind == "environments" and not include_curated and a.name.startswith("AzureML-"):
            continue
        item = {"name": a.name, "latest_version": getattr(a, "latest_version", None) or getattr(a, "version", None)}
        if getattr(a, "description", None):
            item["description"] = a.description
        out.append(item)
        if len(out) >= limit:
            break
    return out


def create_environment(name: str, image: str, description: str | None = None) -> dict:
    from azure.ai.ml.entities import Environment

    e = client().environments.create_or_update(Environment(name=name, image=image, description=description))
    return {"name": e.name, "version": e.version, "image": e.image}


def _registry() -> str:
    ws = client().workspaces.get(client().workspace_name)
    if not ws.container_registry:
        raise ValueError("the workspace has no container registry (deploy/scripts/11-azureml-compute.sh workspace-acr)")
    return ws.container_registry.rstrip("/").split("/")[-1]


def _build_in_cluster(registry: str, repo_tag: str, context: str, timeout_min: int = 120) -> str:
    """kaniko Job in the Kubernetes cluster of the GPU compute (config key kubeconfig): the base
    image comes from its public registry, the result goes to the workspace ACR over its private
    endpoint, authenticated with the developer's short-lived ACR token (a temporary Secret)."""
    import base64
    import json
    import subprocess
    import uuid

    kcfg = config.load().get("kubeconfig")
    if not kcfg:  # never fall back to kubectl's current context: it may be a different cluster
        raise ValueError("builder=cluster needs the compute's kubeconfig: amlx init --kubeconfig <file> (or AMLX_KUBECONFIG)")
    kube = ["kubectl", "--kubeconfig", os.path.expanduser(kcfg)]
    ns, job = "amlx-builds", f"build-{uuid.uuid4().hex[:8]}"

    def k(*args, input_text: str | None = None, check: bool = True) -> str:
        r = subprocess.run(kube + list(args), input=input_text, capture_output=True, text=True)
        if check and r.returncode != 0:
            raise RuntimeError(f"kubectl {' '.join(args[:3])}: {r.stderr.strip()[-800:]}")
        return r.stdout

    token = subprocess.run(["az", "acr", "login", "-n", registry, "--expose-token", "--query", "accessToken", "-o", "tsv"],
                           capture_output=True, text=True, check=True).stdout.strip()
    auth = base64.b64encode(f"00000000-0000-0000-0000-000000000000:{token}".encode()).decode()
    files = {f.name: f.read_text() for f in Path(context).iterdir() if f.is_file()}
    if "Dockerfile" not in files:
        raise ValueError(f"no Dockerfile in {context}")
    manifest = {"apiVersion": "v1", "kind": "List", "items": [
        {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": ns}},
        {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": job, "namespace": ns}, "data": files},
        {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": job, "namespace": ns},
         "stringData": {"config.json": json.dumps({"auths": {f"{registry}.azurecr.io": {"auth": auth}}})}},
        {"apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": job, "namespace": ns},
         "spec": {"backoffLimit": 0, "ttlSecondsAfterFinished": 3600, "template": {"spec": {
             "restartPolicy": "Never",
             "containers": [{
                 "name": "kaniko", "image": "gcr.io/kaniko-project/executor:v1.23.2",
                 "args": ["--context=dir:///workspace", "--dockerfile=/workspace/Dockerfile",
                          f"--destination={registry}.azurecr.io/{repo_tag}", "--snapshot-mode=redo",
                          "--use-new-run", "--compressed-caching=false", "--single-snapshot"],
                 "volumeMounts": [{"name": "ctx", "mountPath": "/workspace"},
                                  {"name": "auth", "mountPath": "/kaniko/.docker"}]}],
             "volumes": [{"name": "ctx", "configMap": {"name": job}},
                         {"name": "auth", "secret": {"secretName": job}}]}}}},
    ]}
    k("apply", "-f", "-", input_text=json.dumps(manifest))
    try:
        deadline = time.time() + timeout_min * 60
        state = ""
        while time.time() < deadline:  # a failed Job never becomes Complete: watch both outcomes
            st = json.loads(k("get", "job", job, "-n", ns, "-o", "json")).get("status", {})
            state = "succeeded" if st.get("succeeded") else "failed" if st.get("failed") else ""
            if state:
                break
            time.sleep(10)
        logs = k("logs", "-n", ns, f"job/{job}", "--tail=15", check=False)
        if state != "succeeded":
            raise RuntimeError(f"image build {job} {state or 'timed out'}:\n{logs[-1500:]}")
        return job
    finally:
        k("delete", "secret", job, "-n", ns, "--ignore-not-found", check=False)
        k("delete", "configmap", job, "-n", ns, "--ignore-not-found", check=False)


def build_environment(name: str, context: str, tag: str | None = None, wait: bool = True,
                      description: str | None = None, builder: str = "acr") -> dict:
    """Build a container image from `context` (folder with a Dockerfile) into the workspace's container
    registry and register it as Azure ML environment `name`.
      builder="acr":     ACR Tasks in the cloud (no local Docker; the registry must accept ACR Tasks)
      builder="cluster": kaniko in the GPU compute's Kubernetes cluster, pushing over the private
                         endpoint (for network-restricted registries; needs kubectl access)"""
    import json
    import subprocess

    registry = _registry()
    tag = tag or time.strftime("%Y%m%d-%H%M")
    repo_tag = f"amlx/{name}:{tag}"
    image = f"{registry}.azurecr.io/{repo_tag}"
    run_id = None
    if builder == "cluster":
        run_id = _build_in_cluster(registry, repo_tag, context)
    else:
        cmd = ["az", "acr", "build", "--registry", registry, "--image", repo_tag, context, "-o", "json"]
        if not wait:
            cmd.insert(3, "--no-wait")
        proc = subprocess.run(cmd, capture_output=not wait, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f"az acr build failed (network-restricted registry? try builder=cluster): "
                               f"{(proc.stderr or '')[-1500:]}")
        if not wait and proc.stdout:
            try:
                run_id = json.loads(proc.stdout).get("runId")
            except ValueError:
                pass
    env = create_environment(name, image, description or f"built from {Path(context).name} ({builder})")
    return {**env, "registry": registry, "builder": builder, "build": "completed" if (wait or builder == "cluster") else "running",
            "build_id": run_id}
