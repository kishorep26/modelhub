# ModelHub on Kubernetes: a namespace with a Pod Security Standard, generated secrets
# kept out of the chart's values, and the Helm release.

locals {
  # With demo dependencies the module owns the credentials; otherwise they are inputs.
  s3_access_key = var.demo_dependencies ? random_password.s3_access_key.result : var.s3_access_key
  s3_secret_key = var.demo_dependencies ? random_password.s3_secret_key.result : var.s3_secret_key
  database_url = var.demo_dependencies ? format(
    "postgresql://modelhub:%s@%s-postgres:5432/modelhub",
    urlencode(random_password.postgres.result), var.release_name
  ) : var.database_url

  api_keys = join(",", [
    "web:${random_password.api_key["web"].result}:predict",
    "ops:${random_password.api_key["ops"].result}:admin",
  ])

  secret_data = merge(
    {
      "database-url"       = local.database_url
      "key-pepper"         = random_password.key_pepper.result
      "bootstrap-api-keys" = local.api_keys
      "metrics-token"      = random_password.metrics_token.result
    },
    var.demo_dependencies ? { "postgres-password" = random_password.postgres.result } : {},
    local.s3_access_key != "" ? {
      "s3-access-key" = local.s3_access_key
      "s3-secret-key" = local.s3_secret_key
    } : {},
  )
}

resource "random_password" "key_pepper" {
  length  = 48
  special = false
}

resource "random_password" "metrics_token" {
  length  = 40
  special = false
}

resource "random_password" "api_key" {
  for_each = toset(["web", "ops"])
  length   = 40
  special  = false
}

resource "random_password" "postgres" {
  length  = 32
  special = false
}

resource "random_password" "s3_access_key" {
  length  = 20
  special = false
}

resource "random_password" "s3_secret_key" {
  length  = 40
  special = false
}

resource "kubernetes_namespace_v1" "this" {
  metadata {
    name = var.namespace
    labels = {
      "app.kubernetes.io/managed-by"               = "terraform"
      "pod-security.kubernetes.io/enforce"         = var.pod_security_level
      "pod-security.kubernetes.io/enforce-version" = "latest"
    }
  }
}

# The chart reads every secret from this object (existingSecret), so no secret value
# ever appears in Helm values or in the release history stored in the cluster.
resource "kubernetes_secret_v1" "modelhub" {
  metadata {
    name      = "${var.release_name}-secrets"
    namespace = kubernetes_namespace_v1.this.metadata[0].name
  }
  type = "Opaque"
  data = local.secret_data

  lifecycle {
    precondition {
      condition     = local.database_url != ""
      error_message = "Set database_url when demo_dependencies is false."
    }
  }
}

resource "helm_release" "modelhub" {
  name      = var.release_name
  namespace = kubernetes_namespace_v1.this.metadata[0].name
  chart     = "${path.module}/../helm/modelhub"

  # Fail the apply (and roll the release back) unless the pods become Ready.
  wait            = true
  atomic          = true
  cleanup_on_fail = true
  timeout         = 600

  values = compact([
    yamlencode({
      fullnameOverride = var.release_name
      existingSecret   = kubernetes_secret_v1.modelhub.metadata[0].name
      image = {
        repository = var.image_repository
        tag        = var.image_tag
      }
      autoscaling = {
        minReplicas = var.min_replicas
        maxReplicas = var.max_replicas
      }
      serviceAccount = {
        annotations = var.service_account_annotations
      }
      s3 = {
        bucket      = var.s3_bucket
        endpointUrl = var.s3_endpoint_url
        pathStyle   = var.s3_endpoint_url != ""
      }
      postgres    = { enabled = var.demo_dependencies }
      objectStore = { enabled = var.demo_dependencies }
      # A change to any secret value rolls the pods (they read secrets as env vars).
      podAnnotations = {
        "checksum/secrets" = sha256(jsonencode(local.secret_data))
      }
    }),
    var.extra_values,
  ])
}
