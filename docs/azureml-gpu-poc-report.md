# Azure ML GPU 研发平台 PoC 验证报告

> **结论**：一台自管的 H100 GPU 虚拟机经 **k3s + Azure Arc** 接入 Azure Machine Learning 后，算法工程师获得了与常见机器学习平台一致的研发体验：**GPU 开发容器（JupyterLab / VS Code / SSH）→ 自定义镜像 → 挂载数据集 → 提交训练 → 实时曲线 → 排查失败 → 登记模型**。整个流程已跑通，并且**每一步都可以由 coding agent 完成**。
>
> Agent 是一等公民，**平台在 Azure ML 上**：
>
> - 同一套能力有三种入口：`amlx` CLI、`amlx-mcp`（15 个 MCP 工具）、Agent Skill。Codex、Cursor、GitHub Copilot、Claude Code 都能直接使用，输出是结构化 JSON。
> - Agent 操作的都是**标准的 Azure ML 对象**：作业、交互式作业、MLflow 指标、模型版本、环境、数据资产。团队成员、Studio、`az ml` 看到的是同一份记录。
> - 训练期间就能读到实时曲线，失败作业能直接拿到根因日志，模型登记后自动关联来源作业。
>
> 所以研发不需要登录 GPU 机器、不需要翻界面，用自然语言就能完成“调试 → 训练 → 判断收敛 → 留存模型”的闭环。

- 验证日期：2026-12-10
- 验证对象：单卡 H100 虚拟机（`Standard_NC40ads_H100_v5`，H100 NVL 94 GB），训练任务为点足双足机器人的运动策略（Isaac Lab 2.1 + rsl_rl）
- 文中的命令输出均为真实输出，做了以下脱敏：订阅、租户、资源 ID 与内部主机名隐去；训练仓库地址与任务 ID 以 `<TRAIN_REPO>` / `<TRAIN_TASK>` 代替
- 截图来自 Azure ML Studio、JupyterLab、VS Code 和 coding agent，已隐去订阅、租户与个人信息
- 主线作业：

| 作业 | 用途 | 结果 |
|---|---|---|
| `blue_shirt_94sjfbkt6s` | GPU 冒烟测试（NGC PyTorch 镜像） | Completed |
| `keen_bread_3nd3wq43jb` | 开发容器（`pytorch-dev`） | 三个服务 Running，验证后停止 |
| `crimson_napa_7mjk2ptvtk` | 开发容器（`isaaclab-dev`） | 三个服务 Running，验证后停止 |
| `plucky_store_9kyd6rdzyc` | 数据集挂载 | Completed |
| `quiet_crowd_66zk0b61jx` | 训练 300 次迭代（经 MCP 提交） | Completed，登记为 `legged-policy-dev:1` |
| `amusing_kettle_62jp3ggzrz` | 失败样例（错误的任务 ID） | Failed，根因可见 |

---

## 目录

