#!/usr/bin/env bash
# Python of the Home Assistant test image (docs/testing.md), for check.sh on a
# host without Home Assistant: repository read-only, no network, no cache.
exec docker run --rm --network none --pull never --user "$(id -u):$(id -g)" -e HOME=/tmp \
  -e PYTHONDONTWRITEBYTECODE=1 -e RUFF_NO_CACHE=true -e PYTEST_ADDOPTS="-p no:cacheprovider" \
  -v "$(git rev-parse --show-toplevel):/repo:ro" -w /repo \
  --entrypoint python "${NETVUE_HA_IMAGE:-netvue-ha-test}" "$@"
