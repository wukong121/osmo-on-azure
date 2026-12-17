# OSMO on Azure：基础设施（Terraform）

[English](README.md) | 简体中文

PoC 第一阶段使用的 Azure 基础设施，为 OSMO 6.3.1 提供运行环境。OSMO 本身（Helm）不在这里部署。

## 架构

![OSMO on Azure 架构](../../docs/images/azure-architecture.png)

_连线说明：绿色 = 私网（VNet / Private Link）· 橙色虚线 = 公网入口（AKS API 仅放行管理 IP；Traefik HTTPS 入口对互联网开放，由 OSMO / Keycloak 认证保护） · 灰色 = 经 NAT 出网 · 蓝色点线 = 身份 / 监控。_

| 组件 | 访问方式 | 说明 |
|---|---|---|
| AKS API Server | 公网 + IP 白名单 | 禁用本地账号，用 Entra ID 登录；部署者自动获得集群管理员权限 |
| PostgreSQL Flexible 16 | 仅私网（VNet 注入） | `require_secure_transport=on`；已启用 hstore、uuid-ossp、pg_stat_statements |
| Azure Managed Redis | 仅私网（PE） | `NoCluster` 集群策略（OSMO 会用到多 key pipeline，见 deploy/README.zh-CN.md），TLS 端口 10000 |
| Blob 存储 | 仅私网（PE） | 禁用 Shared Key。OSMO 通过 Workload Identity 访问；在 OSMO 6.3.1 上，workflow data 另外使用用户委托 SAS |
| Key Vault | 仅私网（PE） | 预留给集群内密钥管理（Key Vault CSI）；Terraform 不向其写入 secret，见注意事项 |
| GPU 节点池 | — | T4，默认 **Spot** 优先级（可改为 Regular），可以缩到 0 个节点，但测试期间请设置 `gpu_node_min_count = 1`，因为 OSMO 不接受提交到没有节点的平台；`gpu_driver=None`，驱动由 GPU Operator 安装 |
| 系统节点池（`npsystem`） | — | `Standard_D8s_v4` × 1–3，只运行平台组件：OSMO 控制面、Traefik、KAI、GPU Operator 控制器，以及订阅策略注入的组件 |
| CPU 作业节点池（`npcpu`） | — | `Standard_D8s_v4` × 1–3，带 taint `osmo/workload=cpu:NoSchedule`，专门运行 OSMO 的 CPU 任务（`default` 平台）。请至少保留 1 台：平台没有空闲资源时，OSMO 会直接拒绝提交 |
| 公网入口（Traefik） | 固定公网 IP `pip-<base>-ingress`，以及 `snet-aks` 上的 NSG `nsg-<base>-aks` | 只允许来自 Internet、访问入口 IP 80/443 端口的流量。Traefik 绑定到这个 IP（见 deploy/README.zh-CN.md 第 5 步） |
| AzureML 工作区（`azureml.tf`） | 公网端点（Entra ID + RBAC 保护，由 `aml_public_network_access_enabled` 控制，默认开启，便于在浏览器里使用 Studio），另有私有终结点 | Basic SKU，系统分配标识，默认存储用 Identity 访问（不用 Shared Key）。作为实验（MLflow）、模型和数据资产的记录系统。OSMO 的 AKS 上**不安装** AzureML 扩展，执行仍由 OSMO 负责（方案 B 使用独立的 AKS，见下一行） |
| 容器镜像仓库 ACR（`acr.tf`，`acr_enabled`，默认开启） | 私有终结点；启用外部后端时另开放公网端点，只放行外部出口 IP | Premium（私有终结点需要），不启用管理员账号。AKS kubelet 身份有 AcrPull；OSMO 工作负载身份有 AcrPush，镜像由 OSMO 任务在集群内构建并推送（`deploy/workflows/build-image.yaml`）。存放预构建的仿真镜像，如 Gazebo（ROS 2）镜像 |
| Azure ML GPU 计算，方案 B（`azureml-compute.tf`，`aml_compute_enabled`，默认关闭） | AKS API Server 公网（Azure ML 控制面访问），本地账号开启（Azure ML 扩展的要求）；系统节点子网 `snet-aks-flex` 位于 PoC VNet，出网走 NAT Gateway | 专用 AKS，不带内置网络插件（`network_plugin = "none"`），另有 flex 节点池（azapi，预览 API）：已有 GPU 虚拟机以 flex node 加入，Azure ML 扩展把它挂载为 Kubernetes 计算。集群组件与主机引导见 [deploy/scripts/11-azureml-compute.sh](../../deploy/scripts/11-azureml-compute.sh)。需要预览功能 `AKSFlexNodePreview`、`PutMachinePreview` |
| 对等互联的 VNet（`peering.tf`，`peered_vnets`，默认为空） | VNet 对等互联 + 全部私有 DNS 区域链接（privatelink 区域启用 `NxDomainRedirect`） | 让 GPU 虚拟机（Azure ML 计算的 flex node）经私网访问 AKS 节点、存储、数据湖、ACR；对端在其他订阅时用 azapi 按资源 ID 创建 |
| ML 工程师权限（`ml-users.tf`，`ml_users`，默认为空） | — | 每位工程师（Entra object ID）：工作区 AzureML Data Scientist、工作区存储和数据湖 Storage Blob Data Contributor、ACR AcrPush |
| 数据脱敏用的 Azure AI 服务（`ai-services.tf`，`deid_enabled`，默认开启） | 私有终结点（`privatelink.cognitiveservices.azure.com`），关闭公网访问 | Azure AI Language（`TextAnalytics`，SKU `S`）用于个人信息识别，Azure AI Face（S0）只做人脸检测；关闭本地密钥，OSMO 工作负载身份有 `Cognitive Services User`。只有 Azure 资源池上的作业能访问，见 `docs/compliance-aware-scheduling.md` |
| 外部算力模拟（`external.tf`，`external_backends_enabled`，默认关闭） | k3s 虚拟机，独立资源组、VNet 和区域（`external_location`，默认 Southeast Asia）；没有任何入站规则（运维用 `az vm run-command`） | 模拟其他云的集群。把外部出口 IP（`external_extra_cidrs` + 这台虚拟机）加入 ACR 白名单和存储网关白名单（输出 `external_access_cidrs`），并为每个外部 OIDC 签发方（`external_oidc_issuers`）在 OSMO 身份上建一条联合凭据。存储账号保持仅私网 |
| AzureML 默认存储 / 机器人数据湖（ADLS Gen2） | 仅私网（私有终结点：blob + file / blob + dfs） | 禁用 Shared Key。数据湖模拟客户的机器人数据存储，注册为 AzureML 数据存储 `robotics_data`（Identity 访问） |

