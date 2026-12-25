#!/bin/sh
# Restore test: load the newest dump into a scratch database, compare row counts of the key
# tables with the live database, then drop the scratch database. Exits non-zero on any mismatch.
#   docker compose -f docker-compose.staging.yml exec backup sh /usr/local/bin/restore-test.sh
set -eu
latest=$(ls -1t /backups/vrcrides-*.dump 2>/dev/null | head -n 1)
[ -n "$latest" ] || { echo "no backup found in /backups"; exit 1; }
scratch="vrc_restore_test"
echo "restoring $(basename "$latest") into $scratch"
psql -d postgres -qc "DROP DATABASE IF EXISTS $scratch" -c "CREATE DATABASE $scratch"
pg_restore --no-owner --no-privileges --exit-on-error -d "$scratch" "$latest"
status=0
for table in accounts_user assets_vehicle bookings_booking payments_payment marketplace_salelisting \
             messaging_message django_migrations; do
  live=$(psql -tAc "SELECT count(*) FROM $table")
  restored=$(psql -d "$scratch" -tAc "SELECT count(*) FROM $table")
  echo "$table: live=$live restored=$restored"
  # The live database may have grown since the dump, never shrunk below it; core tables are never empty.
  if [ "$restored" -gt "$live" ]; then status=1; fi
  case "$table" in accounts_user|django_migrations) [ "$restored" -gt 0 ] || status=1 ;; esac
done
last=$(psql -d "$scratch" -tAc "SELECT app || '.' || name FROM django_migrations ORDER BY id DESC LIMIT 1")
echo "latest migration in backup: $last"
psql -d postgres -qc "DROP DATABASE $scratch"
[ "$status" -eq 0 ] && echo "RESTORE TEST PASSED" || echo "RESTORE TEST FAILED"
exit "$status"
