# Azure ML GPU 研发平台 PoC 验证报告

> **结论**：已有的 GPU 虚拟机以 AKS flex node 加入 AKS，经 Azure ML 扩展成为 Azure Machine Learning 的计算，PoC 跑通了 **GPU 开发容器（JupyterLab / VS Code / SSH）、自定义镜像、数据集挂载、训练提交与实时曲线、双卡分布式训练、失败排查、模型登记**。以上操作都可以由 Codex、Cursor、GitHub Copilot 等 coding agent 通过 CLI / MCP / Skill 完成。

- 验证日期：2026-12-16 至 2026-12-17
- 验证对象：双卡 H100 虚拟机（`Standard_NC80adis_H100_v5`，2 × H100 NVL 94 GB，NVLink），位于另一个订阅、另一个区域；训练任务为点足双足机器人的运动策略（Isaac Lab 2.1 + rsl_rl）
- 文中的命令输出均为真实输出，做了以下脱敏：订阅、租户、资源 ID 与内部主机名隐去；训练仓库地址、任务 ID 与实验目录以 `<TRAIN_REPO>` / `<TRAIN_TASK>` / `<experiment>` 代替
- 截图来自 Azure ML Studio、JupyterLab、VS Code 和 coding agent，已隐去订阅、租户与个人信息
- 主线作业：

| 作业 | 用途 | 结果 |
|---|---|---|
| `dynamic_room_y2pm1sdz43` | GPU 冒烟测试（NGC PyTorch 镜像） | Completed |
| `lime_candle_vd2d3bwp64` | 开发容器（`pytorch-dev`） | 三个服务 Running，验证后停止 |
| `bold_feast_6jxjp4p4xl` | 开发容器（`isaaclab-dev`，带代码目录和数据集） | 三个服务 Running，验证后停止 |
| `khaki_piano_ln2t6s75my` | 数据集挂载 | Completed |
| `patient_bee_pjshlyz408` | 训练 300 次迭代（经 MCP 提交） | Completed，登记为 `legged-policy-dev:3` |
| `lime_kale_9z422bpb09` | 失败样例（错误的任务 ID） | Failed，根因可见 |
| `modest_drain_xh9j4spqsx` | 双卡分布式训练（GPU 被开发容器占用时提交） | 先排队，GPU 释放后自动开始，Completed |

---

## 目录

