#!/bin/sh
# Container entrypoint.
# 1. Fly volumes mount root-owned at /data. When started as root, fix ownership and
#    re-exec as the unprivileged `modelhub` user (setpriv ships with Debian's util-linux).
# 2. `bootstrap` is idempotent: it only trains when the registry has no loadable
#    production version. A failed training run or gate must NOT crash-loop the machine:
#    the API starts anyway and serves whatever is loadable (/readyz shows what's missing).
set -eu
if [ "$(id -u)" = "0" ]; then
  mkdir -p /data/artifacts
  chown -R modelhub:modelhub /data
  exec setpriv --reuid=modelhub --regid=modelhub --init-groups "$0" "$@"
fi
if [ "${MODELHUB_SKIP_BOOTSTRAP:-0}" != "1" ]; then
  modelhub bootstrap configs/car_price.yaml configs/school_recommender.yaml \
    || echo "bootstrap incomplete; starting API with the models that are available" >&2
fi
exec uvicorn modelhub.serving.main:app --host 0.0.0.0 --port "${PORT:-8000}" \
  --proxy-headers --forwarded-allow-ips='*' --no-access-log
