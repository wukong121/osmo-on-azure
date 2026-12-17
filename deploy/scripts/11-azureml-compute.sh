#!/usr/bin/env bash
# Step 11 (solution B): existing GPU VMs as Azure Machine Learning compute through AKS flex nodes.
# The VMs (any subscription in the tenant, any region) join a dedicated AKS cluster as flex nodes
# (AKS public preview) — no k3s, no Azure Arc — and the Azure ML extension on that AKS attaches it to
# the workspace as Kubernetes compute: command jobs, distributed training, interactive jobs
# (JupyterLab, VS Code, SSH into the GPU container), MLflow tracking, data assets.
#
#   11-azureml-compute.sh <step> [...]
#     credentials       admin kubeconfig of the AKS to KUBECONFIG_FILE (local accounts stay enabled:
#                       the Azure ML extension does not support AKS without them)
#     network           Unbounded-Net pod networking: site "cluster" (AKS nodes) and site "flex-site"
#                       (FLEX_NODE_CIDRS, the GPU VMs' address ranges), peered over the existing
#                       layer-3 path (VNet peering); no WireGuard gateway
#     gpu-operator      NVIDIA GPU Operator with driver and toolkit disabled (the host provides the
#                       driver, the flex node configures the NVIDIA runtime and CDI)
#     join <vm-id>      join a GPU VM: system-assigned identity, Flex Node Agent Role on the pool,
#                       bootstrap through `az vm run-command` (no SSH needed), wait for the node.
#                       The host must be dedicated: bootstrap masks Docker / containerd on it
#     remove <vm-id>    drain, reset the host, delete the node and the Azure Machine, drop the role
#     extension         Azure ML extension on the AKS (training; minor-version auto-upgrade off)
#     attach            attach the AKS to the workspace as compute COMPUTE (namespace NAMESPACE) with
#                       the OSMO managed identity (data-plane roles on the storage accounts and ACR)
#     instance-types    gpu-1, gpu-2, ... up to the GPUs of the largest flex node, and cpu-4, pinned to
#                       the flex pool; CPU and memory split per GPU from the node's allocatable
#     workspace-acr     make the private ACR the workspace's container registry (once; Azure ML allows
#                       adding it to a workspace without one), so custom environments (dev images with
#                       sshd, needed by interactive jobs) are pulled with the compute's identity
#     status            nodes, GPUs, Azure Machines, compute and instance types
#     all               credentials network gpu-operator extension attach workspace-acr
#                       (then: join <vm-id> for each GPU VM, instance-types)
#
#   FLEX_NODE_CIDRS (comma-separated; required by network), FLEX_POD_CIDR (default 10.249.0.0/16),
#   COMPUTE (default flex-h100), NAMESPACE (default azureml-jobs),
#   KUBECONFIG_FILE (default ~/.kube/<aks>-admin.yaml), FLEX_NODE_VERSION (default v0.3.0),
#   UNBOUNDED_VERSION (default v0.21.0); GPU_OPERATOR_VERSION comes from lib.sh.
#
# Prerequisites: Terraform with aml_compute_enabled = true (AKS without a network plugin, flex node
# pool) and the GPU VMs' VNets in peered_vnets (peering + private DNS links, non-overlapping ranges);
# preview features Microsoft.ContainerService/AKSFlexNodePreview and PutMachinePreview registered;
# az extensions aks-preview (>= 22.0.0b8), k8s-extension, ml; helm. The NVIDIA driver must already be
# installed on each GPU VM.
source "$(dirname "$0")/lib.sh"
require az kubectl jq helm curl
(( $# )) || fatal "usage: $0 credentials|network|gpu-operator|join <vm-id>|remove <vm-id>|extension|attach|instance-types|workspace-acr|status|all"
load_tf_outputs

ARG="$(tf_out aml_compute_resource_group)"
CLUSTER="$(tf_out aml_compute_aks_name)"
POOL="$(tf_out aml_compute_flex_pool)"
[[ -n "$CLUSTER" ]] || fatal "aml_compute_enabled is false in Terraform"
COMPUTE="${COMPUTE:-flex-h100}"
NAMESPACE="${NAMESPACE:-azureml-jobs}"
KCFG="${KUBECONFIG_FILE:-$HOME/.kube/$CLUSTER-admin.yaml}"
FLEX_POD_CIDR="${FLEX_POD_CIDR:-10.249.0.0/16}"
FLEX_NODE_VERSION="${FLEX_NODE_VERSION:-v0.3.0}"
UNBOUNDED_VERSION="${UNBOUNDED_VERSION:-v0.21.0}"
AML_WORKSPACE="$(tf_out aml_workspace_name)"
FLEX_AGENT_ROLE="8f139b0f-7eaf-460b-a9da-5b1246d9ed0d"   # Azure Kubernetes Service Flex Node Agent Role
X=(kubectl --kubeconfig "$KCFG")

aks_id()  { az aks show -g "$ARG" -n "$CLUSTER" --query id -o tsv 2>/dev/null; }
pool_id() { echo "$(aks_id)/agentPools/$POOL"; }

credentials() {
  install -d -m 0700 "$(dirname "$KCFG")"
  az aks get-credentials -g "$ARG" -n "$CLUSTER" --admin --file "$KCFG" --overwrite-existing --only-show-errors
  chmod 600 "$KCFG"
  "${X[@]}" get nodes -o wide
  ok "kubeconfig: $KCFG"
}

install_unbounded_cli() {
  if command -v kubectl-unbounded >/dev/null && kubectl-unbounded version 2>/dev/null | grep -q "^${UNBOUNDED_VERSION#v} "; then return; fi
  local d; d="$(mktemp -d)"
  local base="https://github.com/Azure/unbounded/releases/download/$UNBOUNDED_VERSION"
  curl -fsSLo "$d/cli.tar.gz" "$base/kubectl-unbounded-linux-amd64.tar.gz"
  curl -fsSLo "$d/checksums.txt" "$base/checksums.txt"
  (cd "$d" && awk '$2 == "kubectl-unbounded-linux-amd64.tar.gz" {print $1 "  cli.tar.gz"}' checksums.txt | sha256sum --check --strict)
  tar -xzf "$d/cli.tar.gz" -C "$d" && sudo install -m 0755 "$d/kubectl-unbounded" /usr/local/bin/kubectl-unbounded
  rm -rf "$d"
}

network() {
  [[ -n "${FLEX_NODE_CIDRS:-}" ]] || fatal "set FLEX_NODE_CIDRS to the GPU VMs' address ranges, e.g. 10.42.0.0/16"
  install_unbounded_cli
  local node_cidr pod_cidr
  node_cidr="$(az network vnet subnet show --ids "$(az aks show -g "$ARG" -n "$CLUSTER" --query "agentPoolProfiles[?name=='systempool'].vnetSubnetId | [0]" -o tsv)" --query addressPrefix -o tsv)"
  pod_cidr="$(az aks show -g "$ARG" -n "$CLUSTER" --query networkProfile.podCidr -o tsv)"
  if "${X[@]}" get site flex-site >/dev/null 2>&1; then
    "${X[@]}" patch site flex-site --type merge -p "$(jq -nc --arg c "$FLEX_NODE_CIDRS" '{spec:{nodeCidrs:($c|split(","))}}')"
    ok "flex-site node ranges: $FLEX_NODE_CIDRS"
  else
    info "Installing Unbounded-Net $UNBOUNDED_VERSION (cluster: $node_cidr / $pod_cidr, flex: $FLEX_NODE_CIDRS / $FLEX_POD_CIDR)"
    KUBECONFIG="$KCFG" kubectl unbounded install --timeout 5m
    KUBECONFIG="$KCFG" kubectl unbounded site init --name flex-site \
      --cluster-node-cidr "$node_cidr" --cluster-pod-cidr "$pod_cidr" \
      --node-cidr "${FLEX_NODE_CIDRS%%,*}" --pod-cidr "$FLEX_POD_CIDR"
    [[ "$FLEX_NODE_CIDRS" == *,* ]] && "${X[@]}" patch site flex-site --type merge \
      -p "$(jq -nc --arg c "$FLEX_NODE_CIDRS" '{spec:{nodeCidrs:($c|split(","))}}')"
    # site init creates WireGuard gateway defaults; the VNet-peered topology meshes the nodes instead
    "${X[@]}" delete sitegatewaypoolassignments cluster flex-site --ignore-not-found
    "${X[@]}" delete gatewaypool gw-main --ignore-not-found
  fi
  "${X[@]}" apply -f - >/dev/null <<'YAML'
apiVersion: net.unbounded-cloud.io/v1alpha1
kind: SitePeering
metadata: {name: cluster-flex-private-l3}
spec: {sites: [cluster, flex-site], meshNodes: true, tunnelProtocol: Auto}
YAML
  "${X[@]}" -n unbounded-system rollout status ds/unbounded-net-node --timeout=5m
  "${X[@]}" wait --for=condition=Ready nodes --all --timeout=5m
  "${X[@]}" get sites,sitepeerings -o wide
}

gpu_operator() {
  helm repo add nvidia https://helm.ngc.nvidia.com/nvidia >/dev/null 2>&1 || true
  helm repo update nvidia >/dev/null
  helm --kubeconfig "$KCFG" upgrade --install gpu-operator nvidia/gpu-operator -n gpu-operator --create-namespace \
    --version "$GPU_OPERATOR_VERSION" \
    --set driver.enabled=false --set toolkit.enabled=false \
    --set devicePlugin.enabled=true --set gfd.enabled=true \
    --set 'validator.toolkit.env[0].name=NVIDIA_VISIBLE_DEVICES' \
    --set 'validator.toolkit.env[0].value=nvidia.com/gpu=all' --wait --timeout 10m >/dev/null
  ok "GPU Operator $GPU_OPERATOR_VERSION (driver and toolkit off)"
}

vm_name() { az vm show --ids "$1" --query name -o tsv; }

join() {
  local vm="${1:?usage: join <vm-resource-id>}" name principal fqdn script node
  name="$(vm_name "$vm")"; node="${name,,}"
  principal="$(az vm identity assign --ids "$vm" --query systemAssignedIdentity -o tsv)"
  if [[ -z "$(az role assignment list --assignee "$principal" --role "$FLEX_AGENT_ROLE" --scope "$(pool_id)" --query "[].id" -o tsv)" ]]; then
    az role assignment create --assignee-object-id "$principal" --assignee-principal-type ServicePrincipal \
      --role "$FLEX_AGENT_ROLE" --scope "$(pool_id)" -o none
    info "Waiting for the role assignment to propagate"; sleep 60
  fi
  fqdn="$(az aks show -g "$ARG" -n "$CLUSTER" --query fqdn -o tsv)"
  script="$(mktemp)"
  cat >"$script" <<EOF
set -e
nvidia-smi -L >/dev/null || { echo "NVIDIA driver missing on the host"; exit 1; }
curl -sk -o /dev/null -w 'AKS API reachable: %{http_code}\n' https://$fqdn:443
d=/run/aks-flex-node-bootstrap; install -d -m 0700 \$d; cd \$d
curl -fsSLo bootstrap.sh https://raw.githubusercontent.com/Azure/AKSFlexNode/$FLEX_NODE_VERSION/scripts/bootstrap.sh
bash -n bootstrap.sh
curl -fsSLo checksums.txt https://github.com/Azure/AKSFlexNode/releases/download/$FLEX_NODE_VERSION/checksums.txt
sha="\$(awk '\$2 == "aks-flex-node-linux-amd64.tar.gz" {print \$1}' checksums.txt)"
bash bootstrap.sh --auth msi --fetch-bootstrap-data --cluster-resource-id "$(aks_id)" --agent-pool-name "$POOL" \
  --agent-version "$FLEX_NODE_VERSION" --agent-sha256 "\$sha" >/var/log/aks-flex-node-bootstrap.log 2>&1 \
  || { tail -40 /var/log/aks-flex-node-bootstrap.log; exit 1; }
grep -E "WARNING|GPU devices" /var/log/aks-flex-node-bootstrap.log | sort -u
tail -1 /var/log/aks-flex-node-bootstrap.log
EOF
  info "Bootstrapping $name (masks Docker / containerd on the host; about 2 minutes)"
  az vm run-command invoke --ids "$vm" --command-id RunShellScript --scripts "@$script" --query "value[0].message" -o tsv
  rm -f "$script"
  "${X[@]}" wait --for=create "node/$node" --timeout=5m
  "${X[@]}" wait --for=condition=Ready "node/$node" --timeout=10m
  "${X[@]}" get node "$node" -o wide
  ok "$name joined pool $POOL"
}

remove() {
  local vm="${1:?usage: remove <vm-resource-id>}" name node principal
  name="$(vm_name "$vm")"; node="${name,,}"
  "${X[@]}" drain "$node" --ignore-daemonsets --delete-emptydir-data --timeout=5m || warn "drain incomplete"
  az vm run-command invoke --ids "$vm" --command-id RunShellScript --query "value[0].message" -o tsv \
    --scripts 'env AZURE_CONFIG_DIR=/etc/aks-flex-node/azure TERM=dumb /usr/local/bin/aks-flex-node reset 2>&1 | tail -3' || true
  "${X[@]}" delete node "$node" --ignore-not-found
  if [[ -n "$(az aks machine list -g "$ARG" --cluster-name "$CLUSTER" --nodepool-name "$POOL" --query "[?name=='$node'].name" -o tsv)" ]]; then
    az aks nodepool delete-machines -g "$ARG" --cluster-name "$CLUSTER" --nodepool-name "$POOL" --machine-names "$node" -o none
  fi
  principal="$(az vm show --ids "$vm" --query identity.principalId -o tsv)"
  [[ -n "$principal" ]] && az role assignment delete --assignee "$principal" --role "$FLEX_AGENT_ROLE" --scope "$(pool_id)" 2>/dev/null || true
  ok "$name removed (Docker / containerd stay masked on the host: systemctl unmask docker containerd)"
}

extension() {
  if az k8s-extension show -n azureml --cluster-type managedClusters -c "$CLUSTER" -g "$ARG" -o none 2>/dev/null; then
    ok "Azure ML extension already installed"
  else
    info "Installing the Azure ML extension (training only; device plugin and DCGM come from the GPU Operator)"
    az k8s-extension create -n azureml --extension-type Microsoft.AzureML.Kubernetes \
      --cluster-type managedClusters -c "$CLUSTER" -g "$ARG" --scope cluster \
      --auto-upgrade-minor-version false \
      --config enableTraining=True installNvidiaDevicePlugin=False installDcgmExporter=False -o none
  fi
  az k8s-extension show -n azureml --cluster-type managedClusters -c "$CLUSTER" -g "$ARG" \
    --query "{state:provisioningState,version:version}" -o table
}

attach() {
  local mi_id
  mi_id="$(az identity list -g "$RG" --query "[?clientId=='$(tf_out osmo_identity_client_id)'].id" -o tsv)"
  [[ -n "$mi_id" ]] || fatal "OSMO managed identity not found in $RG"
  "${X[@]}" create namespace "$NAMESPACE" --dry-run=client -o yaml | "${X[@]}" apply -f - >/dev/null
  if az ml compute show -n "$COMPUTE" -g "$RG" -w "$AML_WORKSPACE" -o none 2>/dev/null; then
    ok "Compute $COMPUTE already attached"
  else
    info "Attaching $CLUSTER to workspace $AML_WORKSPACE as compute $COMPUTE (namespace $NAMESPACE)"
    az ml compute attach -g "$RG" -w "$AML_WORKSPACE" --type Kubernetes -n "$COMPUTE" \
      --resource-id "$(aks_id)" --namespace "$NAMESPACE" \
      --identity-type UserAssigned --user-assigned-identities "$mi_id" -o none
  fi
  az ml compute show -n "$COMPUTE" -g "$RG" -w "$AML_WORKSPACE" --query "{name:name,type:type,state:provisioning_state}" -o table
}

instance_types() {
  local node gpus cpu_m mem_ki items="" g
  # the flex node with the most GPUs sets the sizes; 90 % of allocatable leaves room for daemon sets
  node="$("${X[@]}" get nodes -l "kubernetes.azure.com/agentpool=$POOL" -o json | jq -r '
    [.items[] | {n: .metadata.name, g: (.status.allocatable["nvidia.com/gpu"] // "0" | tonumber)}] | max_by(.g) | .n // empty')"
  [[ -n "$node" ]] || fatal "no flex node in pool $POOL yet (join a GPU VM first)"
  read -r gpus cpu_m mem_ki < <("${X[@]}" get node "$node" -o json | jq -r '.status.allocatable |
    [(.["nvidia.com/gpu"] // "0"), (.cpu | if endswith("m") then rtrimstr("m") | tonumber else tonumber * 1000 end), (.memory | rtrimstr("Ki") | tonumber)] | @tsv')
  (( gpus > 0 )) || fatal "node $node has no allocatable GPU (is the GPU Operator running?)"
  local cpu_per=$(( cpu_m * 9 / 10 / gpus / 1000 )) mem_per=$(( mem_ki * 9 / 10 / gpus / 1048576 ))
  info "$node: $gpus GPUs; per GPU $cpu_per CPU, ${mem_per}Gi"
  for g in 1 2 4 8; do
    (( g <= gpus )) || break
    items+="
  - metadata: {name: gpu-$g}
    spec:
      nodeSelector: {osmo.flex/pool: $POOL}
      resources:
        requests: {cpu: \"$(( cpu_per * g ))\", memory: \"$(( mem_per * g ))Gi\"}   # GPUs go in limits only
        limits: {cpu: \"$(( cpu_per * g ))\", memory: \"$(( mem_per * g ))Gi\", nvidia.com/gpu: $g}"
  done
  "${X[@]}" apply -f - >/dev/null <<YAML
apiVersion: amlarc.azureml.com/v1alpha1
kind: InstanceTypeList
items:$items
  - metadata: {name: cpu-4}
    spec:
      nodeSelector: {osmo.flex/pool: $POOL}
      resources:
        requests: {cpu: "4", memory: "16Gi"}
        limits: {cpu: "4", memory: "16Gi"}
YAML
  "${X[@]}" get instancetype
}

workspace_acr() {
  local acr_id current
  acr_id="$(az acr show -n "$(tf_out acr_name)" --query id -o tsv)"
  current="$(az ml workspace show -n "$AML_WORKSPACE" -g "$RG" --query container_registry -o tsv)"
  if [[ -z "$current" ]]; then
    info "Associating $acr_id with $AML_WORKSPACE"
    # -u: the workspace had no registry before, so no earlier job depends on one
    az ml workspace update -n "$AML_WORKSPACE" -g "$RG" --container-registry "$acr_id" -u -o none
  elif [[ "${current,,}" != "${acr_id,,}" ]]; then
    warn "workspace already uses $current (Azure ML allows setting it only once)"
  fi
  ok "workspace container registry: $(az ml workspace show -n "$AML_WORKSPACE" -g "$RG" --query container_registry -o tsv)"
}

status() {
  "${X[@]}" get nodes -L net.unbounded-cloud.io/site,nvidia.com/gpu.product,nvidia.com/gpu.count -o wide
  az aks machine list -g "$ARG" --cluster-name "$CLUSTER" --nodepool-name "$POOL" \
    --query "[].{machine:name,state:properties.provisioningState,version:properties.kubernetes.currentOrchestratorVersion}" -o table
  az ml compute show -n "$COMPUTE" -g "$RG" -w "$AML_WORKSPACE" --query "{name:name,type:type,state:provisioning_state}" -o table
  "${X[@]}" get instancetype
}

step="$1"; shift
case "$step" in
  credentials)    credentials ;;
  network)        network ;;
  gpu-operator)   gpu_operator ;;
  join)           join "$@" ;;
  remove)         remove "$@" ;;
  extension)      extension ;;
  attach)         attach ;;
  instance-types) instance_types ;;
  workspace-acr)  workspace_acr ;;
  status)         status ;;
  all)            credentials; network; gpu_operator; extension; attach; workspace_acr
                  info "Next: $0 join <vm-resource-id> for each GPU VM, then $0 instance-types" ;;
  *)              fatal "unknown step: $step" ;;
esac
