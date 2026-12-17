#!/usr/bin/env bash
# MinutesTrace pre-deploy check.
#
#   bash deploy/preflight.sh              # check only; exit 1 on blockers
#   bash deploy/preflight.sh --repair     # also repair what is safe to repair
#   bash deploy/preflight.sh --backup     # also take a database backup first
#
# It runs on the server, reads the production environment file and never
# prints a credential.  The production service is fail-closed: a missing
# administrator password or a stale public base URL stops the boot instead
# of degrading quietly, so every blocker below is reported before the
# release replaces the running version.
set -euo pipefail

APP_ROOT="${MINUTESTRACE_APP_ROOT:-/opt/minutestrace}"
ENV_FILE="${MINUTESTRACE_ENV_FILE:-${APP_ROOT}/minutestrace.env}"
EXPECTED_BASE_URL="${MINUTESTRACE_PUBLIC_BASE_URL:-http://182.92.240.104/minutestrace/api}"
BACKUP_SCRIPT="${MINUTESTRACE_BACKUP_SCRIPT:-$(dirname "$0")/backup.sh}"

REPAIR=0
BACKUP=0
for argument in "$@"; do
  case "${argument}" in
    --repair) REPAIR=1 ;;
    --backup) BACKUP=1 ;;
    *) echo "unknown argument: ${argument}" >&2; exit 2 ;;
  esac
done

BLOCKERS=0
WARNINGS=0

PYTHON_BIN=""
# The virtualenv first: it is the interpreter the service actually runs
# with, and on some hosts the system "python3" is far older than the
# pinned dependencies accept.
for candidate in "${APP_ROOT}/venv/bin/python" /opt/py312/bin/python3.12 python3.12 python3.11 python3; do
  if command -v "${candidate}" >/dev/null 2>&1; then
    PYTHON_BIN="${candidate}"
    break
  fi
done

pass() { printf 'PASS  %s\n' "$1"; }
warn() { printf 'WARN  %s\n' "$1"; WARNINGS=$((WARNINGS + 1)); }
block() { printf 'FAIL  %s\n' "$1"; BLOCKERS=$((BLOCKERS + 1)); }

env_value() {
  # Print the last non-empty value of a key without sourcing the file.
  sed -n "s/^${1}=//p" "${ENV_FILE}" 2>/dev/null | tail -n 1
}

env_has_key() {
  grep -q "^${1}=" "${ENV_FILE}" 2>/dev/null
}

set_env_value() {
  # Replace the key in place, or append it when the key is absent.
  local key="$1" value="$2"
  if env_has_key "${key}"; then
    sed -i "s|^${key}=.*|${key}=${value}|" "${ENV_FILE}"
  else
    printf '%s=%s\n' "${key}" "${value}" >> "${ENV_FILE}"
  fi
}

echo "== MinutesTrace pre-deploy check =="
echo "env file : ${ENV_FILE}"
echo "app root : ${APP_ROOT}"
echo

# --- 1. environment file ---------------------------------------------------
if [ ! -f "${ENV_FILE}" ]; then
  block "environment file ${ENV_FILE} does not exist; the installer creates it on first deploy"
