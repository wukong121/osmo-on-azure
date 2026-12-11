# 自有 GPU 机器接入 Azure Machine Learning：agent 友好的开发与训练体验

> 状态（2026-12-10）：已在 westus3 端到端验证。一台自管的 H100 虚拟机（另一个订阅）通过 k3s + Azure Arc 接入 Azure ML，作为 Kubernetes 计算 `h100`；ML 工程师和 coding agent（Codex、Cursor、GitHub Copilot、Claude Code）通过 `amlx` CLI / MCP 服务器 / Agent Skill 使用它：GPU 开发容器（JupyterLab、VS Code、SSH）、训练作业、实时指标、日志、模型登记、自定义镜像。

## 1. 场景

很多团队的 GPU 是**整机的虚拟机或裸金属**（例如 8 卡 H100），研发习惯在机器学习平台上用“开发容器”调试，再提交训练任务。本方案让这类机器直接成为 Azure ML 的计算，研发获得与托管计算一致的体验，平台能力（实验跟踪、模型注册表、数据资产、权限、审计）全部来自 Azure ML：

| 研发习惯的能力 | 在 Azure ML 上的对应 | 本方案的入口 |
|---|---|---|
| GPU 开发容器（Jupyter、VS Code、SSH） | 交互式作业（interactive job）：容器在 GPU 上常驻，附带 JupyterLab、VS Code、SSH 服务 | `amlx dev start` / `aml_dev_start` |
| 自定义镜像 | 环境（environment），镜像存放在工作区的私有 ACR | `amlx env build` / `aml_build_environment` |
| 挂载数据集 | 数据资产以只读方式挂载（`${{inputs.<名称>}}`） | `--data` / `data` 参数 |
| 一键提交训练 | 命令作业（command job），可从 YAML 或命令行提交 | `amlx run` / `aml_submit_job` |
| 训练曲线、日志 | MLflow（作业内预先配置）、运行日志 | `amlx job metrics/logs` / `aml_job_metrics/logs` |
| 模型登记 | 模型注册表，版本与作业关联（血缘） | `amlx model register` / `aml_register_model` |

客户更看重 **agent 能否通过 CLI / MCP / skill 高效使用平台**，而不是前端界面。因此：

- `amlx` CLI 和 `amlx-mcp` MCP 服务器共用一套操作，输出结构化 JSON，人和 agent 看到的是同一份结果；
- Agent Skill（`SKILL.md`）教会 agent 工作流和约定（先看容量、开发容器调试、提交作业、按指标判断收敛、登记模型）；
- 一切都是标准的 Azure ML 对象：在 Studio、`az ml`、SDK 中同样可见可用。

## 2. 架构

本方案独立于 OSMO 仿真调度方案（[README](../README.zh-CN.md) 中的方案 A），只依赖 Azure ML 工作区及其私网数据组件。

![Azure ML GPU 研发平台架构](images/azureml-gpu-dev-architecture.png)

_下面的流程图是同一架构的逻辑视图。_

```mermaid
flowchart LR
  subgraph DEV["开发机"]
    U(("ML 工程师")) --> AG["Coding agent<br/>Codex · Cursor · Copilot · Claude Code"]
    SK["Agent Skill<br/>azureml-gpu"] -.-> AG
    AG -- "MCP（stdio）" --> MCP["amlx-mcp"]
    U --> CLI["amlx CLI"]
    U -. "SSH 隧道<br/>VS Code Remote-SSH · JupyterLab" .-> POD
  end
  subgraph AML["Azure Machine Learning 工作区"]
    WS["作业 · 交互式作业 · MLflow<br/>模型注册表 · 环境 · 数据资产"]
  end
  subgraph DATA["私有终结点（公网关闭）"]
    ST[("工作区存储")]
    DL[("数据湖 ADLS Gen2")]
    ACR[("私有 ACR")]
  end
  subgraph GPU["GPU 虚拟机（自管，另一订阅）"]
    K3S["k3s + NVIDIA 运行时"] --> ARC["Azure Arc 代理"]
    ARC --> EXT["Azure ML 扩展<br/>Volcano 调度 · 作业运行时 · DCGM 指标"]
    EXT --> POD["开发容器 / 训练作业<br/>H100"]
  end
  MCP & CLI --> WS
  WS -- "Azure Relay（仅出站连接）" --> ARC
  POD -- "VNet 对等互联 · 托管身份" --> ST & DL & ACR
```

