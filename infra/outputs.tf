output "resource_group" {
  description = "Resource group holding this environment's resources: its own, or shared_resource_group."
  value       = local.resource_group
}

output "acr_name" {
  description = "ACR name (use with `az acr login --name <this>`)."
  value       = local.shared_acr ? var.shared_acr_name : azurerm_container_registry.this[0].name
}

output "acr_login_server" {
  description = "ACR registry hostname."
  value       = local.acr_login_server
}

output "core_image" {
  description = "Build & push this image, then restart the core web app."
  value       = "${local.acr_login_server}/core:${var.image_tag}"
}

output "app_image" {
  description = "Build & push this image, then restart the app web app."
  value       = "${local.acr_login_server}/app:${var.image_tag}"
}

output "core_name" {
  description = "core web app name (use with `az webapp stop/start`). Empty with web_apps = \"none\"."
  value       = local.any_web_apps ? azurerm_linux_web_app.core[0].name : ""
}

output "app_name" {
  description = "app web app name (use with `az webapp stop/start`). Empty with web_apps = \"none\"."
  value       = local.any_web_apps ? azurerm_linux_web_app.app[0].name : ""
}

output "core_url" {
  description = "Public URL of core - serves the hook scripts, and installed hooks post here. The web app's URL while a web app runs core or forwards to it, else the cluster's."
  value       = local.any_web_apps ? local.core_url : local.aks_core_url
}

output "app_url" {
  description = "Public URL of the dashboard: the web app's URL while the web app runs the app, else the cluster's (a forwarding web app sends browsers on there)."
  value       = local.web_apps_run_ratexp ? local.app_url : local.aks_app_url
}

output "postgres_fqdn" {
  description = "PostgreSQL server hostname."
  value       = local.pg_fqdn
}

output "core_identity_object_id" {
  description = "core web app Managed Identity object id (used to create its DB role). Empty unless web_apps = \"app\"."
  value       = local.web_apps_run_ratexp ? azurerm_linux_web_app.core[0].identity[0].principal_id : ""
}

output "app_identity_object_id" {
  description = "app web app Managed Identity object id (used to create its DB role). Empty unless web_apps = \"app\"."
  value       = local.web_apps_run_ratexp ? azurerm_linux_web_app.app[0].identity[0].principal_id : ""
}

output "retention_identity_object_id" {
  description = "retention Function App Managed Identity object id (used to create its DB role). Empty unless web_apps = \"app\"."
  value       = local.web_apps_run_ratexp ? azurerm_linux_function_app.retention[0].identity[0].principal_id : ""
}

output "grant_db_access_hint" {
  description = "Run infra/grant-db-access.sql against the DB (as the Entra admin) with these role names."
  value       = "core role: ${local.core_name} (read/write) · app role: ${local.app_name} (read-only) · retention role: ${local.retention_name} (read/delete)"
}

output "seeder_name" {
  description = "Seeder Function App name (empty when enable_seeder is false or web_apps is not \"app\"). Use with `az functionapp stop/start`."
  value       = var.enable_seeder && local.web_apps_run_ratexp ? azurerm_linux_function_app.seeder[0].name : ""
}

output "retention_name" {
  description = "Retention Function App name: the hourly delete. Use with `az functionapp stop/start`. Empty unless web_apps = \"app\"."
  value       = local.web_apps_run_ratexp ? azurerm_linux_function_app.retention[0].name : ""
}

output "retention_image" {
  description = "Build & push this image (core/Dockerfile.retention), then stop/start the retention function app."
  value       = "${local.acr_login_server}/retention:${var.image_tag}"
}

output "seeder_image" {
  description = "Build & push this image, then restart the seeder function app."
  value       = "${local.acr_login_server}/seeder:${var.image_tag}"
}

output "aoai_endpoint" {
  description = "Azure OpenAI (AI Foundry) endpoint the seeder and core's labeling call (empty when enable_seeder and enable_labeling are both false)."
  value       = local.aoai_endpoint
}

output "language_endpoint" {
  description = "Azure AI Language endpoint wired into core for PII redaction (empty unless redaction_provider = \"azure\"). Reuses the shared account in non-default environments."
  value       = var.enable_redaction ? (local.is_default_env ? azurerm_cognitive_account.language[0].endpoint : data.azurerm_cognitive_account.shared_language[0].endpoint) : ""
}

output "k8s_namespace" {
  description = "Namespace of this environment on the shared AKS cluster: `namespace` of its overlay in k8s/overlays/."
  value       = local.on_aks ? local.k8s_namespace : ""
}

output "aks_core_url" {
  description = "Public URL of core on the AKS cluster (empty when aks_cluster_name is empty)."
  value       = local.on_aks ? local.aks_core_url : ""
}

output "aks_app_url" {
  description = "Public URL of the dashboard on the AKS cluster (empty when aks_cluster_name is empty)."
  value       = local.on_aks ? local.aks_app_url : ""
}

output "aks_identity_object_ids" {
  description = "Object id of each pod identity, by its name, which is also its database role: run infra/grant-db-access.sql with the -aks-core, -aks-app and -aks-retention ones."
  value       = { for id in azurerm_user_assigned_identity.aks : id.name => id.principal_id }
}

output "k8s_infra_env" {
  description = "The infra.env of this environment's overlay in k8s/overlays/: the pods' identities, database URLs, public URLs and endpoints. Empty when aks_cluster_name is empty."
  value       = local.on_aks ? join("", [for key, value in local.k8s_infra_env : "${key}=${value}\n"]) : ""
}

output "k8s_secrets_env" {
  description = "The secrets.env of this environment's overlay in k8s/overlays/: the tokens of the destinations."
  value       = local.on_aks ? join("", [for key, value in local.k8s_secrets_env : "${key}=${value}\n"]) : ""
  sensitive   = true
}

output "forwarder_outbound_ips" {
  description = "The addresses that the forwarders (web_apps = \"forward\") may call the cluster from: the trusted IPs of Traefik's forwarded headers, so that core sees each caller's IP. Comma-separated; empty unless web_apps = \"forward\"."
  value       = local.web_apps_forward ? join(",", azurerm_linux_web_app.core[0].possible_outbound_ip_address_list) : ""
}