1. [PoC 目标与范围](#1-poc-目标与范围)
2. [验证环境](#2-验证环境)
3. [结果总览](#3-结果总览)
4. [研发流程](#4-研发流程)
5. [Agent 接入](#5-agent-接入)
6. [平台与安全要点](#6-平台与安全要点)
7. [已知限制与未覆盖项](#7-已知限制与未覆盖项)
8. [下一步建议](#8-下一步建议)
9. [附录：研发团队使用说明](#附录研发团队使用说明)

---

## 1. PoC 目标与范围

| 需求 | PoC 要证明什么 |
|---|---|
| ① 自有 GPU 虚拟机可用 | 以独立虚拟机形式提供的 GPU（试用计划为 2 台 8 卡 H100）能成为 Azure ML 的计算；Azure ML 的托管计算（计算实例 / 计算集群）不能纳入已有虚拟机 |
| ② 研发体验一致 | 与常见机器学习平台的工作方式一致：GPU 开发容器调试、自定义镜像、挂载数据集、一键提交训练、看曲线和日志、登记模型 |
| ③ Agent 优先 | Coding agent（Codex、Cursor、GitHub Copilot）能通过 CLI / MCP / Skill 完成上述全部操作，比图形界面更重要 |
| ④ 数据与安全 | 数据和镜像只走私网；作业用托管身份访问数据，不分发密钥；研发以个人身份登录，按角色授权 |

## 2. 验证环境

![Azure ML GPU 研发平台架构](images/azureml-gpu-dev-architecture.png)

_目标架构：多台 GPU 虚拟机组成一个集群接入；PoC 中为单台 H100 虚拟机。下图为本次验证的逻辑视图。_

```mermaid
flowchart LR
  subgraph DEV["研发侧"]
    U(("算法工程师")) --> AG["Coding agent<br/>Codex · Cursor · Copilot"]
    AG -- "MCP（stdio）" --> MCP["amlx-mcp<br/>15 个工具"]
    U --> CLI["amlx CLI"]
    SK["Agent Skill<br/>azureml-gpu"] -.-> AG
  end
  subgraph AML["Azure Machine Learning"]
    WS["工作区<br/>作业 · 交互式作业 · MLflow<br/>模型注册表 · 环境 · 数据资产"]
    ST[("工作区存储<br/>仅私网")]
    DL[("数据湖 ADLS Gen2<br/>仅私网")]
    ACR[("私有 ACR<br/>工作区镜像仓库")]
  end
  subgraph GPU["GPU 虚拟机（自管，另一订阅）"]
    K3S["k3s v1.36<br/>NVIDIA 运行时"] --> EXT["Azure ML 扩展<br/>Volcano · 作业运行时"]
    EXT --> POD["开发容器 / 训练作业<br/>H100"]
  end
  MCP & CLI --> WS
  WS -- "Azure Arc（出站）" --> EXT
  POD -- "VNet 对等互联 · 私有终结点" --> ST & DL & ACR
```

| 项 | 配置 |
|---|---|
| GPU 虚拟机 | `Standard_NC40ads_H100_v5`（1 × H100 NVL，40 vCPU，320 GiB），Ubuntu 24.04，位于另一个订阅（同一租户） |
| Kubernetes | 单节点 k3s v1.36.7（Azure ML 扩展支持 AKS GA 小版本 N-2），NVIDIA 容器运行时 + device plugin |
| 接入 Azure ML | Azure Arc（代理 1.37.3）+ Azure ML 扩展 1.1.119（仅训练），挂载为 Kubernetes 计算 `h100`；实例类型 `gpu-1`（1 GPU / 16 CPU / 96 GiB）、`cpu-4` |
| 网络 | GPU 虚拟机所在 VNet 与工作区 VNet 对等互联，并链接全部私有 DNS 区域；工作区存储、数据湖、ACR 只开私有终结点 |
| 镜像 | 私有 ACR 关联为工作区镜像仓库；开发镜像 `pytorch-dev`、`isaaclab-dev` 在 GPU 集群内构建（kaniko），经私有终结点推送 |
| 身份 | 计算使用托管身份访问存储和镜像；研发以 Entra ID 个人账号登录，授予 AzureML Data Scientist、存储数据角色、AcrPush |
| 研发工具 | `amlx` 0.1.0（CLI + MCP 服务器，基于 Azure ML SDK v2 / MCP SDK 2.x）、Agent Skill `azureml-gpu` |
| 部署方式 | `deploy/scripts/external/k3s-node.sh`、`deploy/scripts/11-azureml-arc-compute.sh`、Terraform（`peering.tf`、`ml-users.tf`） |

## 3. 结果总览

**平台接入**

| # | 验证项 | 需求 | 结果 |
|---|---|---|---|
| P1 | GPU 虚拟机经 Arc 接入 Azure ML，作为计算 `h100` 可用 | ① | ✅ |
| P2 | 作业容器内 GPU 可用，MLflow 自动配置 | ① | ✅ `NVIDIA H100 NVL`，`cuda True` |
| P3 | 作业与研发机经私网访问存储、数据湖、镜像仓库 | ④ | ✅ VNet 对等互联，不依赖公网 |
| P4 | 研发以个人身份登录，按角色授权；作业不使用密钥 | ④ | ✅ |
| P5 | GPU 被占用时新作业排队，释放后自动开始 | ② | ✅ Volcano 调度 |

**研发体验**

| # | 验证项 | 需求 | 结果 |
|---|---|---|---|
| D1 | GPU 开发容器：JupyterLab、VS Code、SSH | ② | ✅ 提交到三个服务就绪约 2 分 15–20 秒（镜像已缓存） |
| D2 | 自定义镜像：Dockerfile 构建并登记为环境 | ② | ✅ `pytorch-dev` 约 7 分钟，`isaaclab-dev` 约 10 分钟 |
| D3 | 数据集只读挂载 | ② | ✅ 数据湖中 1,200 个场景直接读取 |
| D4 | 提交训练、实时曲线 | ② | ✅ 300 次迭代：提交到开始约 8 分钟（首次拉取约 15 GB 镜像），运行约 4 分钟；训练中每 30 秒更新曲线 |
| D5 | 失败排查：错误信息与根因日志 | ② | ✅ 状态中给出失败摘要，日志尾部给出根因 |
| D6 | 登记模型，关联来源作业 | ② | ✅ `legged-policy-dev:1`，产物可下载 |

**Agent**

| # | 验证项 | 需求 | 结果 |
|---|---|---|---|
| A1 | MCP 服务器通过标准 stdio 协议提供 15 个工具 | ③ | ✅ |
| A2 | 经 MCP 提交训练、读取指标与日志、登记模型 | ③ | ✅ D4、D6 均经 MCP 完成 |
| A3 | CLI 与 MCP 输出一致（结构化 JSON） | ③ | ✅ |
| A4 | Agent Skill 符合 Agent Skills 开放标准，Codex / Cursor / Copilot 通用 | ③ | ✅ |
| A5 | 在 Codex、Cursor、GitHub Copilot 中的实际对话演示 | ③ | ✅ Codex（S11）、Cursor（S12）、GitHub Copilot（S9、S13），见 5.4 |

---

## 4. 研发流程

### 4.1 查看算力

研发（或 agent）首先查看有哪些 GPU、每种实例类型给多少资源、上面正在跑什么：

```console
$ amlx status
{
  "workspace": "<workspace>",
  "computes": [
    {
      "name": "h100",
      "type": "kubernetes",
      "state": "Succeeded",
      "kind": "ArcKubernetes",
      "instance_types": {
        "cpu-4": {"gpu": 0, "cpu": "4",  "memory": "16Gi"},
        "gpu-1": {"gpu": 1, "cpu": "16", "memory": "96Gi"}
      },
      "active_jobs": []
    }
  ]
}
```

![S1](images/azureml-poc/s1-compute.png)

*图 S1：Studio → Compute → Kubernetes clusters → `h100`。计算类型 Kubernetes，Allocation state 为 Succeeded，挂载到 `azureml-jobs` 命名空间，使用用户分配托管身份。页面顶部的 ClusterUnreachable 提示与实例类型列表不完整见第 7 节*

### 4.2 自定义镜像

开发容器的镜像需要包含 `openssh-server`（Azure ML 通过容器内部的 SSH 启动 JupyterLab、VS Code 和 SSH 服务）。`environments/` 下提供两个开发镜像：

| 环境 | 内容 |
|---|---|
| `pytorch-dev` | NGC PyTorch 25.10 + openssh-server + JupyterLab + TensorBoard + MLflow |
| `isaaclab-dev` | Isaac Lab 2.1 + openssh-server + JupyterLab（含“Isaac Lab (Isaac Sim Python)”内核）+ MLflow |

一条命令完成构建、推送和登记：

```console
$ amlx env build isaaclab-dev environments/isaaclab-dev --tag 1 --builder cluster
{
  "name": "isaaclab-dev",
  "version": "1",
  "image": "<registry>.azurecr.io/amlx/isaaclab-dev:1",
  "builder": "cluster",
  "build": "completed"
}
```

![S2](images/azureml-poc/s2-environments.png)

*图 S2：Studio → Environments → Custom environments：`isaaclab-dev:1`、`pytorch-dev:1`，均在 GPU 集群内构建（cluster）*

### 4.3 GPU 开发容器

开发容器是 Azure ML 的**交互式作业**：容器在 GPU 上常驻，附带 JupyterLab、VS Code、SSH，本地代码目录作为工作目录，数据集只读挂载，到时间自动停止。

```console
$ amlx dev start --name isaac-dev --hours 1 --code . --env isaaclab-dev
{
  "name": "crimson_napa_7mjk2ptvtk",
  "status": "Running",
  "services": {
    "jupyter": {"type": "JupyterLab", "status": "Running", "endpoint": "https://<node>.westus3.nodes.azureml.ms:8889"},
    "vscode":  {"type": "VSCode",     "status": "Running", "endpoint": "vscode://ms-toolsai.vscode-ai/interactiveSession?runUri=..."},
    "ssh":     {"type": "SSH",        "status": "Running"}
  },
  "vscode_remote_ssh": "amlx dev ssh-config crimson_napa_7mjk2ptvtk [--jump <host in the workspace network>] -> ...",
  "jupyterlab_over_ssh": "amlx dev jupyter crimson_napa_7mjk2ptvtk -> forward the printed port ..."
}
real    2m19s
```

**连接方式：SSH 隧道（推荐）。** Studio 给出的 JupyterLab / VS Code 浏览器地址只能从工作区所在的私网访问，并且要用作业所有者的账号登录。研发的笔记本通常不满足这两个条件，所以 PoC 统一使用 SSH：连接经作业的 WebSocket 代理建立，凭据是代理所在机器上的 `az login` 身份，浏览器不参与登录。JupyterLab 和 VS Code 都走这条 SSH 连接。

```console
$ amlx dev ssh-config crimson_napa_7mjk2ptvtk --jump <跳板机> --alias aml-isaac-dev --raw >> ~/.ssh/config
$ ssh aml-isaac-dev nvidia-smi -L                # 首次连接确认容器主机指纹
GPU 0: NVIDIA H100 NVL (UUID: GPU-...)
$ amlx dev jupyter crimson_napa_7mjk2ptvtk --host aml-isaac-dev
{"jupyterlab": "http://localhost:8888/lab", "listening": "jupyterlab http 200",
 "forward": "ssh -N -L 8888:127.0.0.1:8888 aml-isaac-dev   (or let VS Code Remote-SSH forward it)"}
```

- **跳板机**：位于工作区网络中、已 `az login` 并安装 Azure CLI ml 扩展的任一机器（PoC 中为开发机）。研发机本身就在该网络中（例如经 VPN 接入）时，不需要 `--jump`。
- **公钥**：笔记本的公钥需要在启动开发容器时一并传入（`amlx init --ssh-key "~/.ssh/id_rsa.pub,<笔记本公钥>"`，逗号分隔多个）。
- **目录**：代码在 `~/work`，挂载的数据集在 `~/work/inputs/<名称>`。

![S3](images/azureml-poc/s3-jupyter.png)

*图 S3：经 SSH 端口转发在本机浏览器打开 JupyterLab：“Isaac Lab (Isaac Sim Python)”内核中 `nvidia-smi` 显示 H100 NVL，`inputs/scenes` 为挂载的数据集*

![S4](images/azureml-poc/s4-vscode.png)

*图 S4：VS Code Remote-SSH 连接 `aml-isaac-dev`：打开 `~/work` 中的训练代码，终端运行 `nvidia-smi`*

![S5](images/azureml-poc/s5-ssh.png)

*图 S5：笔记本上 `ssh aml-isaac-dev`：经跳板机上的 Azure ML 连接器建立连接，首次确认容器主机指纹后登录*

![S6](images/azureml-poc/s6-interactive-services.png)

*图 S6：Studio → Jobs → `dev-containers` → `isaac-dev` → Debug and monitor：jupyter、vscode、ssh 三个服务均为 Running；概述页记录了环境、挂载的数据资产、代码的 Git 仓库与提交*

> 交互式服务只有**作业所有者**能访问（SSH 以作业所有者的 `az login` 身份建立代理连接，并校验容器中登记的公钥）；开发容器在 `--hours` 到期后自动停止，也可以用 `amlx dev stop` 或让 agent 关闭，避免长期占用 GPU。

### 4.4 数据集挂载

数据湖中的场景集（Azure ML 数据资产 `pointfoot-sim2sim-scenarios:2`）以只读方式挂载，在命令中用 `${{inputs.<名称>}}` 引用：

```console
$ amlx run --env pytorch-dev --instance-type cpu-4 --data scenes=pointfoot-sim2sim-scenarios:2 \
    -- 'ls -la ${{inputs.scenes}}; python -c "...len(scenarios)..."'
$ amlx job logs plucky_store_9kyd6rdzyc
dr-xr-xr-x 2 root root      0 Dec 10 11:33 robot
-r-xr-xr-x 1 root root 586907 Nov 10 03:55 scenarios.json
.../INPUT_scenes/scenarios.json dict 1200
```

### 4.5 提交训练与实时曲线

训练作业定义在 `examples/legged-train/job.yml`（环境 `isaaclab-dev`、计算 `h100`、实例类型 `gpu-1`、TensorBoard 服务）。由 agent 经 MCP 调用 `aml_submit_job` 提交，覆盖训练仓库、任务 ID 和迭代次数：

```json
aml_submit_job({
  "yaml_file": "examples/legged-train/job.yml",
  "name": "legged-train-300",
  "overrides": {"environment_variables.TRAIN_REPO": "<TRAIN_REPO>",
                "environment_variables.TRAIN_TASK": "<TRAIN_TASK>",
                "environment_variables.MAX_ITERATIONS": "300"}
})
→ {"name": "quiet_crowd_66zk0b61jx", "status": "Starting", "studio_url": "https://ml.azure.com/runs/quiet_crowd_66zk0b61jx?..."}
```

训练器（rsl_rl）只写 TensorBoard。作业中的 `tb2mlflow.py` 每 30 秒把标量同步到 MLflow，所以**训练期间**就能读取曲线。下面是训练进行到第 121 次迭代时，agent 调用 `aml_job_metrics` 的结果（节选）：

```text
Train.mean_reward          50 个点：第 0 次 -5.77 → 第 150 次 -3.84 → 第 294 次 -3.71
Train.mean_episode_length  50 个点：第 0 次 24.0  → 第 150 次 29.7  → 第 294 次 34.98
tb2mlflow: logged 1152 points
```

时间线：11:17:42 提交 → 11:25:48 开始运行（首次从私有 ACR 拉取约 15 GB 的 Isaac Lab 镜像）→ 11:29:48 完成。导出的策略位于 `outputs/model`：

```console
exporting logs/rsl_rl/<experiment>/2026-12-10_11-24-06/model_300.pt
-rw-r--r-- 1 root root 467240 Dec 10 11:29 encoder.onnx
-rw-r--r-- 1 root root 765823 Dec 10 11:29 policy.onnx
```

![S7](images/azureml-poc/s7-metrics.png)

*图 S7：Studio → Jobs → `legged-locomotion` → `legged-train-300` → Metrics：训练写出的 36 个指标（奖励分项、episode 长度、损失等）由 `tb2mlflow.py` 同步为 MLflow 曲线*

![S8](images/azureml-poc/s8-outputs.png)

*图 S8：同一作业 → Outputs + logs：`outputs/model` 下的 `policy.onnx`、`encoder.onnx`、`source_commit`、`train.json`，以及 `outputs/run` 中的检查点与 TensorBoard 事件文件*

> 300 次迭代只用于验证流程，奖励仍在上升阶段，不代表策略质量。

### 4.6 排查失败

样例作业故意使用了不存在的任务 ID。Agent 先调用 `aml_job_status` 拿到失败摘要，再用 `aml_job_logs` 读取日志尾部，直接定位根因：

```console
$ amlx job status amusing_kettle_62jp3ggzrz
"status": "Failed",
"error": "Execution failed. User process 'bash' exited with status code 1. Please check log file 'user_logs/std_log.txt' ...",
"hint": "read the tail of the log with job logs for the root cause"

$ amlx job logs amusing_kettle_62jp3ggzrz --tail 8
training produced no checkpoint; last lines of the trainer output:
    raise error.NameNotFound(
gymnasium.error.NameNotFound: Environment `Isaac-Legged-Wrong-Task` doesn't exist.
```

![S9](images/azureml-poc/s9-agent-debug.png)

*图 S9：GitHub Copilot（GPT 模型）中提问“上一次训练为什么失败”：agent 依次调用 `aml_status`、`aml_list_jobs`、`aml_job_status`、`aml_job_logs`，引用根因日志并给出修改建议*

### 4.7 登记模型

Agent 调用 `aml_register_model`，把作业输出的 `outputs/model` 登记为新版本，路径和标签指向来源作业：

```console
aml_register_model(job="quiet_crowd_66zk0b61jx", path="outputs/model", model_name="legged-policy-dev", ...)
{
  "name": "legged-policy-dev",
  "version": "1",
  "path": "azureml://.../datastores/workspaceartifactstore/paths/ExperimentRun/dcid.quiet_crowd_66zk0b61jx/outputs/model",
  "tags": {"iterations": "300", "trainer": "isaaclab-2.1 + rsl_rl", "source_job": "quiet_crowd_66zk0b61jx"}
}
```

研发用个人身份即可下载产物（`az ml job download --output-name default` 得到 `policy.onnx`、`encoder.onnx`）。

![S10](images/azureml-poc/s10-model.png)

*图 S10：Studio → Models → `legged-policy-dev:1`：Created by job 指向 `quiet_crowd_66zk0b61jx`，标签记录迭代次数、来源作业和训练框架*

---

## 5. Agent 接入

### 5.1 MCP 工具

`amlx-mcp` 通过 stdio 提供以下工具（MCP SDK 2.x）。工具说明面向 agent 编写：何时使用、参数含义、返回什么、注意事项（例如开发容器会占用 GPU）。

| 工具 | 作用 |
|---|---|
| `aml_status` | 工作区、计算、实例类型、正在运行的作业 |
| `aml_dev_start` / `aml_dev_connect` / `aml_dev_list` | 开发容器：启动并返回连接方式；查询；列出 |
| `aml_dev_ssh_config` / `aml_dev_jupyter` | 生成 SSH 配置（VS Code Remote-SSH / ssh / scp，可经跳板机）；在容器内启动只监听本地的 JupyterLab |
| `aml_submit_job` | 从 YAML（可覆盖字段）或命令行提交训练 |
| `aml_job_status` / `aml_job_logs` / `aml_job_metrics` | 状态与失败原因、日志尾部、MLflow 指标（可带历史曲线） |
| `aml_list_jobs` / `aml_cancel_job` | 列出作业；取消作业或关闭开发容器 |
| `aml_register_model` | 把作业输出登记为模型版本（关联来源作业） |
| `aml_list_assets` | 数据资产、模型、环境 |
| `aml_build_environment` | 从 Dockerfile 构建镜像并登记为环境 |

### 5.2 Agent Skill

`skills/azureml-gpu/SKILL.md` 遵循 Agent Skills 开放标准，告诉 agent：

- 每个任务先调用 `aml_status` 了解容量；
- 四类常见意图（开发容器、训练、进展与排障、登记模型）分别如何完成；
- 作业内的约定（`./outputs`、`${{inputs.*}}`、MLflow、TensorBoard 同步）；
- 推荐的调试闭环（开发容器复现 → 短作业验证 → 正式训练 → 登记）；
- 汇报时必须给出作业名、状态、Studio 链接和关键指标。

### 5.3 各 agent 的配置

| Agent | Skill | MCP |
|---|---|---|
| Codex（CLI / IDE / App） | `~/.agents/skills/azureml-gpu` | `codex mcp add azureml -- amlx-mcp` |
| Cursor | `~/.agents/skills/azureml-gpu` | `~/.cursor/mcp.json`：`{"mcpServers": {"azureml": {"command": "amlx-mcp"}}}` |
| GitHub Copilot（VS Code 聊天） | `~/.agents/skills/azureml-gpu` | 工作区 `.vscode/mcp.json`：`{"servers": {"azureml": {"type": "stdio", "command": "amlx-mcp"}}}` |
| GitHub Copilot CLI | `~/.agents/skills/azureml-gpu` | `~/.copilot/mcp-config.json`：`{"mcpServers": {"azureml": {"type": "local", "command": "amlx-mcp", "args": [], "tools": ["*"]}}}` |
| Claude Code | `~/.claude/skills/azureml-gpu` | `claude mcp add azureml -- amlx-mcp` |

### 5.4 对话演示

同一个训练代码目录，三个 agent 接力完成“开发容器 → 训练 → 登记模型”。三者使用同一份 Skill 和同一个 MCP 服务器，没有针对单个 agent 的适配。

**S11 Codex**：“现在有哪些 GPU 可用？用 isaaclab-dev 开一个开发容器”。Codex 先读取 Skill，确认 `h100` 空闲后，用 `gpu-1` 规格启动 `isaaclab-dev` 开发容器，并给出 SSH 连接命令和 Studio 链接；容器 4 小时后自动停止。

![S11](images/azureml-poc/s11-codex.png)

**S12 Cursor**：“用 job.yml 训练 300 次迭代，告诉我奖励是否在上升”。Agent 读取 `job.yml`，把默认的 2000 次迭代改为 300 后提交。它发现 GPU 正被 S11 的开发容器占用，说明作业正在排队（Volcano 调度，对应 P5），并设置了监视任务：作业开始后跟踪 `Train.mean_reward`，训练结束后再给出结论。

![S12](images/azureml-poc/s12-cursor.png)

**S13 GitHub Copilot（CLI）**：“把这次训练的模型登记为 legged-policy-dev”。Copilot 经 MCP 调用 `aml_list_jobs` 找到刚完成的训练作业，再调用 `aml_register_model`，登记为 `legged-policy-dev` 第 2 版，并关联来源作业。

![S13](images/azureml-poc/s13-copilot.png)

演示脚本见 [azureml-gpu-dev-demo.md](azureml-gpu-dev-demo.md)。

---

## 6. 平台与安全要点

| 要点 | PoC 中的表现 |
|---|---|
| GPU 机器无需公网入站 | Arc 和 Azure ML 扩展只发起出站连接（Azure Relay）；作业经私有终结点访问数据 |
| 数据只走私网 | 工作区存储、数据湖、ACR 关闭公网访问；GPU 机器所在 VNet 对等互联并链接私有 DNS 区域；`NxDomainRedirect` 保证其他公网存储域名仍可解析 |
| 不分发密钥 | 计算使用托管身份读写存储、拉取镜像；研发用个人 Entra ID；镜像构建使用研发的短时令牌（临时 Secret，构建后删除） |
| 最小权限 | 研发授予 AzureML Data Scientist、两个存储的 Blob 数据角色、AcrPush；ACR 不开放 ACR Tasks 网络旁路 |
| 交互式服务访问控制 | JupyterLab / VS Code / SSH 只有作业所有者能访问；SSH 隧道中的 JupyterLab 只监听容器本地端口；开发容器到期自动停止 |
| 可追溯 | 作业、开发容器、指标、模型版本、环境都记录在工作区；模型版本关联来源作业 |
| 排队与隔离 | Volcano 按实例类型排队调度；GPU 被占用时新作业等待，不会超额分配 |

## 7. 已知限制与未覆盖项

| 项 | 说明 |
|---|---|
| Azure ML 扩展兼容性问题 | 当前 Arc 下发给扩展的身份类型为 `UserAssigned`，扩展 1.1.119 只识别 `SystemAssigned`，网关组件报 `Unknown cluster type` 并反复退出。部署脚本（`fix-cluster-type`）修正该配置，并安装守护 CronJob 每 2 分钟检查一次：Arc 会定期重新下发扩展（PoC 中约每 3 小时一次），覆盖一次性修正，表现为新作业停在 Preparing。已整理为产品反馈，正式环境以产品修复版本为准 |
| 开发容器镜像要求 | 镜像必须包含 `openssh-server`，否则交互式服务无法启动。官方框架镜像需在其基础上构建开发镜像（本 PoC 已提供两个） |
| 首次镜像拉取 | Isaac Lab 开发镜像约 15 GB，首次在节点上拉取约 8 分钟；之后从节点缓存启动。试用前应预拉常用镜像 |
| 镜像构建方式 | 私有 ACR 只允许私网访问时，ACR Tasks 快速构建（`az acr build`）会被拒绝；PoC 改为在 GPU 集群内用 kaniko 构建。ACR 允许 Tasks 访问的环境可直接用 `--builder acr` |
| 工作区镜像仓库只能关联一次 | Terraform 中设置会重建工作区，PoC 用 `az ml workspace update` 补充关联，Terraform 忽略该字段 |
| 浏览器访问交互式服务 | Studio 中的 JupyterLab / VS Code 地址只能从工作区私网访问，且需以作业所有者账号登录（跨租户来宾账号不可用）。PoC 改用 SSH 隧道（`amlx dev ssh-config` / `amlx dev jupyter`），从任意机器经跳板机使用 |
| SSH 首次连接 | 每个开发容器的主机密钥不同，首次 `ssh` 需确认指纹；跳板机上的 Azure CLI 需安装 `websockets` 包。跳板机若启用了即时访问（JIT），需先申请端口 22 |
| 单卡 PoC | 未验证多节点、多卡分布式训练。正式试用中两台 8 卡虚拟机组成双节点集群，按卡数定义实例类型（`gpu-8` 等），通过作业的 `distribution` 运行 16 卡训练 |
| 托管计算不支持已有虚拟机 | Azure ML 计算实例 / 计算集群由 Azure ML 创建，不能纳入已有虚拟机；以虚拟机形式提供的 GPU 采用 Arc Kubernetes 计算 |
| 推理部署 | PoC 只启用了训练（`enableTraining`），未验证在该计算上部署在线推理 |
| Studio 计算详情页 | Studio 的 `h100` 详情页提示 ClusterUnreachable，实例类型只列出 `defaultinstancetype`。同一时间 Arc 连接状态为 Connected，计算为 Succeeded，作业正常调度，SDK / CLI（`amlx status`）读到完整的实例类型 `gpu-1`、`cpu-4`。该页面由浏览器经工作区私网路径读取集群信息，与交互式服务的浏览器访问限制属同一类，不影响使用 |
| 与其他平台的 skill 并存 | 同一台机器上若还装有其他训练平台的 skill（例如 OSMO），“上一轮训练为什么失败”这类不提平台的问题可能被路由到别的 skill。`azureml-gpu` 的描述已写明：不指名平台时由它处理，并给出了排障步骤；只使用 Azure ML 的研发环境不受影响。PoC 中 Codex 和 GitHub Copilot 都出现过这种情况；另外，agent 必须配置好 `azureml` MCP 服务器（5.3），否则它拿不到 `aml_*` 工具，更容易选错 skill |

## 8. 下一步建议

1. **准备试用环境**：
   - 在靠近数据所在地的 Azure 区域创建工作区、私有存储和镜像仓库；
   - 两台 8 卡 H100 虚拟机与工作区同一 VNet（或对等互联），组成双节点 k3s 集群，接入 Arc 和 Azure ML；
   - 定义 `gpu-1`、`gpu-4`、`gpu-8` 等实例类型。
2. **镜像与数据**：构建团队常用镜像（在 `isaaclab-dev`、`pytorch-dev` 基础上扩展），预拉到两台节点；把首批数据集登记为数据资产。
3. **研发接入**：为研发成员授权（`ml_users`），分发 `amlx` 和 agent 配置，按演示脚本做一次现场培训。
4. **分布式训练**：迁移一个现有训练任务，验证 16 卡分布式训练与检查点续训。
5. **持续改进**：根据研发反馈扩充 MCP 工具（例如超参搜索、对比两个作业的指标）；跟进扩展兼容性问题的产品修复后移除绕过步骤。

---

## 附录：研发团队使用说明

### 一次性准备

```bash
az login                                                   # 个人 Entra ID 账号
uv tool install <amlx 安装地址>                            # 安装 amlx（CLI + MCP 服务器）
amlx init --subscription <订阅> --resource-group <资源组> --workspace <工作区> \
  --compute <GPU 计算名> --instance-type gpu-1
amlx status                                                # 能看到 GPU 计算即可
/opt/az/bin/python3 -m pip install websockets              # SSH 代理依赖（在运行代理的机器上；路径以 Azure CLI 安装方式为准）
mkdir -p ~/.agents/skills && cp -r skills/azureml-gpu ~/.agents/skills/   # Agent Skill
```

再按 5.3 为自己使用的 agent 配置 MCP。研发机需要能访问工作区的私有存储（位于 Azure VNet 中，或经 VPN 接入）。

### 常用操作

| 想做的事 | 对 agent 说 | CLI |
|---|---|---|
| 看 GPU | “现在有哪些 GPU 可用？” | `amlx status` |
| 开发容器 | “用 isaaclab-dev 开一个开发容器，挂载数据集 X” | `amlx dev start --env isaaclab-dev --code . --data x=X` |
| 连开发容器 | “给我 VS Code 的 SSH 配置，并启动 JupyterLab” | `amlx dev ssh-config <作业> [--jump <跳板机>] --raw >> ~/.ssh/config`；`amlx dev jupyter <作业>` |
| 训练 | “用 job.yml 训练 2000 次迭代” | `amlx run -f job.yml --set environment_variables.MAX_ITERATIONS=2000` |
| 看进展 | “奖励在上升吗？” | `amlx job metrics <作业> --history` |
| 排障 | “上次训练为什么失败？” | `amlx job status <作业>`、`amlx job logs <作业>` |
| 留模型 | “把 outputs/model 登记为模型 Y” | `amlx model register <作业> outputs/model --name Y` |
| 新镜像 | “在 isaaclab-dev 基础上加装 Z” | `amlx env build my-env ./ctx --builder cluster` |
| 关容器 | “把开发容器关掉” | `amlx dev stop <作业>` |

### 约定

- 开发容器会占用 GPU，用完请关闭；默认 8 小时后自动停止。
- 训练结果写到 `./outputs`，作业结束后自动保存，可登记为模型。
- 数据集只读挂载；需要保存的数据写到 `./outputs` 或数据湖。
- 作业中 MLflow 已自动配置，`mlflow.log_metric(...)` 即可；只写 TensorBoard 的训练器配合 `tb2mlflow.py`。
- 新镜像需包含 `openssh-server`，建议在已有开发镜像基础上扩展。
