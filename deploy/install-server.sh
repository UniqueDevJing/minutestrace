#!/usr/bin/env bash
# Install a MinutesTrace release on the production host.
#
#   bash deploy/install-server.sh <revision>
#
# The script is re-runnable and fails safe.  It lays the new release out
# beside the old one, switches the "current" pointers atomically and only
# then restarts the services.  Any failure after the switch restores the
# previous pointers, so a broken release can never replace a working one.
#
# Everything that differs between hosts is detected instead of assumed:
# the service account, the Python interpreter, the nginx layout and the
# previous directory layout.  A hard-coded value would abort the deploy
# half way through and leave a mixture of two versions behind.
set -euo pipefail

REVISION="${1:?revision is required}"
APP_ROOT="${MINUTESTRACE_APP_ROOT:-/opt/minutestrace}"
SOURCE_ARCHIVE="${MINUTESTRACE_SOURCE_ARCHIVE:-/tmp/minutestrace-source-${REVISION}.tar.gz}"
WEB_ARCHIVE="${MINUTESTRACE_WEB_ARCHIVE:-/tmp/minutestrace-web-${REVISION}.tar.gz}"
RELEASE_DIR="${APP_ROOT}/releases/${REVISION}"
WEB_RELEASE_DIR="${APP_ROOT}/web-releases/${REVISION}"
# The public entry point of this deployment.  Signed asset URLs are built
# from it (the worker hands them to the model and speech providers), so it
# has to point at the host that actually serves the app.  Overridable for a
# different deployment; the previous default pointed at a retired server,
# which made every provider fetch fail on the current host.
PUBLIC_BASE_URL="${MINUTESTRACE_PUBLIC_BASE_URL:-http://182.92.240.104/minutestrace/api}"
# The oldest Python the pinned dependencies accept (fastapi and langgraph
# both require 3.11 or newer).
MINIMUM_PYTHON="3.11"
STAMP="$(date +%Y%m%d-%H%M%S)"

log() { printf '[install] %s\n' "$*"; }
fail() { printf '[install] ERROR: %s\n' "$*" >&2; exit 1; }

# --- detection ---------------------------------------------------------------

# The account the service runs as.  The host that already runs MinutesTrace
# keeps its account: switching it silently would break the ownership of the
# upload directory and lock the service out of its own storage.
detect_service_user() {
  if [ -n "${MINUTESTRACE_SERVICE_USER:-}" ]; then
    id -u "${MINUTESTRACE_SERVICE_USER}" >/dev/null 2>&1 \
      || fail "MINUTESTRACE_SERVICE_USER=${MINUTESTRACE_SERVICE_USER} does not exist"
    printf '%s' "${MINUTESTRACE_SERVICE_USER}"
    return
  fi
  local installed="/etc/systemd/system/minutestrace-api.service"
  if [ -r "${installed}" ]; then
    local current_user
    current_user="$(sed -n 's/^User=//p' "${installed}" | head -n 1)"
    if [ -n "${current_user}" ] && id -u "${current_user}" >/dev/null 2>&1; then
      printf '%s' "${current_user}"
      return
    fi
  fi
  local candidate
  for candidate in www-data nginx apache httpd; do
    if id -u "${candidate}" >/dev/null 2>&1; then
      printf '%s' "${candidate}"
      return
    fi
  done
  fail "no service account found; set MINUTESTRACE_SERVICE_USER"
}

# An interpreter new enough for the pinned dependencies.
detect_python() {
  local candidates=("${MINUTESTRACE_PYTHON:-}" /opt/py312/bin/python3.12 python3.12 python3.11 python3)
  local candidate resolved
  for candidate in "${candidates[@]}"; do
    [ -n "${candidate}" ] || continue
    resolved="$(command -v "${candidate}" 2>/dev/null || true)"
    [ -n "${resolved}" ] || continue
    if "${resolved}" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" 2>/dev/null; then
      printf '%s' "${resolved}"
      return
    fi
  done
  fail "no Python >= ${MINIMUM_PYTHON} found; set MINUTESTRACE_PYTHON"
}

# --- layout -----------------------------------------------------------------

test -f "${SOURCE_ARCHIVE}" || fail "source archive ${SOURCE_ARCHIVE} is missing"
test -f "${WEB_ARCHIVE}" || fail "web archive ${WEB_ARCHIVE} is missing"

