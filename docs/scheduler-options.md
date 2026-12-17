# GPU 训练调度方案选型（补充材料）

> 日期：2026-12-16 ｜ 适用范围：算力平台全部部署在 Azure 上，两台 8 卡 H100 供多名研发共享，同时用于交互式开发和训练
> 前置材料：[Azure ML GPU 研发平台 PoC 验证报告](azureml-gpu-poc-report.md)

## 1. 结论

- **用 AKS 承载 GPU，不再使用 Azure Arc。** 算力只部署在 Azure 上时，Azure ML 扩展可以直接装在 AKS 上；控制面由 Azure 托管。H100 若以已建好的虚拟机交付，作为 AKS flex node 加入（公开预览），PoC 已在双卡 H100 上验证开发容器、训练和双卡分布式训练。
- **推荐“开发走 Azure ML，训练走 OSMO + KAI，记录统一在 Azure ML”**，部署在同一个 AKS 里，按节点池划分两种调度器。若确认团队少、不需要配额和抢占，可以只启用 Azure ML 路径，日后再加 OSMO，不需要重建平台。
- **CycleCloud Workspace for Slurm 作为备选**：调度策略最成熟，但使用方式偏 HPC，且属于自管集群。

## 2. 平台需求与 PoC 现状

| 需求 | PoC 现状 | 说明 |
|---|---|---|
| 选择框架 / 镜像 | ✅ 已验证 | 官方框架镜像与自定义开发镜像均可用 |
| 指定卡数 | ⚠️ 只验证单卡 | 按实例类型（`gpu-1` / `gpu-4` / `gpu-8`）分配，多卡在试用中验证 |
| 分布式训练 | ⚠️ 未验证 | Azure ML 作业的 `distribution`（PyTorch / MPI）+ `instance_count` 支持；16 卡跨节点效率取决于机型是否带 InfiniBand |
| 调度策略 | ⚠️ 有短板 | 只有排队与同时调度（gang）；优先级、抢占、团队配额能力弱；作业失败不会自动重启 |

调度策略的短板来自 Azure ML 扩展自带的 Volcano 调度器：它随扩展安装和升级，平台开放的策略配置有限，也不能替换为其他调度器（`installVolcano=false` 只是复用集群里已有的 Volcano）。因此在 Azure ML 路径内调整参数解决不了这个问题，需要在训练侧引入独立的调度器。

## 3. 方案对比

| 评估项 | ① Azure ML（Kubernetes 计算） | ② OSMO（KAI）执行 + Azure ML 记录 | ③ CycleCloud Workspace for Slurm |
|---|---|---|---|
| 调度能力 | Volcano 排队与同时调度；优先级、抢占、团队配额弱 | KAI：层级队列、团队配额、空闲额度借用、公平分配、优先级与抢占、同时调度、拓扑感知 | 三者最成熟：fairshare、QoS、抢占、重新排队、资源记账 |
| 容错 | 作业失败不会自动重启，需人工重新提交 | 任务级检查点 + 自动重调度续训（PoC 实测：被驱逐后约 50 秒恢复训练） | 支持重新排队；续训依赖训练代码自身的检查点 |
| 开发体验 | 最好：交互式作业提供 JupyterLab / VS Code / SSH 开发容器，表单或 CLI 提交 | 训练提交体验好；交互式开发容器体验较差，开发容器仍建议走 Azure ML | HPC 习惯：登录节点 SSH / VS Code，`sbatch` 提交；容器经 Pyxis / enroot 运行 |
| 实验管理 | 原生：实验跟踪、模型登记、数据资产 | 不变，仍在 Azure ML（任务通过 MLflow / SDK 写回） | 无，需接入 Azure ML MLflow |
| Agent 接入 | PoC 已验证（CLI / MCP / Skill，三种 coding agent） | 训练侧使用 OSMO 官方 agent skill；指标、模型部分沿用 Azure ML 工具 | 需要重新建设 |
| 运维负担 | 最少：依赖 Azure ML PaaS 服务，集群只需维护 AKS 节点池和扩展 | 额外维护一套 OSMO 控制面（PostgreSQL、Redis、存储）和 KAI，需安排升级、备份、监控 | 非 PaaS：集群、配置、升级由团队自行维护；CycleCloud 自行创建虚拟机，不纳管已有虚拟机 |
| 交付与采购 | Azure 原生服务 | 开源组件（OSMO、KAI），部署在客户订阅内 | 通过 Azure Marketplace 部署，需确认是否符合采购与商务策略 |
| 适合场景 | 团队少、以单机实验为主、希望运维最少 | 多团队共享有限 GPU，需要配额、抢占、长时间训练自动续训 | 研发团队有 HPC 使用习惯，调度策略要求高于开发体验 |

**调度能力与运维负担是主要取舍。** ① 最省心但调度到顶；② 补齐调度和容错，代价是多一套控制面；③ 调度最强，但开发体验、实验管理、agent 接入都要另行建设。

## 4. 推荐架构：同一个 AKS，两条路径，一套记录

