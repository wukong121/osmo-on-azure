# amlx: Azure Machine Learning for coding agents

`amlx` lets ML engineers and their coding agents (Codex, Cursor, GitHub Copilot, Claude Code, ...)
use Azure Machine Learning GPU compute the way they already work: open a GPU dev container, run a
training job, read its logs and metrics, register the model. It is one Python package with:

| Part | What it is |
|---|---|
| `amlx` CLI | Short commands with JSON output (readable by people and agents) |
| `amlx-mcp` MCP server | The same operations as MCP tools (`aml_status`, `aml_dev_start`, `aml_submit_job`, `aml_job_logs`, `aml_job_metrics`, `aml_register_model`, ...) over stdio |
| `skills/azureml-gpu` | An [Agent Skill](https://agentskills.io) (`SKILL.md`) that teaches agents the workflow and the conventions |
| `examples/legged-train` | A job YAML for Isaac Lab + rsl_rl training with live TensorBoard → MLflow curves and ONNX export |

It is a thin layer over the Azure ML SDK v2 — every job, dev container, metric and model is a normal
Azure ML object, visible in Azure ML studio and usable with `az ml`. Authentication is your Azure
login (`az login`); no keys are stored.

## Install

```bash
uv tool install git+https://github.com/<org>/<repo>#subdirectory=tools/azureml-agent   # or: uv tool install -e tools/azureml-agent
amlx init --subscription <subscription-id> --resource-group <rg> --workspace <workspace> \
  --compute <gpu-compute> --instance-type gpu-1 --image nvcr.io/nvidia/pytorch:25.10-py3
amlx status
```

`amlx init` writes `~/.config/amlx/config.json`; `AMLX_*` environment variables override it
(`AMLX_WORKSPACE`, `AMLX_COMPUTE`, ...). Requirements: Python 3.10+, an Azure login with access to the
workspace, and network access to the workspace and its storage (private endpoints need a machine on
the network, e.g. a VM in a peered VNet or a VPN).

## Connect your agent

Skill (shared by Codex, Cursor and GitHub Copilot; Claude Code reads `~/.claude/skills`):

```bash
mkdir -p ~/.agents/skills && cp -r tools/azureml-agent/skills/azureml-gpu ~/.agents/skills/
ln -s ~/.agents/skills/azureml-gpu ~/.claude/skills/azureml-gpu   # Claude Code (optional)
```

MCP server (`amlx-mcp`, stdio):

| Agent | Configuration |
|---|---|
| Codex (CLI / IDE / app) | `codex mcp add azureml -- amlx-mcp` (or in `~/.codex/config.toml`: `[mcp_servers.azureml]` with `command = "amlx-mcp"`) |
| Cursor | `~/.cursor/mcp.json` or `.cursor/mcp.json`: `{"mcpServers": {"azureml": {"command": "amlx-mcp"}}}` |
| GitHub Copilot (VS Code chat) | `.vscode/mcp.json` in the workspace: `{"servers": {"azureml": {"type": "stdio", "command": "amlx-mcp"}}}` |
| GitHub Copilot CLI | `~/.copilot/mcp-config.json`: `{"mcpServers": {"azureml": {"type": "local", "command": "amlx-mcp", "args": [], "tools": ["*"]}}}` |
| Claude Code | `claude mcp add azureml -- amlx-mcp` |

Then ask the agent in plain language, e.g. *"Is a GPU free? Open a dev container with this repo and
the `pointfoot-scenarios` dataset"*, *"Train with job.yml for 500 iterations and tell me when the
reward stops improving"*, *"Why did my last job fail?"*, *"Register the model from that run"*.

## CLI

```bash
amlx status                                          # computes, instance types (GPUs), active jobs
amlx dev start --code . --data scenes=my-dataset:2   # GPU dev container: JupyterLab, VS Code, SSH
amlx dev connect <name>                              # connection details; amlx dev list; amlx dev stop <name>
amlx dev ssh-config <name> [--jump <host>] --raw >> ~/.ssh/config   # VS Code Remote-SSH / ssh / scp
amlx dev jupyter <name>                              # JupyterLab on localhost:8888 over the SSH tunnel
amlx run -f job.yml --set environment_variables.MAX_ITERATIONS=500
amlx run --code . --image <image> -- python train.py --epochs 10
amlx job status|logs|metrics|wait|cancel <name>      # amlx job logs <name> --follow; amlx job metrics <name> --history
amlx model register <job> outputs/model --name <model>
amlx list data|models|environments
amlx env build my-env ./docker-context              # build a Dockerfile into the workspace registry + register
amlx env build my-env ./docker-context --builder cluster   # kaniko in the GPU cluster (private-only registry)
```

`environments/pytorch-dev` and `environments/isaaclab-dev` are ready-made dev images (framework image +
`openssh-server` + JupyterLab + MLflow). Interactive jobs need `sshd` in the image: Azure ML starts
JupyterLab, VS Code and SSH through it.

## How dev containers work

A dev container is an Azure ML **interactive job**: the container runs `sleep <hours>` on the GPU
compute with JupyterLab, VS Code and SSH services attached, your code folder as the working
directory and data assets mounted read-only. It stops by itself after `--hours` (default 8), or with
`amlx dev stop`. Files in `./outputs` are kept with the job; use the repo (git) for code changes.

Connect over SSH: the browser endpoints in Studio only work from the workspace's private network and
for the job owner's account. `amlx dev ssh-config` writes a host entry whose ProxyCommand is the Azure
CLI ml extension's websocket connector (authenticated with `az login`), optionally run on a `--jump`
host inside the workspace network. VS Code Remote-SSH connects to that host; `amlx dev jupyter` starts
JupyterLab bound to localhost in the container. Code is in `~/work`, data in `~/work/inputs/<name>`.
The connecting machine's public key must be in `ssh_public_key` (comma-separated) when the dev
container starts.
