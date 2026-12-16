terraform {
  required_version = ">= 1.6"
  required_providers {
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = "~> 2.38"
    }
  }
}

variable "kubeconfig" {
  type        = string
  description = "Path to the local kind kubeconfig."
}

provider "kubernetes" {
  config_path    = pathexpand(var.kubeconfig)
  config_context = "kind-ops-copilot"
}

resource "kubernetes_namespace_v1" "copilot" {
  metadata {
    name = "ops-copilot"
  }
}

resource "kubernetes_config_map_v1" "copilot" {
  metadata {
    name      = "ops-copilot-config"
    namespace = kubernetes_namespace_v1.copilot.metadata[0].name
  }
  data = {
    PGHOST                 = "db"
    PGDATABASE             = "ops_copilot"
    REDIS_URL              = "redis://cache:6379/0"
    USE_LOCAL_MODEL        = "0"
    REQUIRE_HEADCOUNT_AUTH = "1"
    TRACE_CONSOLE          = "1"
  }
}