1. [PoC 目标与范围](#1-poc-目标与范围)
2. [验证环境](#2-验证环境)
3. [部署](#3-部署)
4. [结果总览](#4-结果总览)
5. [研发流程](#5-研发流程)
6. [Agent 接入](#6-agent-接入)
7. [平台与安全要点](#7-平台与安全要点)
8. [已知限制与未覆盖项](#8-已知限制与未覆盖项)
9. [下一步建议](#9-下一步建议)
10. [附录](#附录)

---

## 1. PoC 目标与范围

| 需求 | PoC 要证明什么 |
|---|---|
| ① 已有 GPU 虚拟机可用 | 以独立虚拟机形式提供的 GPU（试用计划为 2 台 8 卡 H100）能成为 Azure ML 的计算；Azure ML 的托管计算（计算实例 / 计算集群）不能纳入已有虚拟机 |
| ② 研发体验一致 | 与常见机器学习平台的工作方式一致：GPU 开发容器调试、自定义镜像、挂载数据集、一键提交训练、看曲线和日志、多卡训练、登记模型 |
| ③ Agent 优先 | Coding agent（Codex、Cursor、GitHub Copilot）能通过 CLI / MCP / Skill 完成上述全部操作，比图形界面更重要 |
| ④ 数据与安全 | 数据和镜像只走私网；作业用托管身份访问数据，不分发密钥；研发以个人身份登录，按角色授权 |

## 2. 验证环境

![Azure ML GPU 研发平台架构](images/azureml-gpu-dev-architecture.png)

_目标架构：多台 GPU 虚拟机以 flex node 加入同一个 AKS；PoC 中为一台双卡 H100 虚拟机。下图为本次验证的逻辑视图。_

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
  subgraph AKS["AKS（工作区订阅）"]
    CP["托管控制面<br/>flex 节点池"]
    SYS["系统节点池<br/>Azure ML 扩展 · Volcano<br/>Unbounded-Net · GPU Operator"]
  end
  subgraph GPU["GPU 虚拟机（已有，另一订阅 / 区域）"]
    FN["flex node 代理<br/>kubelet · containerd · NVIDIA 运行时"] --> POD["开发容器 / 训练作业<br/>2 × H100"]
  end
  MCP & CLI --> WS
  WS -- "挂载计算 · 下发作业" --> CP
  FN -- "加入集群（托管身份）" --> CP
  SYS -. "Pod 网络（VNet 对等互联）" .- FN
  POD -- "VNet 对等互联 · 私有终结点" --> ST & DL & ACR
```

| 项 | 配置 |
|---|---|
| GPU 虚拟机 | `Standard_NC80adis_H100_v5`（2 × H100 NVL，NVLink，80 vCPU，640 GiB），Ubuntu 24.04（内核 7.0），NVIDIA 驱动 620.70.10（主机预装）；位于另一个订阅（同一租户）、另一个区域，与 AKS 之间 Pod 往返约 180 ms |
| AKS | 1.36.2，不带内置网络插件，系统节点 1 × `Standard_D8s_v4`，flex 节点池 `flexgpu`；位于工作区订阅和区域 |
| flex node | AKS flex node（公开预览）：Flex Node 代理 v0.3.0，主机以系统分配托管身份认证；Pod 网络 Unbounded-Net v0.21.0；GPU Operator v26.7.2（驱动由主机提供） |
| 接入 Azure ML | Azure ML 扩展 1.1.119（仅训练）直接装在 AKS 上，挂载为 Kubernetes 计算 `flex-h100`；实例类型 `gpu-1`（1 GPU / 35 CPU / 282 GiB）、`gpu-2`（2 GPU / 70 CPU / 564 GiB）、`cpu-4` |
| 网络 | GPU 虚拟机所在 VNet 与工作区 VNet 跨区域对等互联，并链接全部私有 DNS 区域；工作区存储、数据湖、ACR 只开私有终结点 |
| 镜像 | 私有 ACR 关联为工作区镜像仓库；开发镜像 `pytorch-dev`、`isaaclab-dev` 在 AKS 集群内构建（kaniko），经私有终结点推送 |
| 身份 | 计算使用托管身份访问存储和镜像；研发以 Entra ID 个人账号登录，授予 AzureML Data Scientist、存储数据角色、AcrPush |
| 研发工具 | `amlx` 0.1.0（CLI + MCP 服务器，基于 Azure ML SDK v2 / MCP SDK 2.x）、Agent Skill `azureml-gpu` |
| 部署方式 | Terraform（`azureml-compute.tf`、`peering.tf`、`ml-users.tf`）、`deploy/scripts/11-azureml-compute.sh`，见第 3 节 |

## 3. 部署

本方案独立于 OSMO 仿真调度方案（[README](../README.zh-CN.md) 中的方案 A），只依赖 Azure ML 工作区及其私网数据组件。

| 组件 | 做法 |
|---|---|
| GPU 虚拟机 | 已有的 GPU 虚拟机，预装 NVIDIA 驱动。以 AKS flex node（公开预览）加入专用 AKS：主机上的 flex node 代理在 systemd-nspawn 隔离环境中运行 kubelet 和 containerd，自动配置 NVIDIA 运行时（CDI）。主机用自身的托管身份认证（池范围的 Flex Node Agent Role），可以在其他订阅、其他区域 |
| AKS | Terraform `aml_compute_enabled`（`infra/terraform/azureml-compute.tf`）：不带内置网络插件（`network_plugin = "none"`），本地账号开启（Azure ML 扩展的要求），系统节点池位于工作区 VNet 的子网中，另有 flex 节点池 |
| Pod 网络 | Unbounded-Net：AKS 节点与 flex node 各为一个 Site，经 VNet 对等互联三层互通（`SitePeering`，节点间网状直连，不需要 WireGuard 网关） |
| GPU 组件 | NVIDIA GPU Operator，关闭 driver 和 toolkit（驱动由主机提供），提供设备插件、GFD 和 DCGM 指标 |
| 接入 Azure ML | Azure ML 扩展直接装在 AKS 上（`managedClusters`，`enableTraining=True`），挂载为 Kubernetes 计算，计算身份为用户分配托管身份（已有存储、AzureML、ACR 的数据面角色）。不需要 Azure Arc |
| 实例类型 | Kubernetes `InstanceType` 资源，`nodeSelector` 指向 flex 节点池：按节点 GPU 数生成 `gpu-1`、`gpu-2` …（CPU、内存按 GPU 平分可分配资源的 90 %），另有 `cpu-4`。GPU 只能写在 `limits` 中 |
| 网络 | GPU 虚拟机所在 VNet 与工作区 VNet **对等互联**，并链接全部私有 DNS 区域（`infra/terraform/peering.tf`，`peered_vnets`）：主机拉取镜像、作业读写数据都直接走私有终结点。私有 DNS 链接启用 `NxDomainRedirect`，不在区域中的公网域名仍按公网解析。两侧网段（含 Pod / Service 网段）不能重叠 |
| 镜像 | 私有 ACR 关联为工作区的容器注册表，计算以托管身份拉取 |
| 用户权限 | `ml_users`（`infra/terraform/ml-users.tf`）：AzureML Data Scientist、工作区存储和数据湖的 Storage Blob Data Contributor、ACR 的 AcrPush |

部署步骤（订阅需先注册预览功能 `Microsoft.ContainerService/AKSFlexNodePreview`、`PutMachinePreview`）：

```bash
# 1. Terraform：aml_compute_enabled = true；peered_vnets 加入 GPU 虚拟机的 VNet；ml_users 加入研发的 Entra object ID
terraform -chdir=infra/terraform apply
# 2. 集群组件：Unbounded-Net（FLEX_NODE_CIDRS = GPU 虚拟机的网段）、GPU Operator、Azure ML 扩展、挂载计算、工作区镜像仓库
FLEX_NODE_CIDRS=<GPU 虚拟机网段> deploy/scripts/11-azureml-compute.sh all
# 3. 每台 GPU 虚拟机：经 az vm run-command 引导，不需要 SSH（主机需专用，会停用主机上的 Docker）
deploy/scripts/11-azureml-compute.sh join <GPU 虚拟机资源 ID>
deploy/scripts/11-azureml-compute.sh instance-types
# 4. 研发工具与开发镜像
uv tool install -e tools/azureml-agent && amlx init --subscription ... --resource-group ... --workspace ... \
  --compute flex-h100 --instance-type gpu-1 --kubeconfig ~/.kube/<aks>-admin.yaml
amlx env build pytorch-dev  tools/azureml-agent/environments/pytorch-dev  --builder cluster
amlx env build isaaclab-dev tools/azureml-agent/environments/isaaclab-dev --builder cluster
```

移除一台主机：`11-azureml-compute.sh remove <GPU 虚拟机资源 ID>`（排空节点、重置主机、删除节点和 Machine 资源、删除角色分配）。flex node 的原理、网络规划和注意事项见 [aks-flex-node.md](aks-flex-node.md)。

### 开发者工具：`tools/azureml-agent`

| 部分 | 内容 |
|---|---|
| `amlx` CLI | `status`、`dev start/connect/list/stop/ssh-config/jupyter`、`run`、`job status/logs/metrics/wait/cancel/list`、`model register`、`list data/models/environments`、`env build/create` |
| `amlx-mcp` | 15 个 MCP 工具（stdio），见 6.1 |
| `skills/azureml-gpu/SKILL.md` | Agent Skills 开放标准；Codex、Cursor、Copilot 读取 `~/.agents/skills/`，Claude Code 读取 `~/.claude/skills/` |
| `environments/` | `pytorch-dev`、`isaaclab-dev`：官方镜像 + `openssh-server` + JupyterLab + MLflow（`isaaclab-dev` 另带“Isaac Lab”Jupyter 内核） |
| `examples/legged-train` | Isaac Lab + rsl_rl 训练作业：TensorBoard 指标每 30 秒同步到 MLflow（Studio 中实时曲线）、TensorBoard 服务、导出 ONNX 到 `outputs/model` |

## 4. 结果总览

**平台接入**

| # | 验证项 | 需求 | 结果 |
|---|---|---|---|
| P1 | 已有 GPU 虚拟机以 AKS flex node 接入，作为 Azure ML 计算 `flex-h100` 可用 | ① | ✅ 主机引导约 2 分钟；主机停机再启动后自动重新加入 |
| P2 | 作业容器内 GPU 可用，MLflow 自动配置 | ① | ✅ `NVIDIA H100 NVL`，`cuda True`，`MLFLOW_TRACKING_URI` 已设置 |
| P3 | 作业与研发机经私网访问存储、数据湖、镜像仓库 | ④ | ✅ 跨订阅、跨区域 VNet 对等互联，不依赖公网 |
| P4 | 研发以个人身份登录，按角色授权；作业和主机不使用密钥 | ④ | ✅ 托管身份 |
| P5 | GPU 被占用时新作业排队，释放后自动开始 | ② | ✅ Volcano 调度 |

**研发体验**

| # | 验证项 | 需求 | 结果 |
|---|---|---|---|
| D1 | GPU 开发容器：JupyterLab、VS Code、SSH | ② | ✅ 提交到三个服务就绪约 2 分 15 秒（镜像已缓存） |
| D2 | 自定义镜像：Dockerfile 构建并登记为环境 | ② | ✅ `pytorch-dev` 约 11 分钟，`isaaclab-dev` 约 12 分钟（构建在 GPU 节点上进行，镜像跨区域推送到私有 ACR） |
| D3 | 数据集只读挂载 | ② | ✅ 数据湖中 1,200 个场景直接读取（需为 flex node 补充 FUSE 设备，见第 8 节） |
| D4 | 提交训练、实时曲线 | ② | ✅ 300 次迭代：提交到开始约 12 分钟（首次跨区域拉取约 15 GB 镜像约 8 分钟），运行约 6 分钟；训练中每 30 秒更新曲线 |
| D5 | 失败排查：错误信息与根因日志 | ② | ✅ 状态中给出失败摘要，日志尾部给出根因 |
| D6 | 登记模型，关联来源作业 | ② | ✅ `legged-policy-dev:3`，产物可下载 |
| D7 | 多卡分布式训练（PyTorch DDP，2 × H100） | ② | ✅ NCCL all-reduce 总线带宽约 197 GB/s（NVLink） |

**Agent**

| # | 验证项 | 需求 | 结果 |
|---|---|---|---|
| A1 | MCP 服务器通过标准 stdio 协议提供 15 个工具 | ③ | ✅ |
| A2 | 经 MCP 提交训练、读取指标与日志、登记模型 | ③ | ✅ D4、D6 均经 MCP 完成 |
| A3 | CLI 与 MCP 输出一致（结构化 JSON） | ③ | ✅ |
| A4 | Agent Skill 符合 Agent Skills 开放标准，Codex / Cursor / Copilot 通用 | ③ | ✅ |
| A5 | 在 Codex、Cursor、GitHub Copilot 中的实际对话演示 | ③ | ✅ Codex（S11）、Cursor（S12）、GitHub Copilot（S9、S13），见 6.4 |

---

## 5. 研发流程

### 5.1 查看算力

研发（或 agent）首先查看有哪些 GPU、每种实例类型给多少资源、上面正在跑什么：

```console
$ amlx status
{
  "workspace": "<workspace>",
  "computes": [
    {
      "name": "flex-h100",
      "type": "kubernetes",
      "state": "Succeeded",
      "kind": "AKS",
      "instance_types": {
        "cpu-4": {"gpu": 0, "cpu": "4",  "memory": "16Gi"},
        "gpu-1": {"gpu": 1, "cpu": "35", "memory": "282Gi"},
        "gpu-2": {"gpu": 2, "cpu": "70", "memory": "564Gi"}
      },
      "active_jobs": ["patient_bee_pjshlyz408 (Queued)", "lime_kale_9z422bpb09 (Queued)", "..."]
    }
  ]
}
```

![S1](images/azureml-poc/s1-compute.png)

*图 S1：Studio → Compute → Kubernetes clusters → `flex-h100`：集群为 AKS `aks-osmo-flex-wus3`，计算类型 Kubernetes，Allocation state 为 Succeeded，挂载到 `azureml-jobs` 命名空间，使用用户分配托管身份；实例类型 `gpu-1`、`gpu-2`、`cpu-4` 都通过 Node selector `osmo.flex/pool: flexgpu` 落到 flex 节点池*

### 5.2 自定义镜像

开发容器的镜像需要包含 `openssh-server`（Azure ML 通过容器内部的 SSH 启动 JupyterLab、VS Code 和 SSH 服务）。`environments/` 下提供两个开发镜像：

| 环境 | 内容 |
|---|---|
| `pytorch-dev` | NGC PyTorch 25.10 + openssh-server + JupyterLab + TensorBoard + MLflow |
| `isaaclab-dev` | Isaac Lab 2.1 + openssh-server + JupyterLab（含“Isaac Lab (Isaac Sim Python)”内核）+ MLflow |

一条命令完成构建、推送和登记（在 AKS 集群内用 kaniko 构建，经私有终结点推送到私有 ACR）：

```console
$ amlx env build isaaclab-dev environments/isaaclab-dev --tag 2 --builder cluster
{
  "name": "isaaclab-dev",
  "version": "2",
  "image": "<registry>.azurecr.io/amlx/isaaclab-dev:2",
  "registry": "<registry>",
  "builder": "cluster",
  "build": "completed",
  "build_id": "build-ec2ee97d"
}
```

![S2](images/azureml-poc/s2-environments.png)

*图 S2：Studio → Environments → Custom environments：`isaaclab-dev:2`、`pytorch-dev:2`，均在 AKS 集群内构建（built from … (cluster)）*

### 5.3 GPU 开发容器

开发容器是 Azure ML 的**交互式作业**：容器在 GPU 上常驻，附带 JupyterLab、VS Code、SSH，本地代码目录作为工作目录，数据集只读挂载，到时间自动停止。

```console
$ amlx dev start --name isaac-dev --hours 1 --code . --env isaaclab-dev --data scenes=pointfoot-sim2sim-scenarios:2
{
  "name": "bold_feast_6jxjp4p4xl",
  "status": "Running",
  "services": {
    "jupyter": {"type": "JupyterLab", "status": "Running", "endpoint": "https://<node>.westus3.nodes.azureml.ms:8889"},
    "vscode":  {"type": "VSCode",     "status": "Running", "endpoint": "vscode://ms-toolsai.vscode-ai/interactiveSession?runUri=..."},
    "ssh":     {"type": "SSH",        "status": "Running"}
  },
  "vscode_remote_ssh": "amlx dev ssh-config bold_feast_6jxjp4p4xl [--jump <host in the workspace network>] -> ...",
  "jupyterlab_over_ssh": "amlx dev jupyter bold_feast_6jxjp4p4xl -> forward the printed port ..."
}
```

作业 02:37:37 创建，约 2 分 15 秒后三个服务全部就绪（镜像已缓存）。`pytorch-dev` 开发容器同样约 2 分 15 秒（`lime_candle_vd2d3bwp64`）。

**连接方式：SSH 隧道（推荐）。** Studio 给出的 JupyterLab / VS Code 浏览器地址只能从工作区所在的私网访问，并且要用作业所有者的账号登录。研发的笔记本通常不满足这两个条件，所以 PoC 统一使用 SSH：连接经作业的 WebSocket 代理建立，凭据是代理所在机器上的 `az login` 身份，浏览器不参与登录。JupyterLab 和 VS Code 都走这条 SSH 连接。

```console
$ amlx dev ssh-config bold_feast_6jxjp4p4xl --jump <跳板机> --alias aml-isaac-dev --raw >> ~/.ssh/config
$ ssh aml-isaac-dev 'ls ~/work/inputs/scenes'   # 首次连接确认容器主机指纹
robot
scenarios.json
$ amlx dev jupyter bold_feast_6jxjp4p4xl --host aml-isaac-dev
```

- **跳板机**：位于工作区网络中、已 `az login` 并安装 Azure CLI ml 扩展的任一机器（PoC 中为开发机）。研发机本身就在该网络中（例如经 VPN 接入）时，不需要 `--jump`。
- **公钥**：笔记本的公钥需要在启动开发容器时一并传入（`amlx init --ssh-key "~/.ssh/id_rsa.pub,<笔记本公钥>"`，逗号分隔多个）。
- **目录**：代码在 `~/work`，挂载的数据集在 `~/work/inputs/<名称>`。

![S3](images/azureml-poc/s3-jupyter.png)

*图 S3：经 SSH 端口转发在本机浏览器打开 JupyterLab：“Isaac Lab (Isaac Sim Python)”内核中 `nvidia-smi` 显示 H100 NVL（驱动 620.70.10）；左侧为工作目录，`inputs` 下是挂载的数据集，`job.yml`、`train.sh` 为上传的代码*

![S4](images/azureml-poc/s4-vscode.png)

*图 S4：VS Code Remote-SSH 连接 `aml-isaac-dev`：打开 `~/work` 中的训练脚本 `train.sh`，终端运行 `nvidia-smi`*

![S5](images/azureml-poc/s5-ssh.png)

*图 S5：笔记本上 `ssh aml-isaac-dev`：经跳板机上的 Azure ML 连接器建立连接，首次确认容器主机指纹后登录，`nvidia-smi -L` 显示 H100 NVL*

![S6](images/azureml-poc/s6-interactive-services.png)

*图 S6：Studio → Jobs → `dev-containers` → `isaac-dev` → Debug and monitor：jupyter、vscode、ssh 三个服务均为 Running；概述页记录了计算 `flex-h100`、实例类型 `gpu-1`、环境 `isaaclab-dev:2`、挂载的数据资产 `pointfoot-sim2sim-scenarios:2` 和代码的 Git 分支*

> 交互式服务只有**作业所有者**能访问（SSH 以作业所有者的 `az login` 身份建立代理连接，并校验容器中登记的公钥）；开发容器在 `--hours` 到期后自动停止，也可以用 `amlx dev stop` 或让 agent 关闭，避免长期占用 GPU。

### 5.4 数据集挂载

数据湖中的场景集（Azure ML 数据资产 `pointfoot-sim2sim-scenarios:2`）以只读方式挂载，在命令中用 `${{inputs.<名称>}}` 引用：

```console
$ amlx run --env pytorch-dev --instance-type cpu-4 --data scenes=pointfoot-sim2sim-scenarios:2 \
    -- 'ls -la ${{inputs.scenes}}; python -c "...json.load(...)..."'
$ amlx job logs khaki_piano_ln2t6s75my
dr-xr-xr-x 2 root root      0 Dec 17 02:35 robot
-r-xr-xr-x 1 root root 586907 Nov 10 03:55 scenarios.json
.../INPUT_scenes/scenarios.json dict 9
```

`scenarios.json` 的 `scenarios` 字段包含 1,200 个场景（在开发容器中读取确认）。

### 5.5 提交训练与实时曲线

训练作业定义在 `examples/legged-train/job.yml`（环境 `isaaclab-dev`、计算 `flex-h100`、实例类型 `gpu-1`、TensorBoard 服务）。由 agent 经 MCP 调用 `aml_submit_job` 提交，覆盖训练仓库、任务 ID 和迭代次数：

```json
aml_submit_job({
  "yaml_file": "examples/legged-train/job.yml",
  "name": "legged-train-300",
  "overrides": {"environment_variables.TRAIN_REPO": "<TRAIN_REPO>",
                "environment_variables.TRAIN_TASK": "<TRAIN_TASK>",
                "environment_variables.MAX_ITERATIONS": "300"}
})
→ {"name": "patient_bee_pjshlyz408", "status": "Starting", "studio_url": "https://ml.azure.com/runs/patient_bee_pjshlyz408?..."}
```

训练器（rsl_rl）只写 TensorBoard。作业中的 `tb2mlflow.py` 每 30 秒把标量同步到 MLflow，所以**训练期间**就能读取曲线。`aml_job_metrics` 返回的历史曲线（节选）：

```text
Train.mean_reward          50 个点：第 0 次 -5.77 → 第 150 次 -3.84 → 第 294 次 -3.71
Train.mean_episode_length  50 个点：第 0 次 24.0  → 第 150 次 29.7  → 第 294 次 34.98
tb2mlflow: logged 864 points
```

时间线：02:10:05 提交 → 02:22:27 开始运行（首次从私有 ACR 跨区域拉取约 15 GB 的 Isaac Lab 镜像，用时 7 分 41 秒）→ 02:28:27 完成。导出的策略位于 `outputs/model`：

```console
exporting logs/rsl_rl/<experiment>/2026-12-17_02-22-16/model_300.pt
-rw-r--r-- 1 root root 467240 Dec 17 02:27 encoder.onnx
-rw-r--r-- 1 root root 765823 Dec 17 02:27 policy.onnx
-rw-r--r-- 1 root root     41 Dec 17 02:27 source_commit
```

![S7](images/azureml-poc/s7-metrics.png)

*图 S7：Studio → Jobs → `legged-locomotion` → `legged-train-300`（`patient_bee_pjshlyz408`）→ Metrics：训练写出的 36 个指标（奖励分项、episode 长度、损失等）由 `tb2mlflow.py` 同步为 MLflow 曲线*

![S8](images/azureml-poc/s8-outputs.png)

*图 S8：同一作业 → Outputs + logs：`outputs/model` 下的 `encoder.onnx`、`policy.onnx`、`source_commit`、`train.json`，以及 `outputs/run` 中的导出目录、参数、TensorBoard 事件文件和检查点（`model_0.pt` … `model_300.pt`）*

> 300 次迭代只用于验证流程，奖励仍在上升阶段，不代表策略质量。训练使用固定随机种子，曲线与此前在单卡 H100 环境中的验证结果一致。

### 5.6 多卡分布式训练

同一台虚拟机的两张 H100 通过作业的 `distribution` 运行 PyTorch DDP，实例类型 `gpu-2`：

```yaml
command: python train_ddp.py
environment: azureml:pytorch-dev@latest
compute: azureml:flex-h100
distribution: {type: pytorch, process_count_per_instance: 2}
resources: {instance_count: 1, instance_type: gpu-2}
```

提交时 `isaac-dev` 开发容器正占用一张 GPU，作业排队（P5）：

```console
$ kubectl -n azureml-jobs describe podgroup ...
  Normal   Unschedulable  volcano  resource in cluster is overused
$ amlx job status modest_drain_xh9j4spqsx
  "status": "Queued"
```

关闭开发容器后作业自动开始并完成：

```console
$ amlx job logs modest_drain_xh9j4spqsx
world=2 nccl=(2, 27, 7) allreduce_busbw=197.4 GB/s
done loss 0.0015849806368350983
```

总线带宽约 197 GB/s，说明两张卡之间走 NVLink。跨节点（两台 8 卡）分布式训练使用同样的 `distribution`，把 `instance_count` 设为 2。

### 5.7 排查失败

样例作业故意使用了不存在的任务 ID。Agent 先调用 `aml_job_status` 拿到失败摘要，再用 `aml_job_logs` 读取日志尾部，直接定位根因：

```console
$ amlx job status lime_kale_9z422bpb09
"status": "Failed",
"error": "Execution failed. User process 'bash' exited with status code 1. Please check log file 'user_logs/std_log.txt' for error details. Error: Traceback ...",
"hint": "read the tail of the log with job logs for the root cause"

$ amlx job logs lime_kale_9z422bpb09 --tail 8
    _check_name_exists(ns, name)
    raise error.NameNotFound(
gymnasium.error.NameNotFound: Environment `Isaac-Legged-Wrong-Task` doesn't exist.
```

![S9](images/azureml-poc/s9-agent-debug.png)

*图 S9：GitHub Copilot CLI（GPT 模型）中提问“上一次训练为什么失败”：agent 经 MCP 调用工具，定位到失败作业 `lime_kale_9z422bpb09`，引用根因日志 `gymnasium.error.NameNotFound`，给出修改建议，并指出同日的 `legged-train-300` 已成功完成*

### 5.8 登记模型

Agent 调用 `aml_register_model`，把作业输出的 `outputs/model` 登记为新版本，路径和标签指向来源作业：

```console
aml_register_model(job="patient_bee_pjshlyz408", path="outputs/model", model_name="legged-policy-dev", ...)
{
  "name": "legged-policy-dev",
  "version": "3",
  "path": "azureml://.../datastores/workspaceartifactstore/paths/ExperimentRun/dcid.patient_bee_pjshlyz408/outputs/model",
  "tags": {"iterations": "300", "trainer": "isaaclab-2.1 + rsl_rl", "source_job": "patient_bee_pjshlyz408"}
}
```

研发用个人身份即可下载产物（`az ml job download --output-name default` 得到 `policy.onnx`、`encoder.onnx`）。

![S10](images/azureml-poc/s10-model.png)

*图 S10：Studio → Models：`legged-policy-dev` 第 3 版，实验 `legged-locomotion`，Job (Run ID) 指向 `patient_bee_pjshlyz408`，标签记录迭代次数和来源作业*

---

## 6. Agent 接入

### 6.1 MCP 工具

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

### 6.2 Agent Skill

`skills/azureml-gpu/SKILL.md` 遵循 Agent Skills 开放标准，告诉 agent：

- 每个任务先调用 `aml_status` 了解容量；
- 四类常见意图（开发容器、训练、进展与排障、登记模型）分别如何完成；
- 作业内的约定（`./outputs`、`${{inputs.*}}`、MLflow、TensorBoard 同步）；
- 推荐的调试闭环（开发容器复现 → 短作业验证 → 正式训练 → 登记）；
- 汇报时必须给出作业名、状态、Studio 链接和关键指标。

### 6.3 各 agent 的配置

| Agent | Skill | MCP |
|---|---|---|
| Codex（CLI / IDE / App） | `~/.agents/skills/azureml-gpu` | `codex mcp add azureml -- amlx-mcp` |
| Cursor | `~/.agents/skills/azureml-gpu` | `~/.cursor/mcp.json`：`{"mcpServers": {"azureml": {"command": "amlx-mcp"}}}` |
| GitHub Copilot（VS Code 聊天） | `~/.agents/skills/azureml-gpu` | 工作区 `.vscode/mcp.json`：`{"servers": {"azureml": {"type": "stdio", "command": "amlx-mcp"}}}` |
| GitHub Copilot CLI | `~/.agents/skills/azureml-gpu` | `~/.copilot/mcp-config.json`：`{"mcpServers": {"azureml": {"type": "local", "command": "amlx-mcp", "args": [], "tools": ["*"]}}}` |
| Claude Code | `~/.claude/skills/azureml-gpu` | `claude mcp add azureml -- amlx-mcp` |

### 6.4 对话演示

同一个训练代码目录，三个 agent 接力完成“开发容器 → 训练 → 登记模型”。三者使用同一份 Skill 和同一个 MCP 服务器，没有针对单个 agent 的适配。

**S11 Codex**：“现在有哪些 GPU 可用？用 isaaclab-dev 开一个开发容器”。Codex 先读取 Skill，确认 GPU 空闲后，用 `gpu-1` 规格启动 `isaaclab-dev` 开发容器，并给出 SSH 连接命令和 Studio 链接；容器 4 小时后自动停止。

![S11](images/azureml-poc/s11-codex.png)

**S12 Cursor**：“用 job.yml 训练 300 次迭代，告诉我奖励是否在上升”。Agent 读取 `job.yml`，把默认的 2000 次迭代改为 300 后提交。它发现 GPU 正被 S11 的开发容器占用，说明作业正在排队（Volcano 调度，对应 P5），并设置了监视任务：作业开始后跟踪 `Train.mean_reward`，训练结束后再给出结论。

![S12](images/azureml-poc/s12-cursor.png)

**S13 GitHub Copilot（CLI）**：“把这次训练的模型登记为 legged-policy-dev”。Copilot 经 MCP 调用 `aml_list_jobs` 找到刚完成的训练作业，再调用 `aml_register_model`，登记为 `legged-policy-dev` 的新版本，并关联来源作业。

![S13](images/azureml-poc/s13-copilot.png)

演示脚本见 [azureml-gpu-dev-demo.md](azureml-gpu-dev-demo.md)。

---

> S11–S13 为 agent 对话截图，与 GPU 的接入方式无关；截图中的计算名与作业名来自早前的验证轮次。

---

## 7. 平台与安全要点

| 要点 | PoC 中的表现 |
|---|---|
| 托管控制面 | Kubernetes 控制面由 AKS 托管，GPU 虚拟机只运行 flex node 代理；不需要自建 Kubernetes，也不需要 Azure Arc |
| GPU 机器无需公网入站 | flex node 主动连接 AKS API Server；AKS 节点与 flex node 之间、作业与数据之间都经 VNet 对等互联走私网；主机运维用 `az vm run-command`，不开放 SSH |
| 数据只走私网 | 工作区存储、数据湖、ACR 关闭公网访问；GPU 机器所在 VNet 对等互联并链接私有 DNS 区域；`NxDomainRedirect` 保证其他公网域名仍可解析 |
| 不分发密钥 | 主机以托管身份加入集群（池范围的 Flex Node Agent Role）；计算使用托管身份读写存储、拉取镜像；研发用个人 Entra ID；镜像构建使用研发的短时令牌（临时 Secret，构建后删除） |
| 最小权限 | 研发授予 AzureML Data Scientist、两个存储的 Blob 数据角色、AcrPush；ACR 不开放 ACR Tasks 网络旁路 |
| 交互式服务访问控制 | JupyterLab / VS Code / SSH 只有作业所有者能访问；SSH 隧道中的 JupyterLab 只监听容器本地端口；开发容器到期自动停止 |
| 可追溯 | 作业、开发容器、指标、模型版本、环境都记录在工作区；模型版本关联来源作业 |
| 排队与隔离 | Volcano 按实例类型排队调度；GPU 被占用时新作业等待，不会超额分配 |

## 8. 已知限制与未覆盖项

| 项 | 说明 |
|---|---|
| flex node 为公开预览 | 官方说明不建议直接用于生产，预览期可获得产品团队支持；正式上线前确认功能状态。含 flex 节点池的 AKS 不能停止，flex 节点池只能通过 CLI / API 管理 |
| flex node 缺少 FUSE 设备 | 当前版本（代理 v0.3.0）把 GPU、InfiniBand、`/dev/kvm` 等设备透传进工作节点，但没有 `/dev/fuse`，Azure ML 的数据集只读挂载报 `PyFuseError`。PoC 中在主机上补充（`systemctl set-property … DeviceAllow=/dev/fuse rwm` + `machinectl bind kube1 /dev/fuse`）后挂载正常；该方式在主机重启后失效。已整理为产品反馈 |
| 主机需专用 | 引导会屏蔽主机上的 Docker，主机自带的 containerd 也需停用（PoC 中手工停用）；主机上原有的容器负载需迁走 |
| 系统盘空间 | 镜像和容器数据位于主机系统盘。PoC 中系统盘剩余空间不足，拉取 15 GB 镜像时节点进入磁盘压力状态，作业被驱逐；腾出空间后恢复。正式环境需按镜像规模规划系统盘 |
| 跨区域拉取镜像 | GPU 虚拟机与 ACR 不在同一区域时首次拉取较慢（15 GB 镜像约 8 分钟）。正式环境建议 GPU 与工作区同区域，或为 ACR 开启异地复制；试用前预拉常用镜像 |
| 开发容器镜像要求 | 镜像必须包含 `openssh-server`，否则交互式服务无法启动。官方框架镜像需在其基础上构建开发镜像（本 PoC 已提供两个） |
| 镜像构建方式 | 私有 ACR 只允许私网访问时，ACR Tasks 快速构建（`az acr build`）会被拒绝；PoC 改为在 AKS 集群内用 kaniko 构建。ACR 允许 Tasks 访问的环境可直接用 `--builder acr` |
| 工作区镜像仓库只能关联一次 | Terraform 中设置会重建工作区，PoC 用 `az ml workspace update` 补充关联，Terraform 忽略该字段 |
| 浏览器访问交互式服务 | Studio 中的 JupyterLab / VS Code 地址只能从工作区私网访问，且需以作业所有者账号登录（跨租户来宾账号不可用）。PoC 改用 SSH 隧道（`amlx dev ssh-config` / `amlx dev jupyter`），从任意机器经跳板机使用 |
| SSH 首次连接 | 每个开发容器的主机密钥不同，首次 `ssh` 需确认指纹；跳板机上的 Azure CLI 需安装 `websockets` 包。跳板机若启用了即时访问（JIT），需先申请端口 22 |
| 单机 PoC | 验证了单机双卡分布式训练，未验证多节点。正式试用中两台 8 卡虚拟机都以 flex node 加入，按卡数定义实例类型（`gpu-8` 等），通过作业的 `distribution` 和 `instance_count: 2` 运行 16 卡训练；ND 系列的 InfiniBand 需额外验证 |
| 推理部署 | PoC 只启用了训练（`enableTraining`），未验证在该计算上部署在线推理 |
| 与其他平台的 skill 并存 | 同一台机器上若还装有其他训练平台的 skill（例如 OSMO），“上一轮训练为什么失败”这类不提平台的问题可能被路由到别的 skill。`azureml-gpu` 的描述已写明：不指名平台时由它处理，并给出了排障步骤；只使用 Azure ML 的研发环境不受影响。PoC 中 Codex 和 GitHub Copilot 都出现过这种情况；另外，agent 必须配置好 `azureml` MCP 服务器（6.3），否则它拿不到 `aml_*` 工具，更容易选错 skill |

## 9. 下一步建议

1. **准备试用环境**：
   - 在靠近数据所在地的 Azure 区域创建工作区、私有存储和镜像仓库，以及 Azure ML 计算用的 AKS（`aml_compute_enabled`）；
   - 两台 8 卡 H100 虚拟机与工作区同区域，所在 VNet 与工作区 VNet 对等互联，以 flex node 加入 AKS（`11-azureml-compute.sh join`）；系统盘按镜像规模预留空间；
   - 定义 `gpu-1`、`gpu-4`、`gpu-8` 等实例类型（`11-azureml-compute.sh instance-types`）。
2. **镜像与数据**：构建团队常用镜像（在 `isaaclab-dev`、`pytorch-dev` 基础上扩展），预拉到两台节点；把首批数据集登记为数据资产。
3. **研发接入**：为研发成员授权（`ml_users`），分发 `amlx` 和 agent 配置，按演示脚本做一次现场培训。
4. **分布式训练**：迁移一个现有训练任务，验证 16 卡跨节点分布式训练与检查点续训。
5. **持续改进**：跟进 flex node 的 FUSE 设备支持和正式发布；根据研发反馈扩充 MCP 工具（例如超参搜索、对比两个作业的指标）。

---

## 附录

### 附录 A：研发团队使用说明

#### 一次性准备

```bash
az login                                                   # 个人 Entra ID 账号
uv tool install <amlx 安装地址>                            # 安装 amlx（CLI + MCP 服务器）
amlx init --subscription <订阅> --resource-group <资源组> --workspace <工作区> \
  --compute <GPU 计算名> --instance-type gpu-1
amlx status                                                # 能看到 GPU 计算即可
/opt/az/bin/python3 -m pip install websockets              # SSH 代理依赖（在运行代理的机器上；路径以 Azure CLI 安装方式为准）
mkdir -p ~/.agents/skills && cp -r skills/azureml-gpu ~/.agents/skills/   # Agent Skill
```

再按 6.3 为自己使用的 agent 配置 MCP。研发机需要能访问工作区的私有存储（位于 Azure VNet 中，或经 VPN 接入）。

#### 常用操作

| 想做的事 | 对 agent 说 | CLI |
|---|---|---|
| 看 GPU | “现在有哪些 GPU 可用？” | `amlx status` |
| 开发容器 | “用 isaaclab-dev 开一个开发容器，挂载数据集 X” | `amlx dev start --env isaaclab-dev --code . --data x=X` |
| 连开发容器 | “给我 VS Code 的 SSH 配置，并启动 JupyterLab” | `amlx dev ssh-config <作业> [--jump <跳板机>] --raw >> ~/.ssh/config`；`amlx dev jupyter <作业>` |
| 训练 | “用 job.yml 训练 2000 次迭代” | `amlx run -f job.yml --set environment_variables.MAX_ITERATIONS=2000` |
| 多卡训练 | “用两张卡跑这个训练” | 作业 YAML 中 `distribution: {type: pytorch, process_count_per_instance: 2}`，实例类型 `gpu-2` |
| 看进展 | “奖励在上升吗？” | `amlx job metrics <作业> --history` |
| 排障 | “上次训练为什么失败？” | `amlx job status <作业>`、`amlx job logs <作业>` |
| 留模型 | “把 outputs/model 登记为模型 Y” | `amlx model register <作业> outputs/model --name Y` |
| 新镜像 | “在 isaaclab-dev 基础上加装 Z” | `amlx env build my-env ./ctx --builder cluster` |
| 关容器 | “把开发容器关掉” | `amlx dev stop <作业>` |

#### 约定

- 开发容器会占用 GPU，用完请关闭；默认 8 小时后自动停止。
- 训练结果写到 `./outputs`，作业结束后自动保存，可登记为模型。
- 数据集只读挂载；需要保存的数据写到 `./outputs` 或数据湖。
- 作业中 MLflow 已自动配置，`mlflow.log_metric(...)` 即可；只写 TensorBoard 的训练器配合 `tb2mlflow.py`。
- 新镜像需包含 `openssh-server`，建议在已有开发镜像基础上扩展。

### 附录 B：常见问题与处理

| 现象 | 原因 | 处理 |
|---|---|---|
| 作业在 Studio 中长时间显示排队 / 准备中 | 首次在节点上拉取镜像（Isaac Lab 开发镜像约 15 GB）；GPU 虚拟机与 ACR 不在同一区域时更慢 | 属正常现象，之后从节点缓存启动；试用前预拉常用镜像，或让 ACR 异地复制到 GPU 所在区域 |
| 作业被驱逐：`PodEvicted … low on resource: ephemeral-storage`；或新作业失败：`Invalid instance type … exceeded the node size` | flex node 的镜像和容器数据在主机系统盘上，可用空间低于 kubelet 驱逐阈值（约为系统盘的 15 %）时节点进入 DiskPressure | 保证系统盘有足够余量（PoC 中把主机原有的 140 GB 容器数据移到数据盘后恢复）；正式环境按镜像大小规划系统盘 |
| 交互式作业的 JupyterLab / VS Code / SSH 一直 `NotStarted` | 镜像中没有 `sshd`：Azure ML 通过容器内部 SSH 启动这些服务（`system_logs/interactive_capability/ssh_for_internal_use.log`：`/usr/sbin/sshd: No such file or directory`） | 使用带 `openssh-server` 的镜像（`environments/*-dev`） |
| `az acr build` 被 ACR 防火墙拒绝（`client with IP ... is not allowed`），即使开启“Tasks 网络旁路” | 旁路只适用于使用系统分配托管身份令牌的 Task；快速构建使用调用者令牌 | 在 GPU 集群中用 kaniko 构建（`amlx env build --builder cluster`），经私有终结点推送；不放宽 ACR 网络规则 |
| `terraform plan` 要求重建工作区（设置 `container_registry_id`） | provider 将该字段视为 ForceNew | 用 `11-azureml-compute.sh workspace-acr`（`az ml workspace update --container-registry -u`）为尚未关联 ACR 的工作区补充关联（只能一次）；Terraform 中 `ignore_changes` |
| 开发机 `az ml job download` 返回 `AuthorizationPermissionMismatch` | 工作区存储使用身份访问，下载使用用户身份 | `ml_users` 授予 Storage Blob Data Contributor。`amlx job logs` 改用运行记录服务提供的短时链接，不需要该角色 |
| Studio 中的 JupyterLab（`:8889`）连接被关闭，或提示用户无权访问节点、需确认网络 | 交互式服务的浏览器地址只在工作区私网（私有终结点）可达，且只接受作业所有者账号登录；跨租户来宾账号在浏览器中以其主租户身份登录，与作业所有者不一致 | 使用 SSH 隧道：`amlx dev ssh-config <作业> [--jump <私网中的主机>]` 生成 `~/.ssh/config` 条目（ProxyCommand 为 ml 扩展的 WebSocket 连接器，凭据是代理所在机器的 `az login`），VS Code Remote-SSH 直接连接；`amlx dev jupyter` 在容器内启动只监听本地的 JupyterLab，经端口转发访问 |
| `amlx dev jupyter` 启动的 JupyterLab 在 SSH 断开后退出 | 进程随 SSH 会话结束 | 已用 `setsid` 脱离会话 |
| SSH 代理提示安装 `websockets` | Azure CLI 的 ml 扩展依赖 | 一次性安装：`/opt/az/bin/python3 -m pip install websockets`（路径以 Azure CLI 安装方式为准） |
| 集群构建误用了其他集群 | `kubectl` 默认上下文可能指向别的集群 | `amlx` 只使用配置中显式指定的 `kubeconfig`，缺失时报错 |
| 主机上原有的 Docker / containerd 不能用了 | flex node 引导会屏蔽主机的 Docker；主机自带的 containerd 也需停用（PoC 中需手工 `systemctl stop` / `mask`） | GPU 虚拟机作为 flex node 专用；移除节点后 `systemctl unmask docker containerd` 恢复 |
| 管理机无法 SSH 到 GPU 虚拟机 | VNet 对等互联不可传递：管理机所在 VNet 未与 GPU 虚拟机的 VNet 对等 | 用 `az vm run-command` 在主机上执行命令（`11-azureml-compute.sh join/remove` 即如此），不需要 SSH |