else
  pass "environment file present"
  chmod 0600 "${ENV_FILE}" 2>/dev/null || true

  for key in MINUTESTRACE_ENVIRONMENT MINUTESTRACE_DATABASE_URL MINUTESTRACE_JWT_SECRET \
             MINUTESTRACE_STORAGE_DIR MINUTESTRACE_LLM_BASE_URL MINUTESTRACE_LLM_MODEL \
             MINUTESTRACE_ASR_BASE_URL MINUTESTRACE_ASR_MODEL; do
    if [ -z "$(env_value "${key}")" ]; then
      block "${key} is missing or empty"
    fi
  done

  JWT_SECRET="$(env_value MINUTESTRACE_JWT_SECRET)"
  if [ "${#JWT_SECRET}" -lt 32 ] || [[ "${JWT_SECRET}" == dev-only* ]] || [[ "${JWT_SECRET}" == replace-with* ]]; then
    block "MINUTESTRACE_JWT_SECRET must be a random value of at least 32 characters"
  else
    pass "JWT secret is strong enough"
  fi

  PUBLIC_DEMO="$(env_value MINUTESTRACE_PUBLIC_DEMO)"
  DEMO_PASSWORD="$(env_value MINUTESTRACE_DEMO_PASSWORD)"
  ADMIN_PASSWORD="$(env_value MINUTESTRACE_ADMIN_PASSWORD)"

  if [ "${#ADMIN_PASSWORD}" -lt 16 ] || [ "${ADMIN_PASSWORD}" = "${DEMO_PASSWORD}" ] \
     || [[ "${ADMIN_PASSWORD}" == replace-with* ]] || [[ "${ADMIN_PASSWORD}" == demo* ]]; then
    if [ "${REPAIR}" -eq 1 ]; then
      set_env_value MINUTESTRACE_ADMIN_PASSWORD "$(openssl rand -hex 24)"
      echo "FIX   generated a new independent administrator password (not printed)"
    else
      block "MINUTESTRACE_ADMIN_PASSWORD must be an independent value of at least 16 characters; run with --repair to generate one"
    fi
  else
    pass "administrator password is independent and long enough"
  fi

  if [ "${PUBLIC_DEMO}" = "true" ]; then
    if [ "${#DEMO_PASSWORD}" -lt 8 ]; then
      block "MINUTESTRACE_DEMO_PASSWORD must be at least 8 characters in a public demo"
    else
      pass "public demo password present"
    fi
  else
    pass "private deployment (public demo off)"
  fi

  BASE_URL="$(env_value MINUTESTRACE_PUBLIC_BASE_URL)"
  if [ -z "${BASE_URL}" ]; then
    if [ "${REPAIR}" -eq 1 ]; then
      set_env_value MINUTESTRACE_PUBLIC_BASE_URL "${EXPECTED_BASE_URL}"
      echo "FIX   added MINUTESTRACE_PUBLIC_BASE_URL=${EXPECTED_BASE_URL}"
    else
      block "MINUTESTRACE_PUBLIC_BASE_URL is missing; signed asset URLs would point nowhere"
    fi
  elif [ "${BASE_URL}" != "${EXPECTED_BASE_URL}" ]; then
    if [ "${PUBLIC_DEMO}" = "true" ] && [ "${REPAIR}" -eq 1 ]; then
      set_env_value MINUTESTRACE_PUBLIC_BASE_URL "${EXPECTED_BASE_URL}"
      echo "FIX   MINUTESTRACE_PUBLIC_BASE_URL ${BASE_URL} -> ${EXPECTED_BASE_URL}"
    else
      warn "MINUTESTRACE_PUBLIC_BASE_URL is ${BASE_URL} but the public entry point is ${EXPECTED_BASE_URL}"
      warn "  providers fetch signed asset URLs through this address; a stale host breaks transcription"
    fi
  else
    pass "public base url matches the entry point"
  fi

  if [ "${PUBLIC_DEMO}" != "true" ] && [[ "${BASE_URL}" != https://* ]]; then
    block "a private deployment must publish MINUTESTRACE_PUBLIC_BASE_URL over https"
  fi

  LLM_KEY="$(env_value MINUTESTRACE_LLM_API_KEY)"
  if [ -z "${LLM_KEY}" ]; then
    warn "MINUTESTRACE_LLM_API_KEY is empty; model calls will fail closed"
  else
    pass "model provider key configured"
  fi
fi
echo

# --- 2. runtime prerequisites ---------------------------------------------
if [ -x "${APP_ROOT}/venv/bin/python" ]; then
  pass "python virtualenv present"
else
  warn "python virtualenv missing; the installer will create it from /opt/py312"
fi

if command -v nginx >/dev/null 2>&1; then
  pass "nginx present"
else
  block "nginx is not installed; the service cannot be published"
fi

if command -v systemctl >/dev/null 2>&1; then
  pass "systemd present"
else
  block "systemd is not available; the service cannot be managed"
fi

STORAGE_DIR="$(env_value MINUTESTRACE_STORAGE_DIR)"
if [ -n "${STORAGE_DIR}" ]; then
  if [ -d "${STORAGE_DIR}" ] && [ -w "${STORAGE_DIR}" ]; then
    pass "storage directory ${STORAGE_DIR} is writable"
  else
    block "storage directory ${STORAGE_DIR} is missing or not writable"
  fi
fi
echo

# --- 3. database ----------------------------------------------------------
if command -v mysql >/dev/null 2>&1 && [ -f "${ENV_FILE}" ]; then
  DATABASE_URL="$(env_value MINUTESTRACE_DATABASE_URL)"
  if [ -z "${DATABASE_URL}" ]; then
    block "MINUTESTRACE_DATABASE_URL is missing; the database cannot be checked"
  elif [ -z "${PYTHON_BIN}" ]; then
    warn "no python interpreter found; the database check was skipped"
  else
    DB_PARAMS="$("${PYTHON_BIN}" - "${DATABASE_URL}" <<'PY'
import sys
from urllib.parse import unquote, urlparse

url = urlparse(sys.argv[1])
print(
    unquote(url.username or ""),
    unquote(url.password or ""),
    url.hostname or "127.0.0.1",
    url.port or 3306,
    url.path.lstrip("/"),
)
PY
)"
    read -r DB_USER DB_PASSWORD DB_HOST DB_PORT DB_NAME <<EOF
${DB_PARAMS}
EOF
    if MYSQL_PWD="${DB_PASSWORD}" mysql --protocol=tcp -h "${DB_HOST}" -P "${DB_PORT}" \
         -u "${DB_USER}" -N -B -e "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='${DB_NAME}'" \
         >/dev/null 2>&1; then
      TABLE_COUNT="$(MYSQL_PWD="${DB_PASSWORD}" mysql --protocol=tcp -h "${DB_HOST}" -P "${DB_PORT}" \
        -u "${DB_USER}" -N -B -e "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='${DB_NAME}'" 2>/dev/null || echo 0)"
      pass "database ${DB_NAME} reachable (${TABLE_COUNT} tables)"
    else
      block "database ${DB_NAME} is not reachable with the credentials in ${ENV_FILE}"
    fi
  fi
else
  warn "mysql client not available; the database check was skipped"
fi
echo

# --- 4. optional backup ---------------------------------------------------
if [ "${BACKUP}" -eq 1 ]; then
  if [ -f "${BACKUP_SCRIPT}" ]; then
    echo "running backup: ${BACKUP_SCRIPT}"
    MINUTESTRACE_ENV_FILE="${ENV_FILE}" bash "${BACKUP_SCRIPT}"
    pass "backup complete"
  else
    warn "backup script ${BACKUP_SCRIPT} not found; take a dump manually before deploying"
  fi
  echo
fi

echo "== summary =="
echo "blockers : ${BLOCKERS}"
echo "warnings : ${WARNINGS}"
if [ "${BLOCKERS}" -gt 0 ]; then
  echo "result   : NOT READY TO DEPLOY"
  exit 1
fi
echo "result   : READY TO DEPLOY"