| 组件 | 做法 |
|---|---|
| GPU 机器 | 单节点 k3s（锁定 Kubernetes 版本：Azure ML 扩展支持 AKS GA 小版本的 N-2），NVIDIA 容器运行时 + device plugin（`deploy/scripts/external/k3s-node.sh <名称> none --gpu --k3s-version ...`） |
| 接入 Azure | Azure Arc（`connectedClusters`）+ Azure ML 扩展（`enableTraining=True`），挂载为 Kubernetes 计算，计算身份为 OSMO 托管身份（已有存储、AzureML、ACR 的数据面角色） |
| 实例类型 | Kubernetes `InstanceType` 资源：`gpu-1`（1 GPU / 16 CPU / 96 GiB）、`cpu-4`。多卡机器按卡数定义（GPU 只能写在 `limits` 中） |
| 网络 | GPU 机器所在 VNet 与 PoC VNet **对等互联**，并链接全部私有 DNS 区域（`infra/terraform/peering.tf`，`peered_vnets`）：作业和开发机直接走私有终结点访问存储、数据湖和 ACR，与“GPU 虚拟机部署在 Azure ML 旁边”的生产拓扑一致。私有 DNS 链接启用 `NxDomainRedirect`，不在区域中的公网存储域名仍按公网解析 |
| 镜像 | 私有 ACR 关联为工作区的容器注册表（`11-azureml-arc-compute.sh workspace-acr`），计算以托管身份拉取 |
| 用户权限 | `ml_users`（`infra/terraform/ml-users.tf`）：AzureML Data Scientist、工作区存储和数据湖的 Storage Blob Data Contributor、ACR 的 AcrPush |

部署（在 GPU 机器上执行前两步）：

```bash
deploy/scripts/external/k3s-node.sh h100-aml none --gpu --data-dir /datadrive/k3s --k3s-version v1.36.7+k3s1
deploy/scripts/11-azureml-arc-compute.sh all        # connect · extension（含已知问题绕过）· attach · instance-types · workspace-acr
# Terraform：peered_vnets（GPU 机器的 VNet）、ml_users（工程师的 Entra object ID）
uv tool install -e tools/azureml-agent && amlx init --subscription ... --resource-group ... --workspace ... \
  --compute h100 --instance-type gpu-1 --kubeconfig /etc/rancher/k3s/k3s.yaml
amlx env build pytorch-dev  tools/azureml-agent/environments/pytorch-dev  --builder cluster
amlx env build isaaclab-dev tools/azureml-agent/environments/isaaclab-dev --builder cluster
```

## 3. 开发者工具：`tools/azureml-agent`

| 部分 | 内容 |
|---|---|
| `amlx` CLI | `status`、`dev start/connect/list/stop/ssh-config/jupyter`、`run`、`job status/logs/metrics/wait/cancel/list`、`model register`、`list data/models/environments`、`env build/create` |
| `amlx-mcp` | 15 个 MCP 工具（stdio）：`aml_status`、`aml_dev_start`、`aml_dev_connect`、`aml_dev_ssh_config`、`aml_dev_jupyter`、`aml_dev_list`、`aml_submit_job`、`aml_job_status`、`aml_job_logs`、`aml_job_metrics`、`aml_list_jobs`、`aml_cancel_job`、`aml_register_model`、`aml_list_assets`、`aml_build_environment` |
| `skills/azureml-gpu/SKILL.md` | Agent Skills 开放标准；Codex、Cursor、Copilot 读取 `~/.agents/skills/`，Claude Code 读取 `~/.claude/skills/` |
| `environments/` | `pytorch-dev`、`isaaclab-dev`：官方镜像 + `openssh-server` + JupyterLab + MLflow（`isaaclab-dev` 另带“Isaac Lab”Jupyter 内核） |
| `examples/legged-train` | Isaac Lab + rsl_rl 训练作业：TensorBoard 指标每 30 秒同步到 MLflow（Studio 中实时曲线）、TensorBoard 服务、导出 ONNX 到 `outputs/model` |

各 agent 的 MCP 接入方式见 `tools/azureml-agent/README.md`。

## 4. 实测

完整的验证过程、真实输出和截图见 [PoC 验证报告](azureml-gpu-poc-report.md)。


| 项 | 结果 |
|---|---|
| GPU 作业（NGC PyTorch 镜像） | 作业容器内 `NVIDIA H100 NVL` 可见、`torch.cuda.is_available()`；MLflow 已预先配置；首次运行含镜像拉取约 6 分钟 |
| 开发容器（`pytorch-dev`） | 提交到 JupyterLab / VS Code / SSH 三个服务均为 Running 约 2 分 15 秒（镜像已缓存） |
| 自定义镜像 | `pytorch-dev` 在集群内构建并推送到私有 ACR 约 7 分钟 |
| MCP | 通过标准 MCP 客户端（stdio）调用 `aml_status`、`aml_list_assets`、`aml_job_logs` 等，返回结构化结果 |
| 自定义镜像（Isaac Lab） | `isaaclab-dev` 集群内构建约 10 分钟 |
| 开发容器（`isaaclab-dev`） | 三个服务 Running 约 2 分 20 秒（镜像已缓存） |
| 训练（`examples/legged-train`，经 MCP `aml_submit_job` 提交，300 次迭代） | 提交到完成约 13 分钟（其中约 8 分钟为首次拉取 Isaac Lab 镜像）；训练期间 `aml_job_metrics` / Studio 中可看到实时曲线（每 30 秒同步，约 1,150 个点 / 次）；导出 `policy.onnx`、`encoder.onnx` |
| 模型登记（MCP `aml_register_model`） | 登记为新模型版本，`source_job` 标签和路径关联到作业；工程师可用 `az ml job download` 下载产物（需 `ml_users` 角色） |

