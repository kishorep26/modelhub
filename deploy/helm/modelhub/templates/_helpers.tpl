{{/* Chart name, optionally overridden. */}}
{{- define "modelhub.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/* Fully qualified release name, kept under the 63-character DNS label limit. */}}
{{- define "modelhub.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{- define "modelhub.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
app.kubernetes.io/name: {{ include "modelhub.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/* Selector labels for one component (api, postgres, objectstore...). */}}
{{- define "modelhub.selectorLabels" -}}
app.kubernetes.io/name: {{ include "modelhub.name" .root }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end }}

{{- define "modelhub.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "modelhub.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{- define "modelhub.secretName" -}}
{{- default (include "modelhub.fullname" .) .Values.existingSecret }}
{{- end }}

{{- define "modelhub.image" -}}
{{- printf "%s:%s" .Values.image.repository (default .Chart.AppVersion .Values.image.tag) }}
{{- end }}

{{/* Pods that run the ModelHub image and talk to Postgres and the object store. */}}
{{- define "modelhub.clientLabel" -}}
modelhub/client: "true"
{{- end }}

{{/* Environment shared by the API, the migration init container and the jobs. */}}
{{- define "modelhub.env" -}}
envFrom:
  - configMapRef:
      name: {{ include "modelhub.fullname" . }}
env:
  - name: MODELHUB_DATABASE_URL
    valueFrom:
      secretKeyRef: { name: {{ include "modelhub.secretName" . }}, key: database-url }
  - name: MODELHUB_KEY_PEPPER
    valueFrom:
      secretKeyRef: { name: {{ include "modelhub.secretName" . }}, key: key-pepper }
  - name: MODELHUB_BOOTSTRAP_API_KEYS
    valueFrom:
      secretKeyRef: { name: {{ include "modelhub.secretName" . }}, key: bootstrap-api-keys }
  - name: MODELHUB_METRICS_TOKEN
    valueFrom:
      secretKeyRef: { name: {{ include "modelhub.secretName" . }}, key: metrics-token }
  # Optional: with an IAM role bound to the service account there are no static keys.
  - name: AWS_ACCESS_KEY_ID
    valueFrom:
      secretKeyRef: { name: {{ include "modelhub.secretName" . }}, key: s3-access-key, optional: true }
  - name: AWS_SECRET_ACCESS_KEY
    valueFrom:
      secretKeyRef: { name: {{ include "modelhub.secretName" . }}, key: s3-secret-key, optional: true }
{{- end }}

{{/* Pod-level and container-level security settings used by every ModelHub pod. */}}
{{- define "modelhub.podSecurityContext" -}}
runAsNonRoot: true
runAsUser: 10001
runAsGroup: 10001
fsGroup: 10001
seccompProfile:
  type: RuntimeDefault
{{- end }}

{{- define "modelhub.containerSecurityContext" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities:
  drop: ["ALL"]
{{- end }}

{{/* Writable scratch space: the root filesystem is read-only. */}}
{{- define "modelhub.scratchVolumes" -}}
- name: tmp
  emptyDir: {}
- name: data
  emptyDir: {}
{{- end }}

{{- define "modelhub.scratchMounts" -}}
- name: tmp
  mountPath: /tmp
- name: data
  mountPath: /data
{{- end }}

{{/* Runs before anything that needs the schema. Safe to run concurrently. */}}
{{- define "modelhub.migrateInitContainer" -}}
- name: migrate
  image: {{ include "modelhub.image" . }}
  imagePullPolicy: {{ .Values.image.pullPolicy }}
  command: ["modelhub", "db", "upgrade", "--wait", {{ .Values.migrations.waitSeconds | quote }}]
  {{- include "modelhub.env" . | nindent 2 }}
  securityContext:
    {{- include "modelhub.containerSecurityContext" . | nindent 4 }}
  volumeMounts:
    {{- include "modelhub.scratchMounts" . | nindent 4 }}
  resources:
    requests: { cpu: 50m, memory: 128Mi }
    limits: { memory: 256Mi }
{{- end }}
