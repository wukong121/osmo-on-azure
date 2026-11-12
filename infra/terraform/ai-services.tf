################################################################################
# Azure AI 服务：数据脱敏（合规感知调度）
#
# - Language（TextAnalytics）：文本 / 结构化字段中的个人信息识别、遮盖和合成替换
# - Face：人脸检测（仅检测，不做识别，无需 Limited Access 申请），用于图像遮盖
# - 关闭公网访问和本地密钥（disableLocalAuth），仅通过私有终结点 + Entra ID 访问
# - OSMO 工作负载身份（id-osmo）：Cognitive Services User，由 Azure 资源池上的脱敏任务调用
#   （deploy/workflows/data-deid.yaml）；外部资源池不需要访问这些服务
################################################################################

locals {
  deid_services = var.deid_enabled ? {
    language = { kind = "TextAnalytics", sku = "S", name = local.names.ai_language, pep = local.names.pep_ai_language, nic = local.names.nic_pep_ai_lang }
    face     = { kind = "Face", sku = "S0", name = local.names.ai_face, pep = local.names.pep_ai_face, nic = local.names.nic_pep_ai_face }
  } : {}
}

resource "azurerm_cognitive_account" "deid" {
  for_each = local.deid_services

  name                          = each.value.name
  location                      = azurerm_resource_group.main.location
  resource_group_name           = azurerm_resource_group.main.name
  kind                          = each.value.kind
  sku_name                      = each.value.sku # TextAnalytics: F0 / S; Face: F0 / S0
  custom_subdomain_name         = each.value.name
  public_network_access_enabled = false
  local_auth_enabled            = false
  tags                          = local.tags

  network_acls {
    default_action = "Deny"
  }
}

resource "azurerm_private_endpoint" "deid" {
  for_each = local.deid_services

  name                          = each.value.pep
  location                      = azurerm_resource_group.main.location
  resource_group_name           = azurerm_resource_group.main.name
  subnet_id                     = azurerm_subnet.private_endpoints.id
  custom_network_interface_name = each.value.nic
  tags                          = local.tags

  private_service_connection {
    name                           = each.value.pep
    private_connection_resource_id = azurerm_cognitive_account.deid[each.key].id
    subresource_names              = ["account"]
    is_manual_connection           = false
  }

  private_dns_zone_group {
    name                 = "default"
    private_dns_zone_ids = [azurerm_private_dns_zone.main["cognitive"].id]
  }
}

resource "azurerm_role_assignment" "osmo_deid" {
  for_each = local.deid_services

  scope                = azurerm_cognitive_account.deid[each.key].id
  role_definition_name = "Cognitive Services User"
  principal_id         = azurerm_user_assigned_identity.osmo.principal_id
  principal_type       = "ServicePrincipal"
}
