# osmo-on-azure

[English](README.md) | 简体中文

在 Azure 上为具身智能和机器人团队提供 GPU 算力平台。仓库包含两套相互独立的方案，可以单独落地，也可以组合使用：

| 方案 | 适用场景 | 文档 |
|---|---|---|
| **A. OSMO 仿真作业调度**（NVIDIA OSMO on AKS） | 多仿真器（Isaac / MuJoCo / Gazebo）的批量仿真、训练与 sim2sim 验证流水线，跨 Azure、其他云和本地机房统一调度 | 本页下文、[docs/hybrid-robot-pipeline.md](docs/hybrid-robot-pipeline.md) |
| **B. Azure ML GPU 研发平台**（已有 GPU 虚拟机以 AKS flex node 接入） | 整机 GPU 虚拟机（如 8 卡 H100）直接成为 Azure ML 计算：开发容器、训练、实验跟踪、模型登记，由 coding agent 通过 CLI / MCP / Skill 驱动 | [PoC 报告](docs/azureml-gpu-poc-report.md)、[docs/aks-flex-node.md](docs/aks-flex-node.md) |

## 方案 A 架构：OSMO 仿真作业调度（PoC 第一阶段）

![OSMO on Azure 架构](docs/images/azure-architecture.png)

_连线说明：绿色 = 私网（VNet / Private Link）· 橙色虚线 = 公网入口（AKS API 仅放行管理 IP；Traefik HTTPS 入口对互联网开放，由 OSMO / Keycloak 认证保护） · 灰色 = 经 NAT 出网 · 蓝色点线 = 身份 / 监控。_

## 方案 B 架构：Azure ML GPU 研发平台（已有 GPU 虚拟机）

![Azure ML GPU 研发平台架构](docs/images/azureml-gpu-dev-architecture.png)

_已有的 GPU 虚拟机（同一租户的任意订阅、任意区域）以 flex node（AKS 公开预览）加入一个专用 AKS，不需要 k3s 和 Azure Arc；AKS 上的 Azure ML 扩展把它挂载为工作区的 Kubernetes 计算。Pod 网络经 VNet 对等互联（Unbounded-Net），作业走私有终结点访问工作区存储、数据湖和 ACR，使用托管身份，不分发密钥；研发和 coding agent 通过 `amlx`（CLI + MCP + Skill）使用平台。连线说明：绿色 = 私网 · 绿色虚线 = Pod 网络 · 橙色虚线 = SSH（WebSocket） · 蓝色点线 = 身份 / DNS。_

## 文档

