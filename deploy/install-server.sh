#!/usr/bin/env bash
set -euo pipefail

REVISION="${1:?revision is required}"
SOURCE_ARCHIVE="/tmp/minutestrace-source-${REVISION}.tar.gz"
WEB_ARCHIVE="/tmp/minutestrace-web-${REVISION}.tar.gz"
APP_ROOT="/opt/minutestrace"
RELEASE_DIR="${APP_ROOT}/releases/${REVISION}"
WEB_RELEASE_DIR="${APP_ROOT}/web-releases/${REVISION}"
# The public entry point of this deployment.  Signed asset URLs are built
# from it (the worker hands them to the model and speech providers), so it
# has to point at the host that actually serves the app.  Overridable for a
# different deployment; the previous default pointed at a retired server,
# which made every provider fetch fail on the current host.
PUBLIC_BASE_URL="${MINUTESTRACE_PUBLIC_BASE_URL:-http://182.92.240.104/minutestrace/api}"

test -f "${SOURCE_ARCHIVE}"
test -f "${WEB_ARCHIVE}"
install -d -m 0755 "${RELEASE_DIR}" "${WEB_RELEASE_DIR}/minutestrace" "${APP_ROOT}/data/uploads"
tar -xzf "${SOURCE_ARCHIVE}" -C "${RELEASE_DIR}"
tar -xzf "${WEB_ARCHIVE}" -C "${WEB_RELEASE_DIR}/minutestrace"

if [ ! -x "${APP_ROOT}/venv/bin/python" ]; then
  /opt/py312/bin/python3.12 -m venv "${APP_ROOT}/venv"
fi
"${APP_ROOT}/venv/bin/python" -m pip install --disable-pip-version-check -r "${RELEASE_DIR}/backend/requirements.txt"

if [ ! -f "${APP_ROOT}/minutestrace.env" ]; then
  DB_PASSWORD="$(openssl rand -hex 24)"
  JWT_SECRET="$(openssl rand -hex 32)"
  mysql --protocol=socket <<SQL
CREATE DATABASE IF NOT EXISTS minutestrace CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS 'minutestrace'@'127.0.0.1' IDENTIFIED BY '${DB_PASSWORD}';
ALTER USER 'minutestrace'@'127.0.0.1' IDENTIFIED BY '${DB_PASSWORD}';
GRANT ALL PRIVILEGES ON minutestrace.* TO 'minutestrace'@'127.0.0.1';
FLUSH PRIVILEGES;
SQL
  LLM_KEY=""
  if [ -r /opt/hospital-v2/hospital-v2.env ]; then
    LLM_KEY="$(sed -n 's/^LLM_API_KEY=//p' /opt/hospital-v2/hospital-v2.env | head -n 1)"
  fi
  umask 077
  {
    printf '%s\n' 'MINUTESTRACE_ENVIRONMENT=production'
    printf 'MINUTESTRACE_DATABASE_URL=mysql+pymysql://minutestrace:%s@127.0.0.1:3306/minutestrace?charset=utf8mb4\n' "${DB_PASSWORD}"
    printf 'MINUTESTRACE_JWT_SECRET=%s\n' "${JWT_SECRET}"
    printf '%s\n' 'MINUTESTRACE_STORAGE_DIR=/opt/minutestrace/data/uploads'
    printf 'MINUTESTRACE_PUBLIC_BASE_URL=%s\n' "${PUBLIC_BASE_URL}"
    printf 'MINUTESTRACE_LLM_API_KEY=%s\n' "${LLM_KEY}"
    printf '%s\n' 'MINUTESTRACE_LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1'
    printf '%s\n' 'MINUTESTRACE_LLM_MODEL=qwen-plus'
    printf '%s\n' 'MINUTESTRACE_ASR_BASE_URL=https://dashscope.aliyuncs.com/api/v1'
    printf '%s\n' 'MINUTESTRACE_ASR_MODEL=paraformer-v2'
    # This host is the public portfolio demo. Keep the switch explicit so a
    # normal production deployment still rejects default demo credentials.
    # The demo member password is public by design; the administrator gets a
    # random, unpublished password that only exists in this env file (0600).
    # Retrieve/rotate it on the server, never commit or publish it.
    ADMIN_PASSWORD="$(openssl rand -hex 24)"
    printf '%s\n' 'MINUTESTRACE_PUBLIC_DEMO=true'
    printf '%s\n' 'MINUTESTRACE_DEMO_PASSWORD=demo123456'
    printf 'MINUTESTRACE_ADMIN_PASSWORD=%s\n' "${ADMIN_PASSWORD}"
    printf '%s\n' 'MINUTESTRACE_UPLOAD_LIMIT_MB=512'
    printf '%s\n' 'MINUTESTRACE_WORKER_STALE_SECONDS=180'
  } > "${APP_ROOT}/minutestrace.env"
fi

# Fail before touching the running release.  The production service is
# fail-closed: a missing administrator password, an unreachable database or
# a stale public base URL must stop the deploy instead of replacing a
# healthy version with one that refuses to boot.
bash "${RELEASE_DIR}/deploy/preflight.sh" --repair

ln -sfn "${RELEASE_DIR}" "${APP_ROOT}/current"
ln -sfn "${WEB_RELEASE_DIR}" "${APP_ROOT}/web"
chown -R www-data:www-data "${APP_ROOT}/data"
chmod 0600 "${APP_ROOT}/minutestrace.env"

install -m 0644 "${RELEASE_DIR}/deploy/minutestrace-api.service" /etc/systemd/system/minutestrace-api.service
install -m 0644 "${RELEASE_DIR}/deploy/minutestrace-worker.service" /etc/systemd/system/minutestrace-worker.service
install -m 0644 "${RELEASE_DIR}/deploy/minutestrace-locations.conf" /etc/nginx/minutestrace-locations.conf

STAMP="$(date +%Y%m%d-%H%M%S)"
BACKUP_DIR="/etc/nginx/backups/${STAMP}"
install -d -m 0700 "${BACKUP_DIR}"
for site in /etc/nginx/sites-enabled/crossborder /etc/nginx/sites-enabled/domain-https /etc/nginx/sites-enabled/ip-root; do
  if ! grep -q 'minutestrace-locations.conf' "${site}"; then
    cp -a "${site}" "${BACKUP_DIR}/$(basename "${site}")"
    sed -i '/include \/etc\/nginx\/hospital-v2-locations.conf;/a\    include /etc/nginx/minutestrace-locations.conf;' "${site}"
  fi
done

nginx -t
systemctl daemon-reload
systemctl enable --now minutestrace-api.service minutestrace-worker.service
systemctl restart minutestrace-api.service minutestrace-worker.service
systemctl reload nginx

# Readiness gates on DB + a fresh worker heartbeat, not just a live API
# process: a dead worker must fail the deploy (and trigger rollback).
for attempt in $(seq 1 60); do
  if curl -fsS http://127.0.0.1:18119/health/ready >/dev/null; then
    exit 0
  fi
  sleep 1
done
systemctl --no-pager --full status minutestrace-api.service minutestrace-worker.service
exit 1
