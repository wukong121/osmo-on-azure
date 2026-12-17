# 已有 GPU 虚拟机以 AKS flex node 接入 Azure ML

> 状态（2026-12-16）：已端到端验证。一台已有的双卡 H100 虚拟机（另一个订阅、另一个区域）以 **AKS flex node（公开预览）** 加入 AKS，再经 Azure ML 扩展挂载为 Kubernetes 计算；GPU 冒烟作业、开发容器（SSH）、双卡 DDP 训练（NVLink）、MLflow 指标和模型登记全部通过。此前还在一台 T4 虚拟机上走通了同一流程。

## 1. 背景与结论

Azure ML 的计算实例和计算集群由 Azure ML 创建，不能纳入已有虚拟机。GPU 以“已建好的虚拟机”形式交付时，用 AKS flex nodes 把这些虚拟机作为工作节点加入一个专用 AKS，再在 AKS 上直接安装 Azure ML 扩展，挂载为 Kubernetes 计算：

| 方面 | 做法 |
|---|---|
| Kubernetes 控制面 | AKS 托管，不需要自建 Kubernetes |
| 已有虚拟机 | 以 flex node 加入（虚拟机或裸金属，可跨订阅、跨区域），主机用托管身份认证 |
| Azure ML 扩展 | 直接装在 AKS 上（`managedClusters`），不需要 Azure Arc |
| 节点网络 | 三层互通（VNet 对等互联 / VPN / ExpressRoute）+ Unbounded-Net 提供 Pod 网络 |
| 与 AKS 节点池混用 | 同一集群可同时有 AKS 节点池（系统组件、开发节点池等）和 flex 节点 |
| 支持状态 | **公开预览**（不建议直接用于生产，预览期可获得产品团队支持） |

研发侧（`amlx` / MCP / Skill、开发容器、作业 YAML）与使用托管计算时一致。PoC 的完整验证见 [azureml-gpu-poc-report.md](azureml-gpu-poc-report.md)，部署脚本为 `deploy/scripts/11-azureml-compute.sh`（Terraform：`aml_compute_enabled`）。

## 2. 架构

```mermaid
flowchart LR
  subgraph AZ1["AKS 所在区域"]
    subgraph AKS["AKS（--network-plugin none）"]
      SYS["系统节点池<br/>Azure ML 扩展 · Volcano<br/>Unbounded-Net · GPU Operator"]
    end
    WS["Azure ML 工作区<br/>私有终结点：存储 · ACR · 工作区"]
  end
  subgraph AZ2["GPU 虚拟机所在区域 / 订阅"]
    H["已有 GPU 虚拟机<br/>flex node 代理（systemd-nspawn）<br/>NVIDIA 驱动（主机预装）"]
  end
  SYS <-- "VNet 对等互联（三层）<br/>Unbounded-Net Pod 网络" --> H
  H -- "托管身份：Flex Node Agent Role" --> AKS
  H -- "私网拉取镜像、读写数据<br/>（私有 DNS 区域链接到该 VNet）" --> WS
  WS -- "作业 · 开发容器" --> SYS
```

- flex node 代理在主机上用 systemd-nspawn 运行一个隔离的 Kubernetes 工作节点（kubelet、containerd），节点镜像带 NVIDIA 运行时；检测到 GPU 时自动绑定设备、生成 CDI 配置。
- AKS 托管的网络插件（Azure CNI 等）不覆盖 flex node，因此集群以 `--network-plugin none` 创建，由 Unbounded-Net 为 AKS 节点和 flex node 提供 Pod 网络。两个网络位置各是一个 Site，通过 `SitePeering` 在已有的三层网络上互通。
- GPU 驱动由主机提供（flex node 不安装驱动）；GPU Operator 只负责设备插件和 GFD（`driver.enabled=false`、`toolkit.enabled=false`）。

## 3. 验证环境