SERVICE_USER="$(detect_service_user)"
log "service account: ${SERVICE_USER}"
install -d -m 0755 "${RELEASE_DIR}" "${WEB_RELEASE_DIR}/minutestrace" "${APP_ROOT}/data/uploads"
tar -xzf "${SOURCE_ARCHIVE}" -C "${RELEASE_DIR}"
tar -xzf "${WEB_ARCHIVE}" -C "${WEB_RELEASE_DIR}/minutestrace"

if [ ! -x "${APP_ROOT}/venv/bin/python" ]; then
  PYTHON_BIN="$(detect_python)"
  log "creating the virtualenv with ${PYTHON_BIN} ($("${PYTHON_BIN}" -V 2>&1))"
  "${PYTHON_BIN}" -m venv "${APP_ROOT}/venv"
else
  log "reusing the virtualenv ($("${APP_ROOT}/venv/bin/python" -V 2>&1))"
fi
"${APP_ROOT}/venv/bin/python" -m pip install --disable-pip-version-check --quiet \
  --upgrade pip setuptools wheel
"${APP_ROOT}/venv/bin/python" -m pip install --disable-pip-version-check \
  -r "${RELEASE_DIR}/backend/requirements.txt"

# --- environment ------------------------------------------------------------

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
  # The provider key is not stored twice.  It lives with the other service
  # on this host, so it is read from there instead of being committed.
  for candidate in /etc/carenexus/app.env /opt/hospital-v2/hospital-v2.env; do
    if [ -r "${candidate}" ]; then
      LLM_KEY="$(sed -n 's/^LLM_API_KEY=//p' "${candidate}" | head -n 1)"
      [ -n "${LLM_KEY}" ] && break
    fi
  done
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

# --- switching --------------------------------------------------------------

PREVIOUS_CURRENT=""
PREVIOUS_WEB=""
SWITCHED=0

# Point a name at a target and prove that it resolves there.  "ln -sfn" on
# an existing *directory* creates the link inside it and leaves the old
# files in place, so the check is not optional.
point_at() {
  local link="$1" target="$2" backup="$3"
  if [ -e "${link}" ] && [ ! -L "${link}" ]; then
    mv "${link}" "${backup}"
    log "moved the previous ${link} to ${backup}"
  fi
  ln -sfn "${target}" "${link}"
  local resolved expected
  resolved="$(readlink -f "${link}" 2>/dev/null || true)"
  expected="$(readlink -f "${target}" 2>/dev/null || true)"
  [ "${resolved}" = "${expected}" ] || fail "${link} resolves to ${resolved}, expected ${expected}"
  log "${link} -> ${resolved}"
}

rollback() {
  local status=$?
  # The script may leave through "fail" (which exits) rather than through
  # a failing command, so the rollback is bound to EXIT as well.  Without
  # it a failed deploy leaves the host serving a broken release.
  if [ "${status}" -eq 0 ] || [ "${ROLLED_BACK:-0}" -eq 1 ]; then
    return
  fi
  ROLLED_BACK=1
  printf '[install] the deploy failed; restoring the previous release\n' >&2
  set +e
  if [ "${SWITCHED}" -eq 1 ]; then
    if [ -n "${PREVIOUS_CURRENT}" ]; then
      rm -f "${APP_ROOT}/current"
      if [ -d "${PREVIOUS_CURRENT}" ]; then
        mv "${PREVIOUS_CURRENT}" "${APP_ROOT}/current"
      else
        ln -sfn "${PREVIOUS_CURRENT}" "${APP_ROOT}/current"
      fi
    fi
    if [ -n "${PREVIOUS_WEB}" ]; then
      rm -f "${APP_ROOT}/web"
      if [ -d "${PREVIOUS_WEB}" ]; then
        mv "${PREVIOUS_WEB}" "${APP_ROOT}/web"
      else
        ln -sfn "${PREVIOUS_WEB}" "${APP_ROOT}/web"
      fi
    fi
    systemctl restart minutestrace-api.service minutestrace-worker.service >/dev/null 2>&1
    nginx -t >/dev/null 2>&1 && systemctl reload nginx >/dev/null 2>&1
    # The unit files are restored as well: a release that fails to boot
    # because of its own unit file has to give the previous one back.
    for unit in minutestrace-api minutestrace-worker; do
      if [ -f "/etc/systemd/system/${unit}.service.pre-${STAMP}" ]; then
        cp -a "/etc/systemd/system/${unit}.service.pre-${STAMP}" "/etc/systemd/system/${unit}.service"
        systemctl daemon-reload
      fi
    done
    systemctl restart minutestrace-api.service minutestrace-worker.service >/dev/null 2>&1
  fi
}
trap rollback ERR
trap 'rollback' EXIT

