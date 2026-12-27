output "cluster_name" {
  description = "AKS cluster name: aks_cluster_name of each environment in infra/, and `az aks get-credentials --name <this>`."
  value       = azurerm_kubernetes_cluster.this.name
}

output "resource_group" {
  description = "Resource group of the cluster: aks_resource_group of each environment in infra/."
  value       = data.azurerm_resource_group.this.name
}