| 项 | 配置 |
|---|---|
| AKS | 1.36.2，`--network-plugin none`，公网 API Server（验证用，未限制来源 IP），本地账号开启（Azure ML 扩展的要求），1 × `Standard_D8s_v4` 系统节点，出站走 NAT 网关 |
| 组件版本 | Flex Node 代理 v0.3.0（节点 rootfs `agent-ubuntu2404-nvidia:v20261031`）、Unbounded v0.21.0、GPU Operator v26.7.2、Azure ML 扩展 1.1.119、`aks-preview` 22.0.0b8、Azure CLI 2.92.0 |
| 网段 | AKS 节点子网 10.10.16.0/24；AKS Pod 10.248.0.0/16；flex Pod 10.249.0.0/16；Service 10.250.0.0/16 |
| 主机 ① | `Standard_NC8as_T4_v3`（Spot），Ubuntu HPC 24.04 镜像（预装驱动 580.178.04，内核 6.8），与 AKS 同一 VNet |
| 主机 ② | `Standard_NC80adis_H100_v5`（2 × H100 NVL，NVLink），Ubuntu 24.04，内核 7.0，驱动 620.70.10（open），**另一个订阅、另一个区域**，经跨区域 VNet 对等互联（Pod 往返约 180 ms） |
| Azure ML | 已有工作区（私有存储、私有 ACR），计算身份为用户分配托管身份；实例类型带 `nodeSelector` 指向 flex 节点池 |

## 4. 部署步骤

### 4.1 订阅与集群

```bash
az extension add --name aks-preview --allow-preview true --version 22.0.0b8 --upgrade
az feature register --namespace Microsoft.ContainerService --name AKSFlexNodePreview
az feature register --namespace Microsoft.ContainerService --name PutMachinePreview
az provider register --namespace Microsoft.ContainerService --wait

az aks create -g <rg> -n <aks> -l <region> --kubernetes-version 1.36.2 \
  --nodepool-name systempool --node-count 1 --node-vm-size Standard_D8s_v4 \
  --network-plugin none --pod-cidr 10.248.0.0/16 --vnet-subnet-id <aks-subnet-id> \
  --service-cidr 10.250.0.0/16 --dns-service-ip 10.250.0.10 \
  --outbound-type userAssignedNATGateway --enable-managed-identity \
  --ssh-access disabled --no-ssh-key
az aks get-credentials -g <rg> -n <aks> --admin --file <kubeconfig>
```

系统节点在安装 Unbounded-Net 之前是 NotReady，属正常现象。

### 4.2 Pod 网络（Unbounded-Net）

```bash
# kubectl-unbounded v0.21.0（github.com/Azure/unbounded releases，按 checksums.txt 校验）
kubectl unbounded install --timeout 5m
kubectl unbounded site init --name flex-site \
  --cluster-node-cidr <AKS 节点子网> --cluster-pod-cidr 10.248.0.0/16 \
  --node-cidr <GPU 虚拟机所在网段> --pod-cidr 10.249.0.0/16
# site init 会创建 WireGuard 网关的默认对象；三层互通的拓扑不需要，删除
kubectl delete sitegatewaypoolassignments cluster flex-site
kubectl delete gatewaypool gw-main
kubectl apply -f - <<'EOF'
apiVersion: net.unbounded-cloud.io/v1alpha1
kind: SitePeering
metadata: {name: cluster-flex-private-l3}
spec: {sites: [cluster, flex-site], meshNodes: true, tunnelProtocol: Auto}
EOF
```

### 4.3 flex 节点池与主机

```bash
az aks nodepool add -g <rg> --cluster-name <aks> --name flexgpu --vm-set-type FlexNodes \
  --mode User --kubernetes-version 1.36.2 --max-pods 110 --max-unavailable 1 \
  --labels osmo.flex/pool=flexgpu

# 主机：开启系统分配身份，授予池范围的 Flex Node Agent Role
az vm identity assign -g <vm-rg> -n <vm>
az role assignment create --assignee-object-id <vm-principal-id> --assignee-principal-type ServicePrincipal \
  --role 8f139b0f-7eaf-460b-a9da-5b1246d9ed0d --scope <aks-resource-id>/agentPools/flexgpu
```

在主机上以 root 运行引导脚本（按 release 的 `checksums.txt` 校验代理包）：

```bash
bash bootstrap.sh --auth msi --fetch-bootstrap-data \
  --cluster-resource-id <aks-resource-id> --agent-pool-name flexgpu \
  --agent-version v0.3.0 --agent-sha256 <sha256>
```

主机无法直接 SSH 时（例如对等互联不可传递），可用 `az vm run-command invoke --command-id RunShellScript` 通过虚拟机代理执行，本次 H100 即如此。引导约 2 分钟，完成后节点 Ready，Azure 中出现对应的 Machine 资源（`az aks machine list`）。

### 4.4 GPU Operator

```bash
helm install --create-namespace -n gpu-operator gpu-operator nvidia/gpu-operator --version v26.7.2 \
  --set driver.enabled=false --set toolkit.enabled=false \
  --set devicePlugin.enabled=true --set gfd.enabled=true \
  --set 'validator.toolkit.env[0].name=NVIDIA_VISIBLE_DEVICES' \
  --set 'validator.toolkit.env[0].value=nvidia.com/gpu=all'
```

