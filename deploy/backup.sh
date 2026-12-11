#!/usr/bin/env bash
# Nightly backup of the production stack, run from the host's cron, e.g.
#   45 3 * * * INDY_BACKUP_DIR=/mnt/raid1/backups/eveindy /path/to/deploy/backup.sh
# Writes a pg_dump of the database (checked with pg_restore --list) and a copy of deploy/.env,
# whose SECRET_KEY and TOKEN_ENCRYPTION_KEY are the only way to decrypt the stored ESI tokens.
# Keeps INDY_BACKUP_KEEP_DAYS days (default 30); logs to <dir>/backup.log.
# Restore: docker compose ... exec -T db pg_restore -U eveindy -d eveindy --clean < <dump>
set -uo pipefail
umask 077

DEPLOY=$(cd "$(dirname "$0")" && pwd)
DIR=${INDY_BACKUP_DIR:-$HOME/eveindy-backups}
KEEP_DAYS=${INDY_BACKUP_KEEP_DAYS:-30}
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
compose() { docker compose -f "$DEPLOY/docker-compose.yml" "$@"; }

mkdir -p "$DIR"
log() { echo "$(date -Is) $*" >> "$DIR/backup.log"; }
out="$DIR/eveindy-$STAMP.dump"
status=0

if compose exec -T db pg_dump -U eveindy -d eveindy -Fc > "$out.tmp" 2>>"$DIR/backup.log" \
   && [ -s "$out.tmp" ] \
   && compose exec -T db pg_restore --list < "$out.tmp" > /dev/null 2>>"$DIR/backup.log"; then
    mv "$out.tmp" "$out"
    log "database OK $(du -h "$out" | cut -f1)"
else
    rm -f "$out.tmp"
    log "database FAILED"
    status=1
fi

if cp "$DEPLOY/.env" "$DIR/env-$STAMP"; then
    log "env OK"
else
    log "env FAILED"
    status=1
fi

find "$DIR" -maxdepth 1 \( -name 'eveindy-*.dump' -o -name 'env-*' \) -mtime "+$KEEP_DAYS" -delete
exit $status
