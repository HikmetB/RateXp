terraform {
  required_version = ">= 1.5"

  # Local state, like infra/: the state file stays on this machine.

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 4.0"
    }
  }
}