### 4.5 Azure ML 扩展与计算

```bash
az k8s-extension create -n azureml --extension-type Microsoft.AzureML.Kubernetes \
  --cluster-type managedClusters -c <aks> -g <rg> --scope cluster --auto-upgrade-minor-version false \
  --config enableTraining=True installNvidiaDevicePlugin=False installDcgmExporter=False
az ml compute attach -g <ws-rg> -w <workspace> --type Kubernetes -n flex-h100 \
  --resource-id <aks-resource-id> --namespace azureml-jobs \
  --identity-type UserAssigned --user-assigned-identities <identity-id>
```

AKS 必须与工作区在同一订阅；GPU 虚拟机可以在其他订阅。实例类型通过 `nodeSelector` 指向 flex 节点池，GPU 只写在 `limits`：

```yaml
apiVersion: amlarc.azureml.com/v1alpha1
kind: InstanceTypeList
items:
  - metadata: {name: gpu-1}
    spec:
      nodeSelector: {osmo.flex/pool: flexgpu}
      resources:
        requests: {cpu: "35", memory: "282Gi"}
        limits: {cpu: "35", memory: "282Gi", nvidia.com/gpu: 1}
  - metadata: {name: gpu-2}
    spec:
      nodeSelector: {osmo.flex/pool: flexgpu}
      resources:
        requests: {cpu: "70", memory: "564Gi"}
        limits: {cpu: "70", memory: "564Gi", nvidia.com/gpu: 2}
```

### 4.6 GPU 虚拟机在另一个 VNet 时

- **网段不能重叠**：GPU 虚拟机所在 VNet 与 AKS 的 VNet，以及双方已有的对等网络、Pod / Service 网段都不能重叠。本次 H100 原 VNet 与已有对等网络重叠，验证前为其增加新网段、把网卡移到新子网（虚拟机解除分配状态下操作，私网 IP 改变，公网 IP 不变）。
- **对等互联**：两端各建一条 peering（跨订阅需对端 VNet 的 Network Contributor 权限）。
- **私有 DNS**：作业镜像由主机上的 containerd 拉取，使用主机所在 VNet 的 DNS。需要把工作区的私有 DNS 区域（ACR、Blob、DFS、AzureML 等）链接到 GPU 虚拟机的 VNet；`privatelink.*` 区域使用 `NxDomainRedirect`，未登记的名字回退到公网解析。做法与 `infra/terraform/peering.tf` 相同。
- **NSG**：节点之间默认 `VirtualNetwork` 规则即可；若有 JIT 等拒绝 22 端口的规则，按需放通管理网段的 SSH。

## 5. 验证结果

| # | 验证项 | T4 | 双卡 H100（跨订阅、跨区域） |
|---|---|---|---|
| F1 | 主机加入集群，Machine 资源 Succeeded | ✅ 约 2 分钟 | ✅ 约 2 分钟 |
| F2 | 跨 Site Pod 互通、集群 DNS、`kubectl logs/exec` | ✅ 约 1 ms | ✅ 约 180 ms |
| F3 | GPU 识别（GFD 标签、可分配 GPU） | ✅ Tesla-T4 × 1 | ✅ H100-NVL × 2，容器内可见 NVLink（NV12） |
| F4 | GPU Pod **不指定** `runtimeClassName`（Azure ML 作业的情况） | ✅ | ✅ |
| F5 | Azure ML 扩展（AKS 直装） | ✅ 一次成功，无需绕过 | 同左（同一集群） |
| F6 | 冒烟作业（PyTorch CUDA） | ✅ | ✅ |
| F7 | 私有 ACR 经私网 + 托管身份拉取镜像 | ✅ | ✅ 8.8 GB 镜像首次约 6 分钟（跨区域） |
| F8 | 开发容器（`pytorch-dev`），SSH 登录可见 GPU | ✅ | ✅ |
| F9 | 训练作业 + MLflow 指标 | ✅ | ✅ |
| F10 | 多卡分布式（`distribution: pytorch`，2 进程） | — | ✅ NCCL all-reduce 总线带宽约 200 GB/s（NVLink） |
| F11 | 模型登记，关联来源作业 | ✅ | ✅ |
| F12 | 数据集只读挂载（FUSE） | — | ⚠️ 需补充 `/dev/fuse`，见第 6 节 |
| F13 | 主机停机后再启动，自动重新加入 | — | ✅ 节点 Ready、GPU 可分配，无需操作 |

双卡 DDP 作业 YAML（`amlx run -f job.yml`）：