```mermaid
flowchart LR
  subgraph DEV["研发侧"]
    U(("算法工程师<br/>Coding agent"))
  end
  subgraph AML["Azure Machine Learning 工作区"]
    REC["实验跟踪 · 模型注册表<br/>环境 · 数据资产"]
  end
  subgraph OSMO["OSMO 控制面"]
    API["OSMO API<br/>PostgreSQL · Redis"]
  end
  subgraph AKS["AKS（客户订阅）"]
    subgraph P1["开发节点池"]
      EXT["Azure ML 扩展<br/>Volcano"] --> DC["开发容器<br/>JupyterLab · VS Code · SSH"]
    end
    subgraph P2["训练节点池：2 × 8 卡 H100"]
      KAI["KAI Scheduler<br/>队列 · 配额 · 抢占"] --> TR["训练任务<br/>检查点 · 自动续训"]
    end
  end
  U -- "amlx / MCP / Skill" --> AML
  AML --> EXT
  U -- "osmo CLI / Skill" --> API
  API --> KAI
  TR -- "指标 · 模型（MLflow）" --> REC
  DC -- "实验记录" --> REC
```

| 环节 | 路径 | 说明 |
|---|---|---|
| 交互式开发 | 研发 / agent → Azure ML 交互式作业 → 开发节点池 | 沿用 PoC 已验证的开发容器、镜像、数据挂载和 agent 工具 |
| 正式训练 | 研发 / agent → OSMO 工作流 → KAI → 训练节点池 | 团队队列与配额、优先级与抢占、同时调度、检查点续训 |
| 记录 | 两条路径都写入同一个 Azure ML 工作区 | 实验、指标、模型版本、数据资产统一管理；模型版本记录来源作业或工作流 ID |

H100 以已建好的虚拟机交付时，训练节点池即 flex 节点池，其余不变。

**两个调度器按节点池划分，不共享节点。** Volcano 和 KAI 各自认为自己掌握节点上的 GPU，同管一批节点会重复分配。Azure ML 扩展用 `nodeSelector` 把组件和作业限制在开发节点池，OSMO 资源池只指向训练节点池。

**两台 8 卡机器的分配建议：**

| 做法 | 开发 | 训练 | 取舍 |
|---|---|---|---|
| **推荐：开发单独用小规格 GPU 节点池** | 单卡或少卡 GPU 节点池，按需扩缩 | 两台 8 卡全部归 KAI，可跑 16 卡跨节点训练 | 多一个节点池的费用；开发与训练互不抢卡 |
| 两台各分一台 | 一台 8 卡给 Azure ML | 另一台给 KAI，训练最多 8 卡 | 不增加机器；16 卡训练需临时调整节点归属，利用率较低 |

只启用 Azure ML 路径（方案 ①）时，两台机器都归 Azure ML 扩展，架构中去掉 OSMO 和 KAI 即可，研发侧用法不变。

## 5. Azure ML 接入 AKS：不需要 Azure Arc

| 集群类型 | 是否需要 Arc | 接入方式 |
|---|---|---|
| AKS（与工作区同一订阅） | 不需要 | 在 AKS 上直接安装 Azure ML 扩展（`az k8s-extension create --cluster-type managedClusters`），再挂载为 Kubernetes 计算 |
| AKS + 已有虚拟机（flex node，虚拟机可在其他订阅或区域） | 不需要 | 已有虚拟机作为 flex node 加入与工作区同一订阅的 AKS，再按上一行安装扩展（公开预览，已在 PoC 中验证，见下文） |
| Azure 以外的 Kubernetes（本地机房、多云、自建 k3s 等），或与工作区不在同一订阅的 AKS | 需要 | 先接入 Arc，再经 Arc 安装扩展 |

算力只部署在 Azure 上时，GPU 统一进入 AKS（GPU 节点池或 flex node）：

- **控制面托管**：省掉 k3s 的安装、升级和证书维护；
- **组件更少**：AKS 上的扩展直接由 AKS 管理，不需要 Arc 连接和 Relay；PoC 中一次安装成功；
- **研发侧不变**：计算名称、实例类型、`amlx` / MCP / Skill 的用法与 PoC 相同。

**接入前提**（Azure ML 扩展对 AKS 的要求）：

| 要求 | 说明 |
|---|---|
| 同一订阅 | AKS 与 Azure ML 工作区必须在同一订阅 |
| 托管身份 | AKS 使用托管身份（系统或用户分配均可），不支持服务主体 |
| 本地账号 | 不支持禁用 AKS 本地账号；需保持开启，并通过 Azure RBAC 限制谁能获取管理员凭据 |
| API Server 访问 | 若限制了 API Server 的来源 IP，需放通 Azure ML 控制面在工作区区域及其配对区域的 IP 段 |
| 节点池规划 | 扩展的 Volcano 默认启用同时调度，与集群自动扩缩容配合时需调整调度配置，试用中验证从零扩容 |

**GPU 容量如何进入 AKS：** 标准节点池由 AKS 自行创建虚拟机，不能纳入已经建好的虚拟机；已有虚拟机通过 AKS flex nodes 加入。

