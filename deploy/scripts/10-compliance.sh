#!/usr/bin/env bash
# Step 10: compliance-aware scheduling demo (deploy/workflows/compliance.yaml).
#   Usage: 10-compliance.sh <step> [...]
#     seed                         sample externally sourced dataset with test personal data, registered
#                                  as <ASSET>:<VERSION> (default external-robot-recordings:1),
#                                  classification=restricted, residency=$RESIDENCY (default azure-westus3)
#     deid [<asset[:version]>]     de-identify on Azure (Azure AI Language + Azure AI Face) -> new version,
#                                  classification=deidentified (needs infra/terraform/ai-services.tf)
#     run <asset[:version]> <pool> policy check on the Azure pool first; only if allowed, submit the
#                                  consuming job to <pool> (which re-checks before downloading) and
#                                  publish its results + manifest to compliance-runs/<run_id>/<pool>/
# Prerequisites: AzureML resources (infra/terraform/azureml.tf); for deid, deid_enabled = true.
source "$(dirname "$0")/lib.sh"
require jq osmo
(( $# )) || fatal "usage: $0 seed | deid [asset] | run <asset> <pool>"
load_tf_outputs
aks_login
start_port_forward
osmo_admin_login

SPEC="$WORKFLOWS_DIR/compliance.yaml"
AML_SET=(aml_subscription_id="$(tf_out aml_workspace_id | cut -d/ -f3)" aml_resource_group="$RG"
         aml_workspace="$(tf_out aml_workspace_name)" aml_datastore="$(tf_out data_lake_datastore_name)")
ASSET="${ASSET:-external-robot-recordings}"
# Azure-side steps (check, deid, consume on default) run on the Azure pool; AZURE_PLATFORM=t4 uses its
# GPU nodes instead of the CPU nodes (e.g. while validation shards fill the CPU node pool)
AZ_PLAT=(platform="${AZURE_PLATFORM:-}")

case "$1" in
  seed)
    # Test-data setup only: any pool (SEED_POOL); check and deid always run on the Azure pool
    POOL="${SEED_POOL:-default}" run_workflow "$SPEC" 1800 --set-string "${AML_SET[@]}" step=seed \
      asset_name="$ASSET" version="${VERSION:-1}" residency="${RESIDENCY:-azure-westus3}" ;;
  deid)
    lang="$(tf_out deid_language_endpoint 2>/dev/null || true)"; face="$(tf_out deid_face_endpoint 2>/dev/null || true)"
    [[ -n "$lang" && -n "$face" ]] || fatal "no Azure AI services for de-identification (apply infra/terraform with deid_enabled = true)"
    POOL=default run_workflow "$SPEC" 1800 --set-string "${AML_SET[@]}" step=deid "${AZ_PLAT[@]}" \
      asset="${2:-$ASSET:1}" version="${VERSION:-}" language_endpoint="$lang" face_endpoint="$face" ;;
  run)
    asset="${2:?asset}"; target="${3:?pool}"
    info "Policy check on the Azure pool: $asset -> $target"
    if ! POOL=default run_workflow "$SPEC" 1200 --set-string "${AML_SET[@]}" step=check "${AZ_PLAT[@]}" \
        asset="$asset" target_pool="$target"; then
      warn "DENIED by the compliance policy: nothing was dispatched to pool $target (see the decision above)"
      exit 3
    fi
    run_id="cmp-$(date -u +%Y%m%d-%H%M%S)"
    info "Allowed. Submitting the consuming job to pool $target (run $run_id)"
    plat=(); [[ "$target" == default ]] && plat=("${AZ_PLAT[@]}")
    POOL="$target" run_workflow "$SPEC" 1800 --set-string "${AML_SET[@]}" step=consume "${plat[@]}" \
      asset="$asset" target_pool="$target" run_id="$run_id"
    ok "Results and manifest: data lake robotics-data/compliance-runs/$run_id/$target/" ;;
  *) fatal "unknown step: $1" ;;
esac