```yaml
type: command
code: .
command: python train_ddp.py
environment: azureml:pytorch-dev@latest
compute: azureml:flex-h100
distribution: {type: pytorch, process_count_per_instance: 2}
resources: {instance_count: 1, instance_type: gpu-2}
```

## 6. 注意事项

| 现象 / 要求 | 说明 |
|---|---|
| 主机需专用 | 引导会屏蔽主机上的 Docker（`docker.service → /dev/null`），并修改 nftables、apt、swap 配置；预检提示会停用主机的 containerd，但本次主机自带的 containerd 仍在运行，需手工 `systemctl stop` / `mask`。主机上原有的容器负载需迁走。卸载用 `aks-flex-node reset`（是否完全还原 Docker 未验证） |
| 磁盘空间 | flex node 的工作节点（kubelet、containerd、镜像）位于系统盘 `/var/lib/machines`，kubelet 按系统盘计算 ephemeral-storage。本次主机系统盘 247 GB，其中 140 GB 是主机原有的 containerd 数据，拉取 15 GB 的 Isaac Lab 镜像时可用空间低于驱逐阈值（约 40 GB），节点进入 DiskPressure：正在运行的作业被驱逐（`PodEvicted … ephemeral-storage`），新作业在校验阶段失败（`Invalid instance type … exceeded the node size`）。把主机原有数据移到数据盘后恢复。正式环境应保证系统盘有足够空间（大镜像 × 数量 + 40 GB 以上余量），或使用更大的系统盘 |
| 缺少 FUSE 设备 | 代理 v0.3.0 生成的 nspawn 配置透传了 GPU、InfiniBand、`/dev/kvm`、`/dev/net/tun` 等设备，但没有 `/dev/fuse`，Azure ML 数据集只读挂载（`ro_mount`）报 `data-capability.UriMountSession.PyFuseError`。临时处理（主机上执行，重启后失效）：`systemctl set-property --runtime systemd-nspawn@kube1.service "DeviceAllow=/dev/fuse rwm"`，再 `machinectl bind --mkdir kube1 /dev/fuse /dev/fuse`。nspawn 配置由代理在每次启动时重新生成，不要直接修改。已整理为产品反馈 |
| 驱动由主机提供 | flex node 不安装 NVIDIA 驱动；镜像预装（如 Ubuntu HPC 镜像）或自行安装。官方实验手册验证的是驱动 580 + 内核 6.8；本次驱动 620 + 内核 7.0 也正常工作。驱动、内核和节点镜像版本建议固定 |
| 首次拉取镜像慢 | 作业在 Azure ML 中显示排队 / 准备中，实际在拉取镜像；跨区域时更明显。试用前预拉常用镜像，或让 ACR 异地复制到 GPU 所在区域 |
| 开发容器镜像 | 必须包含 `openssh-server`，否则服务停在 NotStarted；使用 `pytorch-dev` / `isaaclab-dev` 等开发镜像 |
| 集群不能停止 | 含 flex 节点池的集群不能执行 `az aks stop`，系统节点持续计费 |
| 不能用门户管理 | flex 节点池只能通过 CLI / API 创建和管理 |
| Machine 清理 | 移除主机：`kubectl drain` → 主机上 `aks-flex-node reset` → `kubectl delete node` → `az aks nodepool delete-machines` → 删除池范围角色分配 |
| 对等互联不可传递 | 管理机与 GPU 虚拟机不在同一对等关系中时无法 SSH，可用 `az vm run-command` |

## 7. 未验证 / 后续

- 多节点（两台 8 卡）跨节点分布式训练与 InfiniBand（ND 系列需额外部署 RDMA 组件）
- flex 节点池的 Kubernetes 升级（主机停机再启动后的自动恢复已验证）
- KAI / OSMO 与 Azure ML 扩展（Volcano）在同一集群按节点池共存（[scheduler-options.md](scheduler-options.md) 推荐架构）
- 私有 API Server、限制来源 IP 的 API Server（需放通 Azure ML 控制面 IP 段）

## 参考

- [What are flex nodes for AKS?（Microsoft Learn）](https://learn.microsoft.com/azure/aks/flex-nodes-for-aks-overview)
- [Azure/AKSFlexNode](https://github.com/Azure/AKSFlexNode)：`docs/labs/gpu-node-setup.md`、`docs/labs/aks-public-cluster-unbounded-net-vnet-peering.md`
- [Deploy Azure Machine Learning extension on Kubernetes](https://learn.microsoft.com/azure/machine-learning/how-to-deploy-kubernetes-extension)