| 文档 | 内容 |
|---|---|
| [docs/reference-repos.md](docs/reference-repos.md) | 参考仓库研读结论（NVIDIA/OSMO、microsoft/physical-ai-toolchain）：版本选择、PG TLS、可复用内容 |
| [docs/operations-guide.md](docs/operations-guide.md) | 操作手册：恢复环境、登录、查看调度记录和日志、资源查看、成本控制、常见问题 |
| [docs/azureml-loop.md](docs/azureml-loop.md) | OSMO + AzureML 闭环：数据湖 → T4 上 Isaac Lab 训练 → MLflow 实验跟踪和模型注册 → MuJoCo 和 Gazebo 中的 sim2sim 验证 |
| [docs/hybrid-robot-pipeline.md](docs/hybrid-robot-pipeline.md) | 混合云机器人训练与仿真验证流水线：Azure 上的一个 OSMO 控制面调度 AKS、其他云和本地 GPU；本地训练，MuJoCo 与 Gazebo（厂商 ROS 2 部署栈）验证分散到多个资源池，结果和门禁集中在 AzureML |
| [docs/compliance-aware-scheduling.md](docs/compliance-aware-scheduling.md) | 合规感知调度：数据资产的合规级别决定可以在哪些资源池上处理；受限数据只在 Azure 上处理，用 Azure AI Language 和 Azure AI Face 脱敏后才能派发到其他资源池；回传结果附带可追溯清单；Microsoft Purview 作为后续的数据治理中枢 |
| [docs/azureml-gpu-poc-report.md](docs/azureml-gpu-poc-report.md) | 方案 B PoC 报告：已有 GPU 虚拟机以 AKS flex node 成为 Azure ML 计算，包括部署、GPU 开发容器（JupyterLab / VS Code / SSH）、自定义镜像、训练与实时曲线、分布式训练、失败排查、模型登记，全部可由 coding agent 通过 `amlx` CLI、MCP 服务器和 Agent Skill 完成（[tools/azureml-agent](tools/azureml-agent/README.md)）；演示脚本：[docs/azureml-gpu-dev-demo.md](docs/azureml-gpu-dev-demo.md) |
| [docs/aks-flex-node.md](docs/aks-flex-node.md) | 已有 GPU 虚拟机（可跨订阅、跨区域）如何以 AKS flex node（公开预览）加入 AKS 并成为 Azure ML 计算：网络（Unbounded-Net、VNet 对等互联、私有 DNS）、GPU Operator、Azure ML 扩展、实例类型、注意事项；已在 T4 和双卡 H100 上验证 |
| [docs/scheduler-options.md](docs/scheduler-options.md) | GPU 训练调度方案选型：Azure ML（Volcano）、OSMO + KAI 执行 + Azure ML 记录、CycleCloud Workspace for Slurm 对比；同一 AKS 上的推荐架构与试用验证计划 |
| [docs/private-storage-security.md](docs/private-storage-security.md) | 多云 + 本地作业的私有存储安全设计：存储网关、联合身份、不使用密钥，对照安全最佳实践 |
| [docs/t4-feasibility.md](docs/t4-feasibility.md) | T4 GPU 运行 Isaac Lab / Isaac Sim / MuJoCo / Gazebo 的可行性评估 |
| [docs/images/](docs/images/) | 方案 A Azure 部署架构图（含外部算力）、方案 B Azure ML GPU 研发平台架构图、OSMO + AzureML 闭环时序图、混合云训练与验证时序图、合规感知调度时序图、OSMO 部署架构图、工作流时序图 |
| [infra/terraform/](infra/terraform/README.zh-CN.md) | Azure 基础设施：AKS（系统池、CPU 池、T4 Spot GPU 池）、私网数据组件、固定入口 IP、AzureML 工作区和机器人数据湖 |
| [deploy/](deploy/README.zh-CN.md) | OSMO 6.3.1 部署（GPU Operator、KAI、OSMO service、backend operator、Traefik、Keycloak）、验收检查与仿真示例 |

## 当前状态（PoC 第一阶段）

- **平台**：NVIDIA OSMO 6.3.1（开源版，chart `service` / `backend-operator` 1.3.1），部署在 West US 3 的 AKS 上，基础设施由 Terraform 管理。
- **算力**：
  - 系统节点池：运行平台组件。
  - CPU 节点池 `npcpu`：专门运行 OSMO 的 CPU 作业。
  - T4 Spot GPU 节点池 `npgput4`：运行 GPU 作业，驱动 595 由 GPU Operator 安装。
  - 作业由 KAI 调度。
- **网络**：
  - AKS API 走公网，只放行管理 IP。
  - PostgreSQL、Redis、Blob、Key Vault 只能经私网访问。
  - OSMO 通过 Traefik 发布到公网 HTTPS 域名，使用自有证书和固定 IP。
- **认证**：
  - Web UI：使用 Keycloak（官方 Operator），用户名 + 密码登录；OSMO 角色（`osmo-admin` / `osmo-user`）由 Keycloak 中的组决定。
  - CLI 和自动化：使用 OSMO access token。
- **已验证**：
  - 主链路：登录 → 提交 → 排队 → 调度 → 状态 → 日志 → 产物。
  - 仿真示例：
    - Isaac Lab 3.0 headless 训练（T4）
    - MuJoCo（CPU 池）
    - Gazebo Harmonic（CPU 池）
- **AzureML 闭环**（[docs/azureml-loop.md](docs/azureml-loop.md)）：
  - OSMO 负责执行，AzureML 负责记录实验（MLflow）、模型和数据资产。
  - 一个 OSMO 工作流完成：T4 上用 Isaac Lab 训练策略 → 在 AzureML 注册模型 → 在 MuJoCo 和 Gazebo 中做 sim2sim 验证，按成功率门禁给模型版本打上 passed / failed 标签。
  - 数据来自私网 ADLS Gen2 数据湖，注册为 AzureML 数据资产；全部使用 Workload Identity 访问。
