################################################################################
# ML engineers: the Azure ML data-plane roles they need to work from their own machines
# (amlx / az ml / SDK / studio): submit jobs and use dev containers, upload code and read job
# outputs in the workspace storage (identity access, no keys), read and write the robotics data lake,
# and push custom environment images to the workspace container registry.
################################################################################

locals {
  ml_user_roles = merge([
    for k, oid in var.ml_users : merge(
      {
        "${k}-mlw" = { scope = azurerm_machine_learning_workspace.main.id, role = "AzureML Data Scientist", principal = oid }
        "${k}-st"  = { scope = azapi_resource.storage_aml.id, role = "Storage Blob Data Contributor", principal = oid }
        "${k}-dl"  = { scope = azapi_resource.storage_data.id, role = "Storage Blob Data Contributor", principal = oid }
      },
      var.acr_enabled ? { "${k}-acr" = { scope = azurerm_container_registry.main[0].id, role = "AcrPush", principal = oid } } : {}
    )
  ]...)
}

resource "azurerm_role_assignment" "ml_users" {
  for_each = local.ml_user_roles

  scope                = each.value.scope
  role_definition_name = each.value.role
  principal_id         = each.value.principal
  principal_type       = "User"
}