if [ -L "${APP_ROOT}/current" ]; then
  PREVIOUS_CURRENT="$(readlink -f "${APP_ROOT}/current")"
elif [ -e "${APP_ROOT}/current" ]; then
  PREVIOUS_CURRENT="${APP_ROOT}/current.pre-${STAMP}"
fi
if [ -L "${APP_ROOT}/web" ]; then
  PREVIOUS_WEB="$(readlink -f "${APP_ROOT}/web")"
elif [ -e "${APP_ROOT}/web" ]; then
  PREVIOUS_WEB="${APP_ROOT}/web.pre-${STAMP}"
fi

point_at "${APP_ROOT}/current" "${RELEASE_DIR}" "${APP_ROOT}/current.pre-${STAMP}"
point_at "${APP_ROOT}/web" "${WEB_RELEASE_DIR}" "${APP_ROOT}/web.pre-${STAMP}"
SWITCHED=1

chown -R "${SERVICE_USER}:${SERVICE_USER}" "${APP_ROOT}/data"
chmod 0600 "${APP_ROOT}/minutestrace.env"

# --- systemd and nginx ------------------------------------------------------

# The previous unit files are kept so a rollback can give them back.
for unit in minutestrace-api minutestrace-worker; do
  if [ -f "/etc/systemd/system/${unit}.service" ]; then
    cp -a "/etc/systemd/system/${unit}.service" "/etc/systemd/system/${unit}.service.pre-${STAMP}"
  fi
done

install -m 0644 "${RELEASE_DIR}/deploy/minutestrace-worker.service" \
  /etc/systemd/system/minutestrace-worker.service
sed -e "s/^User=.*/User=${SERVICE_USER}/" -e "s/^Group=.*/Group=${SERVICE_USER}/" \
  "${RELEASE_DIR}/deploy/minutestrace-api.service" > /etc/systemd/system/minutestrace-api.service
# The worker runs the same account as the API: a unit that names an
# account the host does not have fails with 217/USER and never starts.
sed -e "s/^User=.*/User=${SERVICE_USER}/" -e "s/^Group=.*/Group=${SERVICE_USER}/" \
  "${RELEASE_DIR}/deploy/minutestrace-worker.service" > /etc/systemd/system/minutestrace-worker.service
chmod 0644 /etc/systemd/system/minutestrace-api.service /etc/systemd/system/minutestrace-worker.service
install -m 0644 "${RELEASE_DIR}/deploy/minutestrace-locations.conf" /etc/nginx/minutestrace-locations.conf

# The location block only belongs inside a server block.  When the host
# already includes it, nothing has to be touched; when it does not, the
# include is added to a server block that exists.
if ! grep -rqs "minutestrace-locations.conf" \
      /etc/nginx/nginx.conf /etc/nginx/conf.d /etc/nginx/sites-enabled 2>/dev/null; then
  BACKUP_DIR="/etc/nginx/backups/${STAMP}"
  install -d -m 0700 "${BACKUP_DIR}"
  injected=0
  for site in /etc/nginx/sites-enabled/* /etc/nginx/conf.d/*.conf; do
    [ -f "${site}" ] || continue
    grep -q "server {" "${site}" || continue
    cp -a "${site}" "${BACKUP_DIR}/$(printf '%s' "${site}" | tr '/' '_')"
    awk 'BEGIN{done=0} {print; if (!done && /^[[:space:]]*server[[:space:]]*\{/) {print "    include /etc/nginx/minutestrace-locations.conf;"; done=1}}' \
      "${site}" > "${site}.tmp"
    mv "${site}.tmp" "${site}"
    log "injected the MinutesTrace location include into ${site}"
    injected=1
    break
  done
  [ "${injected}" -eq 1 ] || fail "no nginx server block could host the MinutesTrace location include"
else
  log "nginx already includes the MinutesTrace location file"
fi

nginx -t
systemctl daemon-reload
systemctl enable --now minutestrace-api.service minutestrace-worker.service
systemctl restart minutestrace-api.service minutestrace-worker.service
systemctl reload nginx

# Readiness gates on DB + a fresh worker heartbeat, not just a live API
# process: a dead worker must fail the deploy (and trigger rollback).
ready=0
for attempt in $(seq 1 60); do
  if curl -fsS http://127.0.0.1:18119/health/ready >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 1
done
if [ "${ready}" -ne 1 ]; then
  systemctl --no-pager --full status minutestrace-api.service minutestrace-worker.service || true
  fail "the new release did not become ready within 60 seconds"
fi

trap - ERR
trap - EXIT
log "release ${REVISION} is live and ready"
