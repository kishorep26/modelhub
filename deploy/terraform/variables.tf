variable "kubeconfig_path" {
  description = "Path to the kubeconfig file."
  type        = string
  default     = "~/.kube/config"
}

variable "kube_context" {
  description = "kubeconfig context to deploy to. Required, so an apply never lands on whichever cluster happens to be current."
  type        = string
}

variable "namespace" {
  description = "Namespace to create and deploy into."
  type        = string
  default     = "modelhub"
}

variable "release_name" {
  description = "Helm release name; also the prefix of every resource name."
  type        = string
  default     = "modelhub"
}

variable "image_repository" {
  description = "ModelHub API image repository."
  type        = string
  default     = "modelhub-api"
}

variable "image_tag" {
  description = "ModelHub API image tag."
  type        = string
}

variable "demo_dependencies" {
  description = "Run the bundled single-pod Postgres and S3-compatible object store. Turn off and set database_url and the s3_* variables to use managed services."
  type        = bool
  default     = true
}

variable "database_url" {
  description = "Postgres URL (postgresql://user:pass@host:5432/db). Used when demo_dependencies is false."
  type        = string
  default     = ""
  sensitive   = true
}

variable "s3_bucket" {
  description = "Bucket for model artifacts."
  type        = string
  default     = "modelhub"
}

variable "s3_endpoint_url" {
  description = "S3 endpoint when demo_dependencies is false. Empty means AWS S3."
  type        = string
  default     = ""
}

variable "s3_access_key" {
  description = "S3 access key when demo_dependencies is false. Leave empty to use an IAM role bound to the service account."
  type        = string
  default     = ""
  sensitive   = true
}

variable "s3_secret_key" {
  description = "S3 secret key when demo_dependencies is false."
  type        = string
  default     = ""
  sensitive   = true
}

variable "service_account_annotations" {
  description = "Annotations for the service account, e.g. eks.amazonaws.com/role-arn."
  type        = map(string)
  default     = {}
}

variable "min_replicas" {
  description = "Minimum API replicas."
  type        = number
  default     = 2
}

variable "max_replicas" {
  description = "Maximum API replicas."
  type        = number
  default     = 5

  validation {
    condition     = var.max_replicas >= var.min_replicas
    error_message = "max_replicas must be at least min_replicas."
  }
}

variable "pod_security_level" {
  description = "Pod Security Standard enforced on the namespace."
  type        = string
  default     = "restricted"

  validation {
    condition     = contains(["restricted", "baseline", "privileged"], var.pod_security_level)
    error_message = "pod_security_level must be restricted, baseline or privileged."
  }
}

variable "extra_values" {
  description = "Extra Helm values merged over the ones this module sets (YAML string)."
  type        = string
  default     = ""
}