## 5. 已知问题与处理

| 现象 | 原因 | 处理 |
|---|---|---|
| Azure ML 扩展的 `gateway` 反复退出：`Unknown cluster type Unknown when creating the extension token provider` | 当前 Arc 下发给扩展的身份类型为 `UserAssigned`，扩展 1.1.119 的 chart 只把 `SystemAssigned` 识别为 Arc 集群，渲染出 `clusterType: "Unknown"`。与 Arc 代理版本无关（降到 1.37.3 仍然如此），通过扩展配置也无法覆盖（`Azure.*` 为保留值） | `11-azureml-arc-compute.sh fix-cluster-type`：仅当值为 `Unknown` 时改为 `ARC` 并重启 gateway，并安装守护 CronJob（`azureml/cluster-type-guard`，每 2 分钟检查一次）。即使关闭了自动升级，Arc 仍会定期重新下发扩展（PoC 中约每 3 小时一次），一次性修正会被覆盖，表现为新作业一直停在 Preparing；守护任务在 2 分钟内自动恢复。已作为产品反馈记录 |
| 交互式作业的 JupyterLab / VS Code / SSH 一直 `NotStarted` | 镜像中没有 `sshd`：Azure ML 通过容器内部 SSH 启动这些服务（`system_logs/interactive_capability/ssh_for_internal_use.log`：`/usr/sbin/sshd: No such file or directory`） | 使用带 `openssh-server` 的镜像（`environments/*-dev`） |
| `az acr build` 被 ACR 防火墙拒绝（`client with IP ... is not allowed`），即使开启“Tasks 网络旁路” | 旁路只适用于使用系统分配托管身份令牌的 Task；快速构建使用调用者令牌 | 在 GPU 集群中用 kaniko 构建（`amlx env build --builder cluster`），经私有终结点推送；不放宽 ACR 网络规则 |
| `terraform plan` 要求重建工作区（设置 `container_registry_id`） | provider 将该字段视为 ForceNew | 用 `az ml workspace update --container-registry -u` 为尚未关联 ACR 的工作区补充关联（只能一次）；Terraform 中 `ignore_changes` |
| 开发机 `az ml job download` 返回 `AuthorizationPermissionMismatch` | 工作区存储使用身份访问，下载使用用户身份 | `ml_users` 授予 Storage Blob Data Contributor。`amlx job logs` 改用运行记录服务提供的短时链接，不需要该角色 |
| 含旧集群的主机重装 k3s 后 kubelet 报孤儿 Pod | 旧 Pod 的卷挂载未随卸载清理 | 仅卸载旧 Pod UID 下的挂载并删除目录 |
| Studio 中的 JupyterLab（`:8889`）连接被关闭，或提示用户无权访问节点、需确认网络 | 交互式服务的浏览器地址只在工作区私网（私有终结点）可达，且只接受作业所有者账号登录；跨租户来宾账号在浏览器中以其主租户身份登录，与作业所有者不一致 | 使用 SSH 隧道：`amlx dev ssh-config <作业> [--jump <私网中的主机>]` 生成 `~/.ssh/config` 条目（ProxyCommand 为 ml 扩展的 WebSocket 连接器，凭据是代理所在机器的 `az login`），VS Code Remote-SSH 直接连接；`amlx dev jupyter` 在容器内启动只监听本地的 JupyterLab，经端口转发访问 |
| Studio 计算详情页提示 `ClusterUnreachable`，实例类型只显示 `defaultinstancetype` | 该页面由浏览器经工作区私网路径读取集群信息；Arc 连接（Connected）、计算状态（Succeeded）和作业调度均正常 | 不影响使用；实例类型以 `amlx status` / SDK 为准 |
| `amlx dev jupyter` 启动的 JupyterLab 在 SSH 断开后退出 | 进程随 SSH 会话结束 | 已用 `setsid` 脱离会话 |
| SSH 代理提示安装 `websockets` | Azure CLI 的 ml 扩展依赖 | 一次性安装：`/opt/az/bin/python3 -m pip install websockets`（路径以 Azure CLI 安装方式为准） |
| 集群构建误用了其他集群 | `kubectl` 默认上下文可能指向别的集群 | `amlx` 只使用配置中显式指定的 `kubeconfig`，缺失时报错 |

## 6. 与托管计算的关系

Azure ML 的计算实例和计算集群由 Azure ML 创建和管理，不能纳入已有的虚拟机。GPU 资源以独立虚拟机形式提供时，Arc Kubernetes 计算是推荐的接入方式：作业（含分布式训练）和交互式作业均受支持。多台 8 卡虚拟机可组成一个多节点 k3s 集群接入，按卡数定义实例类型（例如 `gpu-8`），分布式训练通过作业的 `distribution`（PyTorch / MPI）配置。
