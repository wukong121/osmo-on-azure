#!/usr/bin/env bash
# Step 11: attach a self-managed GPU machine to Azure Machine Learning as Kubernetes compute
# (k3s -> Azure Arc -> Azure ML extension -> attached compute), so ML engineers use it through the
# Azure ML CLI / SDK / studio / agent tools like any other Azure ML compute: command jobs,
# interactive jobs (JupyterLab, VS Code, SSH into the GPU container), MLflow tracking, data assets.
#
#   11-azureml-arc-compute.sh <step> [...]
#     connect          connect the cluster to Azure Arc (resource <CLUSTER> in the resource group)
#     dns              make the private storage endpoints resolve to the storage gateway in the cluster
#                      (jobs read and write the workspace storage and the data lake, private only)
#     extension        install the Azure ML extension (training; GPU metrics through DCGM exporter;
#                      minor-version auto-upgrade off, see fix-cluster-type)
#     fix-cluster-type known issue (Azure ML extension 1.1.119 with current Arc): Arc passes the
#                      extension identity as UserAssigned, the chart maps only SystemAssigned to "ARC",
#                      renders clusterType "Unknown" and the gateway exits with "Unknown cluster type".
#                      Sets clusterType "ARC" in the gateway config (only when it is "Unknown") and
#                      restarts the gateway; installs a guard CronJob that re-applies it whenever Arc
#                      re-renders the extension (observed every few hours)
#     attach           attach the cluster to the workspace as compute <COMPUTE> (namespace <NAMESPACE>),
#                      with the OSMO managed identity (data-plane roles on the storage accounts)
#     instance-types   GPU / CPU instance types (Kubernetes InstanceType resources)
#     workspace-acr    make the private ACR the workspace's container registry (once; Azure ML allows
#                      adding it to a workspace without one), so custom environments (e.g. dev images
#                      with sshd, needed by interactive jobs) are pulled with the compute's identity
#     devbox-hosts     print (or with APPLY=1 add to /etc/hosts) the entries that let this development
#                      machine reach the private workspace storage through the storage gateway
#                      (code upload by `az ml job create`, artifact download); needs an allow-listed IP
#     all              connect dns extension fix-cluster-type attach instance-types
#
#   CLUSTER (default h100-aml), KUBECONFIG_FILE (default /etc/rancher/k3s/k3s.yaml), COMPUTE (default
#   h100), NAMESPACE (default azureml-jobs), GPU_CPU / GPU_MEMORY (default 16 / 96Gi per GPU instance).
#
# Prerequisites: k3s on the machine (scripts/external/k3s-node.sh <name> none --gpu --k3s-version ...),
# the storage gateway (09-external-backend.sh gateway) with the machine's egress IP allow-listed,
# and the az extensions connectedk8s, k8s-extension, ml.
source "$(dirname "$0")/lib.sh"
require az kubectl jq
(( $# )) || fatal "usage: $0 connect|dns|extension|attach|instance-types|devbox-hosts|all"
load_tf_outputs

CLUSTER="${CLUSTER:-h100-aml}"
KCFG="${KUBECONFIG_FILE:-/etc/rancher/k3s/k3s.yaml}"
COMPUTE="${COMPUTE:-h100}"
NAMESPACE="${NAMESPACE:-azureml-jobs}"
AML_WORKSPACE="$(tf_out aml_workspace_name)"
LOCATION="$(az group show -n "$RG" --query location -o tsv)"
X=(kubectl --kubeconfig "$KCFG")

connect() {
  if az connectedk8s show -n "$CLUSTER" -g "$RG" -o none 2>/dev/null; then
    ok "Arc cluster $CLUSTER already connected"
  else
    info "Connecting $CLUSTER to Azure Arc (a few minutes)"
    az connectedk8s connect -n "$CLUSTER" -g "$RG" -l "$LOCATION" --kube-config "$KCFG" \
      --tags purpose=azureml-compute -o none
  fi
  az connectedk8s show -n "$CLUSTER" -g "$RG" --query "{state:connectivityStatus,k8s:kubernetesVersion,nodes:totalNodeCount}" -o table
}

dns() {
  local gw; gw="$(tf_out ingress_public_ip)"
  storage_dns_to_gateway "$gw" "${X[@]}"
  ok "Private storage endpoints resolve to the storage gateway $gw inside $CLUSTER"
}

extension() {
  if az k8s-extension show -n azureml --cluster-type connectedClusters -c "$CLUSTER" -g "$RG" -o none 2>/dev/null; then
    ok "Azure ML extension already installed"
  else
    info "Installing the Azure ML extension (training only; the NVIDIA device plugin is already on the cluster)"
    az k8s-extension create -n azureml --extension-type Microsoft.AzureML.Kubernetes \
      --cluster-type connectedClusters -c "$CLUSTER" -g "$RG" --scope cluster \
      --auto-upgrade-minor-version false --no-wait \
      --config enableTraining=True installNvidiaDevicePlugin=False installDcgmExporter=True -o none
  fi
  for _ in $(seq 1 60); do "${X[@]}" get cm gateway-config -n azureml >/dev/null 2>&1 && break; sleep 10; done
  fix_cluster_type
  for _ in $(seq 1 60); do
    [[ "$(az k8s-extension show -n azureml --cluster-type connectedClusters -c "$CLUSTER" -g "$RG" \
          --query provisioningState -o tsv)" == Succeeded ]] && break
    sleep 20
  done
  az k8s-extension show -n azureml --cluster-type connectedClusters -c "$CLUSTER" -g "$RG" \
    --query "{state:provisioningState,version:version}" -o table
  "${X[@]}" get pods -n azureml
}

fix_cluster_type() {
  local cfg
  cfg="$("${X[@]}" get cm gateway-config -n azureml -o json)"
  if jq -r '.data["config.yaml"]' <<<"$cfg" | grep -q 'clusterType: "Unknown"'; then
    jq '.data["config.yaml"] |= sub("clusterType: \"Unknown\""; "clusterType: \"ARC\"")
        | del(.metadata.resourceVersion, .metadata.uid, .metadata.creationTimestamp, .metadata.managedFields)' \
      <<<"$cfg" | "${X[@]}" replace -f - >/dev/null
    "${X[@]}" rollout restart deploy/gateway -n azureml >/dev/null
    "${X[@]}" rollout status deploy/gateway -n azureml --timeout=5m >/dev/null
    ok "gateway clusterType set to ARC (known issue workaround)"
  else
    ok "gateway clusterType: $(jq -r '.data["config.yaml"]' <<<"$cfg" | sed -n 's/^ *clusterType: //p')"
  fi
  # Arc re-applies the extension from time to time (even with auto-upgrade off), which renders
  # "Unknown" again: a guard CronJob re-applies the fix within 2 minutes (least privilege: the
  # gateway ConfigMap and Deployment only)
  "${X[@]}" apply -f - >/dev/null <<'YAML'
apiVersion: v1
kind: ServiceAccount
metadata: {name: cluster-type-guard, namespace: azureml}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata: {name: cluster-type-guard, namespace: azureml}
rules:
  - {apiGroups: [""], resources: [configmaps], resourceNames: [gateway-config], verbs: [get, update]}
  - {apiGroups: [apps], resources: [deployments], resourceNames: [gateway], verbs: [get, patch]}
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata: {name: cluster-type-guard, namespace: azureml}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: Role, name: cluster-type-guard}
subjects: [{kind: ServiceAccount, name: cluster-type-guard, namespace: azureml}]
---
apiVersion: batch/v1
kind: CronJob
metadata: {name: cluster-type-guard, namespace: azureml}
spec:
  schedule: "*/2 * * * *"
  concurrencyPolicy: Forbid
  successfulJobsHistoryLimit: 1
  failedJobsHistoryLimit: 1
  jobTemplate:
    spec:
      backoffLimit: 0
      template:
        spec:
          serviceAccountName: cluster-type-guard
          restartPolicy: Never
          containers:
            - name: guard
              image: alpine/k8s:1.36.0
              command: ["/bin/sh", "-c"]
              args:
                - |
                  # read the raw config text (-o yaml escapes the quotes of this multi-line value)
                  if kubectl get cm gateway-config -n azureml -o jsonpath='{.data.config\.yaml}' \
                      | grep -q 'clusterType: "Unknown"'; then
                    kubectl get cm gateway-config -n azureml -o json \
                      | jq '.data["config.yaml"] |= sub("clusterType: \"Unknown\""; "clusterType: \"ARC\"")' \
                      | kubectl replace -f -
                    kubectl rollout restart deploy/gateway -n azureml
                    echo "clusterType fixed"
                  else
                    echo "clusterType ok"
                  fi
YAML
  ok "cluster-type guard CronJob installed (azureml/cluster-type-guard, every 2 minutes)"
}

attach() {
  local arc_id mi_id
  arc_id="$(az connectedk8s show -n "$CLUSTER" -g "$RG" --query id -o tsv)"
  mi_id="$(az identity list -g "$RG" --query "[?clientId=='$(tf_out osmo_identity_client_id)'].id" -o tsv)"
  [[ -n "$mi_id" ]] || fatal "OSMO managed identity not found in $RG"
  "${X[@]}" create namespace "$NAMESPACE" --dry-run=client -o yaml | "${X[@]}" apply -f - >/dev/null
  if az ml compute show -n "$COMPUTE" -g "$RG" -w "$AML_WORKSPACE" -o none 2>/dev/null; then
    ok "Compute $COMPUTE already attached"
  else
    info "Attaching $CLUSTER to workspace $AML_WORKSPACE as compute $COMPUTE (namespace $NAMESPACE)"
    az ml compute attach -g "$RG" -w "$AML_WORKSPACE" --type Kubernetes -n "$COMPUTE" \
      --resource-id "$arc_id" --namespace "$NAMESPACE" \
      --identity-type UserAssigned --user-assigned-identities "$mi_id" -o none
  fi
  az ml compute show -n "$COMPUTE" -g "$RG" -w "$AML_WORKSPACE" --query "{name:name,type:type,state:provisioning_state}" -o table
}

instance_types() {
  local gpus; gpus="$("${X[@]}" get nodes -o jsonpath='{.items[0].status.allocatable.nvidia\.com/gpu}')"
  info "GPUs per node: ${gpus:-0}"
  "${X[@]}" apply -f - >/dev/null <<YAML
apiVersion: amlarc.azureml.com/v1alpha1
kind: InstanceTypeList
items:
  - metadata: {name: gpu-1}
    spec:
      resources:
        requests: {cpu: "${GPU_CPU:-16}", memory: "${GPU_MEMORY:-96Gi}"}   # GPUs go in limits only
        limits: {cpu: "${GPU_CPU:-16}", memory: "${GPU_MEMORY:-96Gi}", nvidia.com/gpu: 1}
  - metadata: {name: cpu-4}
    spec:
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

devbox_hosts() {
  local gw lines fqdn
  gw="$(tf_out ingress_public_ip)"
  lines=""
  while read -r fqdn _; do lines+="${gw} ${fqdn}"$'\n'; done < <(storage_endpoints)
  printf '%s' "$lines"
  if [[ "${APPLY:-0}" == 1 ]]; then
    sudo sed -i '/# azureml-storage-gateway$/d' /etc/hosts
    printf '%s' "$lines" | sed 's/$/ # azureml-storage-gateway/' | sudo tee -a /etc/hosts >/dev/null
    ok "Added to /etc/hosts (remove: sudo sed -i '/# azureml-storage-gateway\$/d' /etc/hosts)"
  else
    info "APPLY=1 to add these entries to /etc/hosts"
  fi
}

for s in "$@"; do
  case "$s" in
    connect) connect ;;
    dns) dns ;;
    extension) extension ;;
    fix-cluster-type) fix_cluster_type ;;
    attach) attach ;;
    instance-types) instance_types ;;
    workspace-acr) workspace_acr ;;
    devbox-hosts) devbox_hosts ;;
    all) connect; dns; extension; attach; instance_types; workspace_acr ;;
    *) fatal "unknown step: $s" ;;
  esac
done
