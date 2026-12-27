#!/bin/bash
# Runs a Ganja image as on a server whose files belong to user 99, group 100
# (Unraid's), and checks that it starts and that its files are theirs.
set -euo pipefail

image=$1
data=$(mktemp -d)/data # Left for Docker to create, which it does as root
container=$(docker run -d -e PUID=99 -e PGID=100 -v "$data:/home/ganja/.ganja" "$image")
trap 'docker logs "$container"; docker rm -f "$container" >/dev/null' EXIT

for _ in {1..60}; do
    if docker logs "$container" 2>&1 | grep -q "Connect the player host to:"; then
        docker exec "$container" curl -fsS -o /dev/null http://localhost:5555/
        [ "$(stat -c %u:%g "$data/config.ini")" = 99:100 ]
        echo "Ganja started, and its files belong to the right user."
        exit 0
    fi
    sleep 1
done
echo "Error: timed out waiting for Ganja to start."
exit 1
