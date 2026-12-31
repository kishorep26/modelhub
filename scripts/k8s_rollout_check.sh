#!/usr/bin/env bash
# Restart every API pod while a Job inside the cluster sends steady prediction traffic
# through the Service. Exits non-zero if a single request fails.
#
#   IMAGE=modelhub-api:ci scripts/k8s_rollout_check.sh
#
# Needs a release installed with a "loadtest" predict key and rate limits raised out of
# the way (see deploy/helm/modelhub/ci/demo-values.yaml and `make k8s-up`).
set -euo pipefail

NAMESPACE=${NAMESPACE:-modelhub}
FULLNAME=${FULLNAME:-mh-modelhub}      # <release>-modelhub, or the chart's fullnameOverride
SECRET=${SECRET:-$FULLNAME}
IMAGE=${IMAGE:?set IMAGE to the ModelHub image the cluster can run}
RATE=${RATE:-30}
DURATION=${DURATION:-75}
RESTART_AFTER=${RESTART_AFTER:-15}
KEY_NAME=${KEY_NAME:-loadtest}
here=$(cd "$(dirname "$0")" && pwd)
k() { kubectl -n "$NAMESPACE" "$@"; }

k create configmap mh-loadgen --from-file=loadgen.py="$here/loadgen.py" \
  --dry-run=client -o yaml | k apply -f - >/dev/null
k delete job mh-loadgen --ignore-not-found --wait=true >/dev/null

k apply -f - >/dev/null <<YAML
apiVersion: batch/v1
kind: Job
metadata:
  name: mh-loadgen
spec:
  backoffLimit: 0
  ttlSecondsAfterFinished: 600
  template:
    spec:
      restartPolicy: Never
      automountServiceAccountToken: false
      securityContext:
        runAsNonRoot: true
        runAsUser: 10001
        seccompProfile: { type: RuntimeDefault }
      containers:
        - name: loadgen
          image: ${IMAGE}
          imagePullPolicy: IfNotPresent
          command: ["python", "/scripts/loadgen.py"]
          env:
            - { name: TARGET, value: "http://${FULLNAME}-api" }
            - { name: RATE, value: "${RATE}" }
            - { name: DURATION, value: "${DURATION}" }
            - { name: KEY_NAME, value: "${KEY_NAME}" }
            - name: BOOTSTRAP_KEYS
              valueFrom:
                secretKeyRef: { name: ${SECRET}, key: bootstrap-api-keys }
          securityContext:
            allowPrivilegeEscalation: false
            readOnlyRootFilesystem: true
            capabilities: { drop: ["ALL"] }
          volumeMounts:
            - { name: scripts, mountPath: /scripts, readOnly: true }
      volumes:
        - name: scripts
          configMap: { name: mh-loadgen }
YAML

k wait --for=condition=ready pod -l job-name=mh-loadgen --timeout=120s >/dev/null
echo "load: ${RATE} requests/s for ${DURATION}s; restarting every API pod after ${RESTART_AFTER}s"
sleep "$RESTART_AFTER"
k rollout restart "deployment/${FULLNAME}-api" >/dev/null
k rollout status "deployment/${FULLNAME}-api" --timeout=300s
k wait --for=condition=complete job/mh-loadgen --timeout="$((DURATION + 120))s" >/dev/null \
  || { echo "load generator did not finish"; k logs job/mh-loadgen --tail=20 || true; exit 1; }

result=$(k logs job/mh-loadgen | tail -n 1)
echo "$result"
python3 - "$result" <<'PY'
import json, sys
r = json.loads(sys.argv[1])
if r["failed"] or r["ok"] != r["requests"]:
    sys.exit(f"FAILED: {r['failed']} of {r['requests']} requests failed during the rollout: {r['outcomes']}")
print(f"OK: {r['ok']} of {r['requests']} requests succeeded during a full rollout "
      f"(p50 {r['latency_ms']['p50']} ms, p99 {r['latency_ms']['p99']} ms)")
PY
