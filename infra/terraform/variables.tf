variable "aws_region" {
  description = "AWS region for all resources"
  type        = string
  default     = "eu-north-1"
}

variable "project_name" {
  description = "Project name, used as prefix for resource names"
  type        = string
  default     = "kube-news"
}

variable "github_org" {
  description = "GitHub org/user for OIDC trust policy"
  type        = string
  default     = ""
}

variable "github_repo" {
  description = "GitHub repo name for OIDC trust policy"
  type        = string
  default     = "kube-news"
}

# EC2 / Prefect worker
variable "prefect_api_url" {
  description = "Prefect Cloud API URL"
  type        = string
  sensitive   = true
}

variable "prefect_api_key" {
  description = "Prefect Cloud API key"
  type        = string
  sensitive   = true
}

variable "github_token" {
  description = "GitHub PAT for higher API rate limits"
  type        = string
  sensitive   = true
}

# Phase 2 — Processing
variable "hf_api_token" {
  description = "HuggingFace API token for zero-shot classification"
  type        = string
  sensitive   = true
  default     = ""
}

variable "qdrant_url" {
  description = "Qdrant Cloud cluster URL"
  type        = string
  sensitive   = true
  default     = ""
}

variable "qdrant_api_key" {
  description = "Qdrant Cloud API key"
  type        = string
  sensitive   = true
  default     = ""
}

# MLflow tracking (Databricks Free Edition, or any MLflow server)
variable "mlflow_tracking_uri" {
  description = "MLflow tracking URI (\"databricks\" or a server URL)"
  type        = string
  sensitive   = true
  default     = ""
}

variable "mlflow_tracking_username" {
  description = "MLflow server username (unused with Databricks)"
  type        = string
  sensitive   = true
  default     = ""
}

variable "mlflow_tracking_password" {
  description = "MLflow server password/token (unused with Databricks)"
  type        = string
  sensitive   = true
  default     = ""
}

variable "mlflow_experiment_name" {
  description = "MLflow experiment name (Databricks: /Users/<email>/kube-news-classifier)"
  type        = string
  default     = "kube-news-classifier"
}

variable "databricks_host" {
  description = "Databricks workspace URL"
  type        = string
  sensitive   = true
  default     = ""
}

variable "databricks_token" {
  description = "Databricks personal access token"
  type        = string
  sensitive   = true
  default     = ""
}
