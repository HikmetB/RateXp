variable "subscription_id" {
  description = "Azure subscription to deploy into."
  type        = string
}

variable "project" {
  description = "Short name in the cluster name (aks-ratexp) and in the names of the group and the registry that the cluster uses (rg-ratexp, ratexpacr)."
  type        = string
  default     = "ratexp"
}

variable "node_vm_size" {
  description = "VM size of the nodes. One Standard_D2as_v6 (2 vCPU, 8 GB) holds core with its Presidio models, the app, the CronJobs, the ingress and the system pods of one environment. A change rotates the nodes, the cluster stays."
  type        = string
  default     = "Standard_D2as_v6"
}

variable "node_count" {
  description = "Number of nodes. Two hold dev and prod, and the pods of a node that restarts move to the other node."
  type        = number
  default     = 2
}