| H100 的提供形式 | 接入方式 |
|---|---|
| 订阅配额 | 直接创建 H100 节点池 |
| 预留容量 | 通过容量预留组（Capacity Reservation Group）关联到节点池 |
| 只能以已建好的虚拟机交付 | **AKS flex node**（PoC 已验证，公开预览） |

**AKS flex nodes（公开预览）**：把自行管理的虚拟机或裸金属服务器作为工作节点加入 AKS，Azure 虚拟机用自身的托管身份认证，不需要 Arc。PoC 中把一台已有的双卡 H100 虚拟机（另一个订阅、另一个区域）以 flex node 接入，Azure ML 的开发容器、训练作业、双卡分布式训练（NVLink）、指标与模型登记全部跑通，详见 [PoC 验证报告](azureml-gpu-poc-report.md) 和 [aks-flex-node.md](aks-flex-node.md)。使用时需注意：

- 预览功能，官方说明不建议直接用于生产；预览期可获得产品团队支持，正式环境上线前确认功能状态；
- AKS 管理的网络插件（Azure CNI 等）不覆盖 flex node：集群以不带内置网络插件（`--network-plugin none`）创建，由 Unbounded-Net 提供 Pod 网络，GPU 虚拟机与 AKS 之间需要三层互通（VNet 对等互联等），网段不能重叠；
- NVIDIA 驱动由主机提供，GPU Operator 只负责设备插件；
- 主机需专用：接入时会停用主机上的 Docker / containerd，主机操作系统、补丁由客户负责；
- 含 flex 节点池的集群不能停止，flex 节点池只能通过 CLI / API 管理。

机型方面，ND H100 v5 带 InfiniBand，适合 16 卡跨节点训练；在 AKS 上启用 InfiniBand 需要额外部署 RDMA 相关组件。NC 系列 H100 不带 InfiniBand，跨节点训练受网络带宽限制。

## 6. 试用验证计划

| # | 验证项 | 通过标准 |
|---|---|---|
| T1 | AKS 接入 Azure ML | 扩展安装成功，Kubernetes 计算状态正常，PoC 中的冒烟作业、开发容器、训练作业在 AKS 上复现 |
| T2 | 两套调度器共存 | 开发节点池只运行 Azure ML 作业，训练节点池只运行 OSMO 任务，GPU 不重复分配 |
| T3 | 团队队列与配额 | 两个团队队列各有配额；一方空闲时另一方可借用，对方提交后按优先级收回 |
| T4 | 抢占与续训 | 高优先级任务抢占低优先级训练；被抢占的训练从最新检查点自动恢复 |
| T5 | 16 卡分布式训练 | 迁移一个现有训练任务，在两台 8 卡上同时调度，记录吞吐与单机 8 卡的对比 |
| T6 | 统一记录 | OSMO 训练的指标、模型版本写入 Azure ML 工作区，可从模型追溯到工作流 |
| T7 | Agent 操作 | Coding agent 完成开发容器、训练提交、进度查询、失败排查、模型登记 |

## 7. 需要确认的问题

1. 共用 16 张卡的有几个团队、多少人？是否需要按团队分配配额、区分优先级？
2. 典型训练规模：单卡、单机 8 卡还是跨机 16 卡？单次训练多长时间？
3. 研发更习惯平台式（表单、开发容器、CLI）还是 HPC 式（登录节点、`sbatch`）？
4. 两台机器的具体型号？是否带 InfiniBand？
5. H100 以什么形式提供：订阅配额、预留容量，还是已建好的虚拟机？
6. 是否接受额外维护 OSMO 控制面（PostgreSQL、Redis、存储），或希望由合作伙伴代运维？

---

## 附：对现有方案的调整（内部）

> 本节面向实施团队，导出客户版时可去掉。

| 现有内容 | 调整 |
|---|---|
| 方案 B 接入方式 | 已完成：k3s + Arc 已移除，改为 AKS flex node（Terraform `azureml-compute.tf` + `deploy/scripts/11-azureml-compute.sh`）。推荐架构中的开发节点池：Azure ML 扩展加 `nodeSelector` 指向开发节点池 |
| `infra/terraform/aks.tf`：`local_account_disabled = true` | 改为 `false`，并用 Azure RBAC 限制 `listClusterAdminCredential` |
| `infra/terraform/aks.tf`：`authorized_ip_ranges` | 增加 Azure ML 控制面在工作区区域及配对区域的 IP 段 |
| GPU 节点池（T4、Spot） | 新增 H100 训练节点池（Regular，可关联容量预留组，打标签和污点供 OSMO 资源池使用）和开发节点池（Azure ML 扩展专用） |
| `docs/azureml-loop.md` 设计要点“不在 AKS 上安装 Azure ML 扩展” | 改为“安装，但按节点池与 KAI 隔离”；OSMO 任务仍直接调用 MLflow / SDK 写记录 |
| `amlx run` | 增加 `--nodes`、`--gpus`、`--distribution`，支撑 T5 |