- **混合云算力：其他云和本地机房，结果集中在 Azure**（[docs/hybrid-robot-pipeline.md](docs/hybrid-robot-pipeline.md)、[docs/private-storage-security.md](docs/private-storage-security.md)）：
  - 外部 Kubernetes 集群（模拟：另一区域和网络中的 k3s、H100 服务器上的 k3s）作为资源池接入 OSMO，只发起出站 HTTPS 连接：不开放入站端口，不需要 VPN 或网络互联。
  - 存储始终只走私网。外部作业经公网入口上的 SNI 透传存储网关访问（TLS 端到端、出口 IP 白名单），通过工作负载身份联合使用 OSMO 托管身份，不使用任何密钥。
  - 流水线：本地 H100 上用 Isaac Lab 训练 → AzureML 模型注册表 → 验证分片分散到三个资源池 → 结果汇总到 Azure 数据湖 → 在 AzureML 中门禁和晋级。
  - 长时间训练使用 OSMO 任务检查点：训练目录每 10 分钟上传到 Blob；任务被驱逐或抢占时由 OSMO 自动重调度，从最新检查点续训（PoC 中从驱逐到恢复训练约 50 秒）。
- **合规感知调度**（[docs/compliance-aware-scheduling.md](docs/compliance-aware-scheduling.md)）：
  - 数据资产的标签（`restricted` / `deidentified` / `public`）决定数据可以在哪些资源池上处理；在派发前（Azure 上）和作业内各检查一次，默认拒绝。
  - 脱敏在 Azure 上运行：Azure AI Language（个人信息识别）和 Azure AI Face（仅人脸检测），经私有终结点、用 Workload Identity 访问；结果登记为新的数据资产版本，并关联源版本。
- **腿式机器人 sim2sim 大规模验证**（[docs/hybrid-robot-pipeline.md](docs/hybrid-robot-pipeline.md)）：
  - 替代手柄驱动的手工 sim2sim：两套点足双足机器人预训练策略在 MuJoCo 中跑 1000–1200 个场景（速度指令 × 摩擦 × 负载 × 推力 × 延迟），切成 10 个 OSMO 任务并行。
  - 第二个仿真器直接运行厂商自己的 ROS 2 部署栈（Gazebo Classic + ros2_control + C++ RL 控制器），跑一个场景子集；镜像在集群内构建，存放在私有 ACR；模型必须在两个仿真器中都通过。
  - 按摔倒率和速度跟踪做门禁，决定哪个版本晋级 `stage=production`（冠军 / 挑战者）；场景集升级后对所有已注册模型重新验证。
- **已有 GPU 虚拟机接入 Azure ML，面向 agent 的研发体验**（[PoC 报告](docs/azureml-gpu-poc-report.md)、[docs/aks-flex-node.md](docs/aks-flex-node.md)）：
  - 已有 GPU 虚拟机以 flex node（公开预览）加入专用 AKS，不需要 k3s 和 Arc，AKS 上的 Azure ML 扩展把它挂载为 Kubernetes 计算；已在另一个订阅、另一个区域的双卡 H100 上验证，包括双卡 NVLink 分布式训练。
  - GPU 虚拟机所在 VNet 与工作区的私有终结点对等互联；由 Terraform（`aml_compute_enabled`）和 `deploy/scripts/11-azureml-compute.sh` 部署。
  - `amlx`（CLI + MCP 服务器 + Agent Skill）让 Codex、Cursor、GitHub Copilot、Claude Code 能开 GPU 开发容器、提交训练、读取实时指标和日志、登记模型、构建自定义镜像。
- **已知限制**：见 [deploy/README.zh-CN.md](deploy/README.zh-CN.md#已知限制第一阶段)。例如，在 OSMO 6.4 发布之前，workflow-data 需要依赖 SAS 轮换器这一变通方案；订阅每晚会自动停机。
