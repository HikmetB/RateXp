# The one AKS cluster that every RateXp environment runs on, each in a namespace of its own
# (ratexp-dev, ratexp-prod). It goes into the resource group of the default (prod) environment
# of infra/ and pulls the images from that environment's registry, which dev shares. The
# environments' identities and database logins stay in infra/, one Terraform workspace each;
# they find this cluster by name.
#
#   internet ──► one public IP per host ──► Traefik ──► core / app of each namespace
#
# The ingress (Traefik, cert-manager) and the public IPs are Kubernetes objects, in infra/k8s/cluster/.

# Made by infra/ (default workspace), which this root only reads: it never creates or deletes
# the group or the registry.
data "azurerm_resource_group" "this" {
  name = "rg-${var.project}"
}

data "azurerm_container_registry" "this" {
  name                = "${var.project}acr"
  resource_group_name = data.azurerm_resource_group.this.name
}

resource "azurerm_kubernetes_cluster" "this" {
  name                = "aks-${var.project}"
  resource_group_name = data.azurerm_resource_group.this.name
  location            = data.azurerm_resource_group.this.location
  dns_prefix          = var.project
  sku_tier            = "Free"

  # The pods sign in to PostgreSQL and Azure OpenAI as the user-assigned identities that
  # infra/ makes, through federated tokens of their service accounts: no secret in the pods.
  oidc_issuer_enabled       = true
  workload_identity_enabled = true

  automatic_upgrade_channel = "patch"
  node_os_upgrade_channel   = "NodeImage"

  default_node_pool {
    name            = "system"
    vm_size         = var.node_vm_size
    node_count      = var.node_count
    os_disk_size_gb = 64
    # Lets a node_vm_size change replace the nodes through a temporary pool, in place of the
    # whole cluster.
    temporary_name_for_rotation = "rotation"

    upgrade_settings {
      max_surge = "1"
    }
  }

  identity {
    type = "SystemAssigned"
  }

  network_profile {
    network_plugin      = "azure"
    network_plugin_mode = "overlay"
    load_balancer_sku   = "standard"
  }
}

# The nodes pull the images of every environment from the one registry. principal_type skips
# the Entra lookup that fails while the new kubelet identity has not reached every replica.
resource "azurerm_role_assignment" "acr_pull" {
  scope                = data.azurerm_container_registry.this.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_kubernetes_cluster.this.kubelet_identity[0].object_id
  principal_type       = "ServicePrincipal"
}
