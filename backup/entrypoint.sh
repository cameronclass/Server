#!/bin/sh
set -eu

# The host timer stops Stalwart before invoking /backup.sh in this container.
echo 'Backup container ready; waiting for host timer'
exec tail -f /dev/null
