#!/usr/bin/env bash
# MinutesTrace backup: MySQL dump + uploaded assets, with retention.
# Usage (on the server, before every deploy and from cron):
#   MINUTESTRACE_ENV_FILE=/opt/minutestrace/minutestrace.env \
#   MINUTESTRACE_BACKUP_DIR=/opt/minutestrace/backups \
#   bash deploy/backup.sh
# Restore: gunzip < db-*.sql.gz | mysql minutestrace ; tar -xzf uploads-*.tar.gz -C /opt/minutestrace/data
set -euo pipefail

ENV_FILE="${MINUTESTRACE_ENV_FILE:-/opt/minutestrace/minutestrace.env}"
BACKUP_DIR="${MINUTESTRACE_BACKUP_DIR:-/opt/minutestrace/backups}"
UPLOAD_DIR="${MINUTESTRACE_UPLOAD_DIR:-/opt/minutestrace/data/uploads}"
RETENTION_DAYS="${MINUTESTRACE_BACKUP_RETENTION_DAYS:-14}"
STAMP="$(date +%Y%m%d-%H%M%S)"

install -d -m 0700 "${BACKUP_DIR}"

# Parse the SQLAlchemy URL from the env file without printing credentials.
DATABASE_URL="$(sed -n 's/^MINUTESTRACE_DATABASE_URL=//p' "${ENV_FILE}" | tail -n 1)"
if [[ -z "${DATABASE_URL}" ]]; then
  echo "MINUTESTRACE_DATABASE_URL not found in ${ENV_FILE}" >&2
  exit 1
fi
read -r DB_USER DB_PASSWORD DB_HOST DB_PORT DB_NAME <<EOF
$(python3 - "${DATABASE_URL}" <<'PY'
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
)
EOF

MYSQL_PWD="${DB_PASSWORD}" mysqldump \
  --host="${DB_HOST}" --port="${DB_PORT}" --user="${DB_USER}" \
  --single-transaction --routines --triggers --no-tablespaces "${DB_NAME}" \
  | gzip > "${BACKUP_DIR}/db-${STAMP}.sql.gz"

if [[ -d "${UPLOAD_DIR}" ]]; then
  tar -czf "${BACKUP_DIR}/uploads-${STAMP}.tar.gz" -C "$(dirname "${UPLOAD_DIR}")" "$(basename "${UPLOAD_DIR}")"
fi

chmod 0600 "${BACKUP_DIR}/db-${STAMP}.sql.gz" "${BACKUP_DIR}/uploads-${STAMP}.tar.gz" 2>/dev/null || true
find "${BACKUP_DIR}" -name 'db-*.sql.gz' -mtime "+${RETENTION_DAYS}" -delete
find "${BACKUP_DIR}" -name 'uploads-*.tar.gz' -mtime "+${RETENTION_DAYS}" -delete
echo "backup complete: ${BACKUP_DIR}/db-${STAMP}.sql.gz"
