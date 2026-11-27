#!/bin/sh
# Container entrypoint. `bootstrap` is idempotent: it only trains when the registry has no
# verified production version (first boot, or a lost artifact volume), so restarts are fast.
set -eu
if [ "${MODELHUB_SKIP_BOOTSTRAP:-0}" != "1" ]; then
  modelhub bootstrap configs/car_price.yaml configs/school_recommender.yaml
fi
exec uvicorn modelhub.serving.main:app --host 0.0.0.0 --port "${PORT:-8000}" \
  --proxy-headers --forwarded-allow-ips='*' --no-access-log
