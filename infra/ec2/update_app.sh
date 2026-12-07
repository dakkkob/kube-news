#!/bin/bash
# Pull the latest code before the Prefect worker starts (ExecStartPre of prefect-worker.service).
#
# The instance boots on schedule, so merges to main deploy on the next run. Dependencies are
# reinstalled only when pyproject.toml changed. Failures are logged but never block the worker
# (the unit uses "ExecStartPre=-", and this script exits 0 on a failed pull).
#
# Wrapped in a function so bash parses the whole script before `git pull` can rewrite it.
main() {
  set -uo pipefail
  local app_dir="${APP_DIR:-/home/kubenews/app}"
  cd "$app_dir" || return 0

  local before after
  before=$(git rev-parse HEAD)
  if ! git pull --ff-only --quiet; then
    echo "update_app: git pull failed, starting with $(git rev-parse --short HEAD)"
    return 0
  fi
  after=$(git rev-parse HEAD)

  if [ "$before" = "$after" ]; then
    echo "update_app: already up to date ($(git rev-parse --short HEAD))"
    return 0
  fi
  echo "update_app: updated $(git rev-parse --short "$before") -> $(git rev-parse --short "$after")"

  if ! git diff --quiet "$before" "$after" -- pyproject.toml; then
    echo "update_app: pyproject.toml changed, reinstalling dependencies"
    "$app_dir/.venv/bin/pip" install --quiet -e '.[ml]' \
      || echo "update_app: pip install failed, starting anyway"
  fi
  return 0
}
main "$@"
exit 0
