#!/bin/sh
# Dump the staging database (custom format) to /backups and keep BACKUP_KEEP_DAYS days.
# Uses the standard PG* environment variables. Optional: BACKUP_S3_URI (s3://bucket/path) with
# the aws CLI available, to keep a copy off the machine.
set -eu
stamp=$(date -u +%Y%m%dT%H%M%SZ)
file="/backups/vrcrides-$stamp.dump"
# A failed dump must not leave a half-written file that looks like a backup.
trap 'rm -f "$file.partial"' EXIT
pg_dump --format=custom --no-owner --no-privileges --file="$file.partial"
mv "$file.partial" "$file"
echo "backup ok: $(basename "$file") $(wc -c < "$file") bytes"
find /backups -name 'vrcrides-*.dump' -mtime +"${BACKUP_KEEP_DAYS:-14}" -delete
find /backups -name 'vrcrides-*.dump.partial' -mmin +60 -delete
if [ -n "${BACKUP_S3_URI:-}" ]; then
  if command -v aws >/dev/null 2>&1; then
    aws s3 cp "$file" "$BACKUP_S3_URI/$(basename "$file")" --sse AES256
  else
    echo "BACKUP_S3_URI is set but the aws CLI is missing: no off-machine copy was made" >&2
    exit 1
  fi
fi
