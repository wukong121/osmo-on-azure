################################################################################
# Peered VNets: self-managed machines in other Azure VNets (any subscription in the tenant)
#
# For GPU VMs that join the Azure ML compute AKS as flex nodes (azureml-compute.tf,
# deploy/scripts/11-azureml-compute.sh): the VM's VNet is peered with the PoC VNet and linked to its
# private DNS zones, so the flex node reaches the AKS nodes (pod network) and the host pulls images and
# jobs reach the workspace storage, the data lake and the other private endpoints directly over the
# private network — the same topology as GPU VMs deployed next to Azure ML in production. No storage
# gateway is involved. Address spaces must not overlap (including the AKS pod and service ranges).
#
# The remote side of the peering lives in the other VNet's subscription and is created through
# azapi by resource ID (the deployment identity needs Network Contributor on that VNet).
################################################################################

resource "azurerm_virtual_network_peering" "peer_local" {
  for_each = var.peered_vnets

  name                         = "peer-${each.key}"
  resource_group_name          = azurerm_resource_group.main.name
  virtual_network_name         = azurerm_virtual_network.main.name
  remote_virtual_network_id    = each.value.id
  allow_virtual_network_access = true
  allow_forwarded_traffic      = false
}

resource "azapi_resource" "peer_remote" {
  for_each = var.peered_vnets

  type      = "Microsoft.Network/virtualNetworks/virtualNetworkPeerings@2024-05-01"
  name      = "peer-${local.names.vnet}"
  parent_id = each.value.id
  body = {
    properties = {
      remoteVirtualNetwork      = { id = azurerm_virtual_network.main.id }
      allowVirtualNetworkAccess = true
      allowForwardedTraffic     = false
      allowGatewayTransit       = false
      useRemoteGateways         = false
    }
  }
  depends_on = [azurerm_virtual_network_peering.peer_local]
}

# Every private DNS zone of the PoC (storage, Key Vault, AzureML, ACR, ...) resolves in the peered VNets
resource "azurerm_private_dns_zone_virtual_network_link" "peered" {
  for_each = {
    for pair in setproduct(keys(local.private_dns_zones), keys(var.peered_vnets)) :
    "${pair[0]}-${pair[1]}" => { zone = pair[0], vnet = pair[1] }
  }

  name                 = "vnetlink-${each.value.vnet}"
  private_dns_zone_id  = azurerm_private_dns_zone.main[each.value.zone].id
  virtual_network_id   = var.peered_vnets[each.value.vnet].id
  registration_enabled = false
  # Names missing from a zone (other services' storage accounts, ...) fall back to public DNS, so
  # the peered machine keeps reaching public endpoints
  # (only private link zones support it; the PostgreSQL zone is a regular private zone)
  resolution_policy = startswith(azurerm_private_dns_zone.main[each.value.zone].name, "privatelink.") ? "NxDomainRedirect" : null
  tags              = local.tags
}
