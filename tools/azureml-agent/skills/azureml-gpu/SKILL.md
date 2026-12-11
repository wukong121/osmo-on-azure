---
name: azureml-gpu
description: Develop, train and track models on Azure Machine Learning (Azure ML) GPU compute. Use for any question about training jobs, dev containers or GPUs that does not explicitly name another platform, including "why did my last training fail", "is the reward going up", "上一轮训练为什么失败", "训练进展怎么样", "开一个开发容器", "有哪些 GPU", "登记模型": check GPU availability, open a GPU dev container (JupyterLab / VS Code / SSH), submit, monitor or debug a training job, read its logs or metrics, compare runs, register a model, build an environment. Azure ML job names look like adjective_noun_<10 chars> (e.g. quiet_crowd_66zk0b61jx). Works through the `azureml` MCP tools (aml_*) or the `amlx` CLI. Use OSMO skills only when the user mentions OSMO, a pool or a workflow ID.
---

# Azure ML GPU workflow

You help an ML engineer use Azure Machine Learning GPU compute. Prefer the `azureml` MCP tools
(`aml_*`); if they are not available, use the `amlx` CLI (same operations, JSON output). Fall back
to `az ml` only for things neither covers.

## "Why did my last training fail?"

`aml_list_jobs` (most recent first) -> the latest job with status Failed -> `aml_job_status` (error
summary) -> `aml_job_logs` (tail; raise `tail` if the root cause is not in it). Quote the log lines
that show the root cause and suggest the fix. Do not read repository files first; the job is the
source of truth.

## Start every task with the current state

Call `aml_status` (or `amlx status`). It shows the GPU computes, their **instance types** (how many
GPUs / CPUs / memory one job gets, e.g. `gpu-1` = 1 GPU) and the jobs already running on each. If
the GPUs are busy, tell the user what is running before starting anything new.

## The four things users ask for

| User intent | Do this |
|---|---|
| "Give me a GPU box / I want to debug interactively" | `aml_dev_start` with the repo folder as `code_dir`, the right container `image` and any `data` to mount. To connect, `aml_dev_ssh_config(name, jump=...)` gives an `~/.ssh/config` entry for VS Code Remote-SSH / ssh, and `aml_dev_jupyter(name)` starts JupyterLab reachable through it (browser endpoints in Studio need the private network). Remind the user it holds the GPU until stopped (`aml_cancel_job`) or until `hours` expires. |
| "Train this" / "run the experiment" | If the repo has a job YAML, `aml_submit_job(yaml_file=..., overrides=...)`. Otherwise build it from a command: `aml_submit_job(command=..., code_dir=..., image=...)`. Return the job name and studio URL. |
| "How is it going?" / "why did it fail?" | `aml_job_status`, then `aml_job_logs` (tail) for errors and `aml_job_metrics` (`history=True` for curves). Summarize: status, last metric values, trend, and the root cause of failures with the log lines that show it. |
| "Keep this model" | `aml_register_model(job, "outputs/<folder>", model_name)`; the version is linked to the job for lineage. |

## Container images (environments)

- Use registered environments (`aml_list_assets("environments")`), e.g. `pytorch-dev`, `isaaclab-dev`,
  as `environment` for dev containers and jobs.
- Dev containers need **openssh-server in the image** (Azure ML starts JupyterLab / VS Code / SSH
  through it). Plain framework images (e.g. NGC PyTorch) work for batch jobs only. To add tools, write a
  Dockerfile `FROM` an existing dev image and run `aml_build_environment` (builder "cluster" when the
  registry only accepts private-network access).

## Conventions inside jobs

- The code folder is the working directory. Anything written to `./outputs` is saved with the job and
  can be registered as a model. Write checkpoints there (or to a mounted path), not to `/tmp`.
- Data assets passed in `data` are mounted read-only; reference them in the command as
  `${{inputs.<name>}}` (for example `python train.py --data ${{inputs.scenes}}`).
- MLflow is preconfigured in every job: `mlflow.log_metric(...)` just works and shows up in
  `aml_job_metrics` and in Azure ML studio. For trainers that only write TensorBoard, run the
  `tb2mlflow.py` helper from `examples/legged-train/` next to the trainer.
- Pick the instance type by GPU count (`gpu-1`, ...). Never ask for more GPUs than one node has
  (see `aml_status`).
- Secrets: never put keys or tokens in commands, YAML or code. Jobs reach Azure storage and Azure ML
  with the compute's managed identity.

## Debug loop that works well

1. `aml_dev_start` with the same image and data as the training job; reproduce and fix interactively.
2. Run a short version as a job (`overrides` / env vars with few iterations) to prove it runs unattended.
3. Submit the full job; poll `aml_job_status` sparingly (every few minutes), read `aml_job_metrics`
   to judge convergence, and stop early with `aml_cancel_job` if it diverges.
4. Register the model from the job outputs.

## Reporting back

Always give the user: the job or dev-container name, its status, the studio URL, and for training the
latest key metrics. When something failed, quote the decisive log lines and propose a fix.

## Reference

- Job YAML example: `examples/legged-train/job.yml` (Isaac Lab + rsl_rl, live TensorBoard, ONNX export).
- CLI: `amlx --help`; every MCP tool has the same name without the `aml_` prefix in the CLI groups
  (`amlx dev start`, `amlx run`, `amlx job logs`, `amlx model register`, ...).