平台组件的镜像直接从 nvcr.io 等公共仓库拉取；私有 ACR 只存放需要预构建的仿真镜像。

## 资源命名

遵循 [CAF 资源缩写](https://learn.microsoft.com/azure/cloud-adoption-framework/ready/azure-best-practices/resource-abbreviations)
和 [Azure 命名规则](https://learn.microsoft.com/azure/azure-resource-manager/management/resource-name-rules)，
统一在 `naming.tf` 中定义：

```
<缩写>-<workload>-<environment>-<region>[-<用途>][-<唯一后缀>]
```

| 变量 | 默认值 | 说明 |
|---|---|---|
| `workload` | `osmo` | 小写字母数字，2-8 位 |
| `environment` | `poc` | 小写字母数字，2-5 位 |
| `location_short` | 自动推断（westus3 → `wus3`） | 未内置的区域需手动指定 |
| `unique_suffix` | 订阅 ID 哈希的前 4 位 | 只用于全局唯一的资源，部署前即可确定，重复部署不变 |
| `resource_group_name` | `rg-<workload>-<environment>-<region>` | 可单独覆盖 |

默认值下的资源名称（`<sfx>` 为唯一后缀）：

| 资源 | 名称 |
|---|---|
| 资源组 / AKS 节点资源组 | `rg-osmo-poc-wus3` / `rg-osmo-poc-wus3-aksnodes` |
| VNet / 子网 | `vnet-osmo-poc-wus3` / `snet-aks`、`snet-pep`、`snet-pgsql` |
| NAT Gateway / 公网 IP | `ng-osmo-poc-wus3` / `pip-osmo-poc-wus3-ng` |
| AKS / 节点池 | `aks-osmo-poc-wus3` / `npsystem`、`npcpu`、`npgput4` |
| 托管身份 | `id-osmo-poc-wus3-aks`（控制面）、`id-osmo-poc-wus3-osmo`（OSMO 工作负载） |
| PostgreSQL | `pgsql-osmo-poc-wus3-<sfx>`，私有 DNS 区域 `osmo-poc-wus3.private.postgres.database.azure.com` |
| Managed Redis | `amr-osmo-poc-wus3-<sfx>` |
| 存储账号 / 容器 | `stosmopocwus3<sfx>` / `osmo` |
| Key Vault | `kv-osmo-poc-wus3-<sfx>` |
| 私有终结点 / 网卡 | `pep-osmo-poc-wus3-{kv,blob,amr}` / `nic-pep-osmo-poc-wus3-{kv,blob,amr}` |
| Log Analytics / DCR | `log-osmo-poc-wus3` / `dcr-osmo-poc-wus3-ci` |
| AzureML 工作区 / Application Insights | `mlw-osmo-poc-wus3` / `appi-osmo-poc-wus3` |
| AzureML 存储 / 数据湖（容器） | `stosmopocwus3ml<sfx>` / `stosmopocwus3dl<sfx>`（`robotics-data`） |
| AzureML 相关私有终结点 | `pep-osmo-poc-wus3-{mlw,mlst-blob,mlst-file,dl-blob,dl-dfs}` |
| ACR / 私有终结点 | `crosmopocwus3<sfx>` / `pep-osmo-poc-wus3-acr` |

固定名称（不随变量变化）：私有 DNS 区域 `privatelink.*`（Azure 规定）、DCR 关联 `ContainerInsightsExtension`
（Container Insights 约定）、
联邦凭据 `fic-<key>`。`naming.tf` 会在 plan 阶段校验 Key Vault、存储账号等名称的长度和字符。

## 前置条件

- Terraform >= 1.9；Azure CLI 已登录（`az login`）
- 订阅权限：Owner，或 Contributor + User Access Administrator（需要创建角色分配）
- **GPU 配额**：需要能容纳 `gpu_node_max_count × 单机 vCPU`（NC8as = 8 vCPU）
  - Spot（默认）：使用 `Total Regional Low-priority vCPUs` 配额
  - Regular：使用 `Standard NCASv3_T4 Family vCPUs` 配额

  检查方式：

  ```bash
  az vm list-usage -l westus3 -o table | grep -iE "NCAS|Low-priority"
  ```

  配额为 0 时 GPU 节点池仍能创建（最小 0 节点），但无法扩容出节点。
- **Spot 的取舍**：价格约为按需的 30%（westus3 NC8as_T4：Spot $0.21/h，按需 $0.75/h，2026-11 价格），
  但节点可能被回收、容量不保证，适合 PoC。节点带有 `kubernetes.azure.com/scalesetpriority=spot:NoSchedule`
  taint，GPU Operator 和 OSMO 工作流 Pod 需要容忍。
- 访问集群需要 [kubelogin](https://azure.github.io/kubelogin/)（`az aks install-cli` 会一并安装）

## 部署

```bash
cd infra/terraform
cp terraform.tfvars.example terraform.tfvars
# 修改 subscription_id、admin_ip_cidrs（curl -s ifconfig.me 查询本机出口 IP）

terraform init
terraform plan -out tfplan
terraform apply tfplan
```

Managed Redis 创建较慢，整个 apply 预计 20–40 分钟。

部署完成后获取集群凭据：

```bash
$(terraform output -raw aks_get_credentials_command)
kubectl get nodes
```

## 主要输出

| 输出 | 用途 |
|---|---|
| `osmo_identity_client_id` | OSMO ServiceAccount 的 `azure.workload.identity/client-id` 注解 |
| `ingress_public_ip` / `ingress_public_ip_name` | 公网 HTTPS 入口的固定 IP，DNS A 记录指向它 |
| `postgres_fqdn` / `postgres_db_name` / `postgres_admin_username` | OSMO 数据库连接 |
| `redis_hostname` / `redis_port` | OSMO Redis 连接（TLS） |
| `storage_account_name` / `storage_container_name` / `storage_blob_endpoint` | OSMO 工作流数据、日志、产物存储 |
| `postgres_admin_password` / `redis_primary_key` | 敏感输出，由 `deploy/scripts/02-osmo-service.sh` 读取并写入 K8s Secret |
| `key_vault_name` / `key_vault_uri` | 私网 Key Vault，供后续接入 Key Vault CSI |
| `aml_workspace_name` / `aml_workspace_id` | AzureML 工作区，`deploy/scripts/07-azureml-loop.sh` 使用 |
| `acr_name` / `acr_login_server` | 私有 ACR，`deploy/scripts/08-legged-sim2sim.sh`（构建和使用 Gazebo 镜像）和 `02-osmo-service.sh`（跳过 OSMO 对该仓库的提交时校验）使用 |
| `deid_language_endpoint` / `deid_face_endpoint` | 数据脱敏用的 Azure AI 服务终结点，`deploy/scripts/10-compliance.sh deid` 使用 |
| `data_lake_account_name` / `data_lake_container_name` / `data_lake_datastore_name` | 机器人数据湖及其 AzureML 数据存储 |

## 注意事项

- **Workload Identity 的 ServiceAccount 名称**：`osmo_workload_identity_subjects` 的默认值按 OSMO 6.3.1
  chart 的默认命名设置（service 用 `osmo`，backend-operator 的 release 名假设为 `osmo-operator`）。
  部署 OSMO 时如修改了 release 名或命名空间，需同步修改并重新 apply。
- **Key Vault 仅私网**：部分订阅（如 MCAPS）有策略强制关闭 Key Vault 公网访问。写入 secret 属于数据面操作，Terraform 在 VNet 外无法完成，所以 PG 密码和 Redis 密钥改为通过敏感输出提供。
- **订阅策略**：策略还会给公网 IP 自动添加 `ip_tags`。NAT 公网 IP 已设置忽略 `ip_tags` 的变更，避免被重建、导致出口 IP 变化。Defender for Cloud 还可能自动为 AKS 启用 Microsoft Defender，由订阅统一管理，所以集群配置中忽略了 `microsoft_defender` 的变更。
- **admin IP 变化**：本机出口 IP 变化后需更新 `admin_ip_cidrs` 并 apply，否则无法访问 AKS API。
- **敏感信息**：PG 密码和 Redis 密钥会保存在 Terraform state 中。PoC 使用本地 state，请勿提交 state 文件；
  正式环境应改用加密的远程 backend（如 Azure Storage）。
- **销毁**：`terraform destroy` 会删除全部资源，Key Vault 会被直接清除（purge）。

## 验证记录

- 2026-11-05：azurerm 5.12.0 / azapi 2.13.0 / Terraform 1.17.1，`terraform validate` 通过，
  对目标订阅 `terraform plan` 通过（48 个资源）。尚未 apply。
- 2026-11-05：命名改为 CAF 规范（`naming.tf`），validate 和 plan 再次通过。
- 2026-11-06：AzureML 集成（`azureml.tf`）已 apply：新增 23 个资源，没有替换。OSMO 身份获得工作区的 `AzureML Data Scientist`，以及 AzureML 存储和数据湖的 `Storage Blob Data Contributor`。
- 2026-12-16：Azure ML GPU 计算（`azureml-compute.tf`）与第二个对等 VNet：AKS、flex 节点池、子网、NSG、角色分配、对等互联和私有 DNS 链接在评估阶段先用 Azure CLI 创建，随后导入 Terraform（20 个资源），定向 `plan` 无变更。
