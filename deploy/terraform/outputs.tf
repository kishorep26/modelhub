output "namespace" {
  description = "Namespace the release lives in."
  value       = kubernetes_namespace_v1.this.metadata[0].name
}

output "api_service" {
  description = "In-cluster address of the API."
  value       = "http://${var.release_name}-api.${kubernetes_namespace_v1.this.metadata[0].name}.svc.cluster.local"
}

output "port_forward_command" {
  description = "Reach the API from your machine."
  value       = "kubectl --context ${var.kube_context} -n ${kubernetes_namespace_v1.this.metadata[0].name} port-forward svc/${var.release_name}-api 8000:80"
}

output "predict_api_key" {
  description = "API key with the predict role (terraform output -raw predict_api_key)."
  value       = random_password.api_key["web"].result
  sensitive   = true
}

output "admin_api_key" {
  description = "API key with the admin role."
  value       = random_password.api_key["ops"].result
  sensitive   = true
}

output "metrics_token" {
  description = "Bearer token for /metrics."
  value       = random_password.metrics_token.result
  sensitive   = true
}
