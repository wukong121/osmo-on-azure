################################################################################
# Azure ML GPU 计算：AKS + flex node（方案 B，可选，aml_compute_enabled）
#
# 已有的 GPU 虚拟机（可在其他订阅、其他区域）以 AKS flex node（公开预览）加入一个专用 AKS，
# 再由 Azure ML 扩展挂载为 Kubernetes 计算。不需要 k3s，也不需要 Azure Arc。
#
# - 集群不带内置网络插件（network_plugin = "none"）：AKS 托管的 CNI 不覆盖 flex node，
#   Pod 网络由 Unbounded-Net 提供（deploy/scripts/11-azureml-compute.sh network）
# - 本地账号保持开启：Azure ML 扩展不支持禁用本地账号的 AKS
# - AKS 必须与 Azure ML 工作区在同一订阅；GPU 虚拟机所在 VNet 通过 peered_vnets 与 PoC VNet
#   对等互联并链接私有 DNS 区域（peering.tf），flex node 与 AKS 节点之间走三层私网
# - flex 节点池（FlexNodes）为预览 API，用 azapi 管理；集群内组件（Unbounded-Net、GPU Operator、
#   Azure ML 扩展、实例类型）和主机引导由 deploy/scripts/11-azureml-compute.sh 完成
#
# 前置：订阅注册预览功能 Microsoft.ContainerService/AKSFlexNodePreview 和 PutMachinePreview
################################################################################

resource "azurerm_resource_group" "aml_compute" {
  count    = var.aml_compute_enabled ? 1 : 0
  name     = local.names.rg_aml_compute
  location = var.location
  tags     = local.tags

  lifecycle {
    ignore_changes = [tags]
  }
}

resource "azurerm_network_security_group" "aml_compute" {
  count               = var.aml_compute_enabled ? 1 : 0
  name                = local.names.nsg_aml_compute
  location            = var.location
  resource_group_name = azurerm_resource_group.aml_compute[0].name
  tags                = local.tags

  lifecycle {
    ignore_changes = [tags]
  }
}

# AKS 节点子网（PoC VNet 内），出网走 PoC 的 NAT Gateway
resource "azurerm_subnet" "aml_compute" {
  count                = var.aml_compute_enabled ? 1 : 0
  name                 = local.names.snet_aml_compute
  resource_group_name  = azurerm_resource_group.main.name
  virtual_network_name = azurerm_virtual_network.main.name
  address_prefixes     = [var.aml_compute.subnet_cidr]
}

resource "azurerm_subnet_nat_gateway_association" "aml_compute" {
  count          = var.aml_compute_enabled ? 1 : 0
  subnet_id      = azurerm_subnet.aml_compute[0].id
  nat_gateway_id = azurerm_nat_gateway.main.id
}

resource "azurerm_subnet_network_security_group_association" "aml_compute" {
  count                     = var.aml_compute_enabled ? 1 : 0
  subnet_id                 = azurerm_subnet.aml_compute[0].id
  network_security_group_id = azurerm_network_security_group.aml_compute[0].id
}

resource "azurerm_kubernetes_cluster" "aml_compute" {
  count               = var.aml_compute_enabled ? 1 : 0
  name                = local.names.aks_aml_compute
  location            = var.location
  resource_group_name = azurerm_resource_group.aml_compute[0].name
  dns_prefix          = var.aml_compute.dns_prefix
  node_resource_group = local.names.aks_aml_compute_node_rg
  kubernetes_version  = var.aml_compute.kubernetes_version
  sku_tier            = "Free"

  # Azure ML 扩展的要求
  local_account_disabled = false
  oidc_issuer_enabled    = true

  identity {
    type = "SystemAssigned"
  }

  default_node_pool {
    name           = "systempool"
    vm_size        = var.aml_compute.system_vm_size
    node_count     = 1
    vnet_subnet_id = azurerm_subnet.aml_compute[0].id
    max_pods       = 250

    upgrade_settings {
      max_surge = "10%"
    }
  }

  node_provisioning_profile {
    mode = "Manual"
  }

  network_profile {
    network_plugin = "none"
    pod_cidr       = var.aml_compute.pod_cidr
    service_cidr   = var.aml_compute.service_cidr
    dns_service_ip = var.aml_compute.dns_service_ip
    outbound_type  = "userAssignedNATGateway"
  }

  tags = local.tags

  lifecycle {
    ignore_changes = [tags, default_node_pool[0].upgrade_settings, node_provisioning_profile]
  }

  depends_on = [
    azurerm_subnet_nat_gateway_association.aml_compute,
    azurerm_subnet_network_security_group_association.aml_compute,
  ]
}

# 集群的系统分配身份需要节点子网的 Network Contributor（az aks create 默认授予的范围）
resource "azurerm_role_assignment" "aml_compute_network" {
  count                = var.aml_compute_enabled ? 1 : 0
  scope                = azurerm_subnet.aml_compute[0].id
  role_definition_name = "Network Contributor"
  principal_id         = azurerm_kubernetes_cluster.aml_compute[0].identity[0].principal_id
  principal_type       = "ServicePrincipal"
}

# flex 节点池：逻辑分组，不创建虚拟机；主机由 11-azureml-compute.sh join 加入
resource "azapi_resource" "aml_compute_flex_pool" {
  count     = var.aml_compute_enabled ? 1 : 0
  type      = "Microsoft.ContainerService/managedClusters/agentPools@2026-05-02-preview"
  name      = var.aml_compute.flex_pool_name
  parent_id = azurerm_kubernetes_cluster.aml_compute[0].id
  body = {
    properties = {
      type                = "FlexNodes"
      mode                = "User"
      orchestratorVersion = var.aml_compute.kubernetes_version
      maxPods             = 110
      upgradeSettings     = { maxUnavailable = "1" }
      nodeLabels          = { "osmo.flex/pool" = var.aml_compute.flex_pool_name }
    }
  }
  ignore_missing_property   = true
  schema_validation_enabled = false
}
