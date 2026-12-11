"""amlx MCP server (stdio): Azure Machine Learning tools for coding agents (Codex, Cursor, GitHub
Copilot, Claude Code, ...). Same operations as the `amlx` CLI; authentication is the user's Azure
login (az login / managed identity), the workspace comes from ~/.config/amlx/config.json or AMLX_*.

Typical flow an agent follows:
  aml_status -> aml_dev_start (GPU dev container, debug interactively) -> aml_submit_job (training)
  -> aml_job_status / aml_job_logs / aml_job_metrics -> aml_register_model
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from . import core

mcp = MCPServer("azureml", instructions=__doc__)


def _safe(fn, *args, **kwargs) -> Any:
    try:
        return fn(*args, **kwargs)
    except Exception as e:  # noqa: BLE001 - report errors to the agent instead of failing the call
        return {"error": f"{type(e).__name__}: {e}"}


@mcp.tool()
def aml_status() -> dict:
    """Show the Azure ML workspace, its computes (GPU machines) with instance types (e.g. gpu-1 =
    1 GPU) and the jobs currently running on each, plus the configured defaults. Call this first."""
    return _safe(core.status)


@mcp.tool()
def aml_dev_start(name: str | None = None, hours: float = 8, code_dir: str | None = None,
                  image: str | None = None, environment: str | None = None, instance_type: str | None = None,
                  data: dict[str, str] | None = None, setup: str | None = None,
                  tensorboard_dir: str | None = None) -> dict:
    """Start a GPU dev container (like a cloud dev box): a container on the GPU compute that stays up
    for `hours` with JupyterLab, VS Code and SSH. `code_dir` (local folder) becomes the working
    directory; `data` mounts data assets read-only ({"scenes": "my-dataset:2"} -> ${{inputs.scenes}});
    `setup` runs first (e.g. "pip install -e ."). Waits until it runs and returns the URLs and the SSH
    command. Stop it with aml_cancel_job when done (GPUs are reserved while it runs)."""
    return _safe(core.dev_start, name=name, hours=hours, code=code_dir, image=image, environment=environment,
                 instance_type=instance_type, data=data, setup=setup, tensorboard_dir=tensorboard_dir)


@mcp.tool()
def aml_dev_connect(name: str, wait_seconds: int = 0) -> dict:
    """JupyterLab / VS Code / TensorBoard URLs and the SSH command of a dev container (or any
    interactive job); optionally wait up to wait_seconds for it to start running."""
    return _safe(core.dev_connect, name, timeout=wait_seconds)


@mcp.tool()
def aml_dev_ssh_config(name: str, jump: str | None = None, identity: str = "~/.ssh/id_rsa") -> dict:
    """OpenSSH config block for a dev container (VS Code Remote-SSH / ssh / scp). Works from machines
    outside the workspace network through `jump` (a host inside it with az login), without browser
    sign-in. Code is in ~/work, mounted data in ~/work/inputs/<name>."""
    return _safe(core.dev_ssh_config, name, jump=jump, identity=identity)


@mcp.tool()
def aml_dev_jupyter(name: str, port: int = 8888) -> dict:
    """Start JupyterLab inside a dev container on localhost:<port> (reachable only through SSH) and
    return how to forward it; VS Code Remote-SSH forwards the port automatically."""
    return _safe(core.dev_jupyter, name, port=port)


@mcp.tool()
def aml_dev_list() -> list | dict:
    """Running dev containers."""
    return _safe(core.dev_list)


@mcp.tool()
def aml_submit_job(command: str | None = None, code_dir: str | None = None, image: str | None = None,
                   environment: str | None = None, instance_type: str | None = None,
                   data: dict[str, str] | None = None, env: dict[str, str] | None = None,
                   experiment: str | None = None, name: str | None = None, tags: dict[str, str] | None = None,
                   yaml_file: str | None = None, overrides: dict[str, Any] | None = None) -> dict:
    """Submit a training job to the GPU compute. Either a job YAML (yaml_file, with optional
    overrides like {"inputs.epochs": 10}) or a shell `command` run in `code_dir` (uploaded) with a
    container `image` or registered `environment`. Data assets in `data` are mounted read-only and
    referenced in the command as ${{inputs.NAME}}; write results to ./outputs (kept with the job).
    MLflow logging works without setup (metrics appear in Azure ML). Returns the job name and the
    Azure ML studio URL."""
    return _safe(core.submit, command=command, code=code_dir, image=image, environment=environment,
                 instance_type=instance_type, data=data, env=env, experiment=experiment, name=name,
                 tags=tags, yaml_file=yaml_file, set_values=overrides)


@mcp.tool()
def aml_job_status(name: str) -> dict:
    """Status of a job (Queued/Running/Completed/Failed...), its compute, latest MLflow metrics and
    the error message if it failed."""
    return _safe(core.job_status, name)


@mcp.tool()
def aml_job_logs(name: str, tail: int = 200) -> dict:
    """Last `tail` lines of a job's user log (stdout/stderr of the command)."""
    return _safe(core.logs, name, tail=tail)


@mcp.tool()
def aml_job_metrics(name: str, keys: list[str] | None = None, history: bool = False) -> dict:
    """Latest MLflow metrics of a job; `keys` filters by substring (e.g. ["reward", "loss"]);
    history=True adds a downsampled curve per metric, for judging convergence."""
    return _safe(core.metrics, name, keys=keys, history=history)


@mcp.tool()
def aml_list_jobs(experiment: str | None = None, active_only: bool = False, limit: int = 20) -> list | dict:
    """Recent jobs (optionally of one experiment, or only queued/running ones)."""
    return _safe(core.list_jobs, limit=limit, experiment=experiment, active_only=active_only)


@mcp.tool()
def aml_cancel_job(name: str) -> dict:
    """Cancel a job or stop a dev container (frees its GPUs)."""
    return _safe(core.cancel, name)


@mcp.tool()
def aml_register_model(job: str, path: str, model_name: str, description: str | None = None,
                       tags: dict[str, str] | None = None) -> dict:
    """Register a folder produced by a job (e.g. "outputs/model") as a new version of `model_name`
    in the Azure ML model registry, linked to the job for lineage."""
    return _safe(core.register_model, job, path, model_name, description, tags)


@mcp.tool()
def aml_list_assets(kind: str, include_curated: bool = False) -> list | dict:
    """List workspace assets: kind = "data" (datasets), "models" or "environments" (container images;
    include_curated adds Azure ML's prebuilt "AzureML-*" environments)."""
    return _safe(core.list_assets, kind, include_curated=include_curated)


@mcp.tool()
def aml_build_environment(name: str, context_dir: str, tag: str | None = None, wait: bool = False,
                          builder: str = "acr") -> dict:
    """Build a container image from context_dir/Dockerfile in the cloud (ACR Tasks, no local Docker)
    and register it as Azure ML environment `name` (use it as `environment` in dev containers / jobs).
    Base images for dev containers need openssh-server (interactive services). With wait=False it
    returns immediately with the build run id; builds of large images take 10-30 minutes.
    builder="cluster" builds with kaniko in the GPU compute's cluster instead (for registries that
    only accept private-network access); it always waits."""
    return _safe(core.build_environment, name, context_dir, tag, wait=wait, builder=builder)


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
