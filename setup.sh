#!/bin/bash

set -euo pipefail

state_home=${XDG_STATE_HOME:-$HOME/.local/state}
state_dir=$state_home/fredrik.ryde-nearby
mkdir -p "$state_dir"
result=$state_dir/setup-result.json
setup_complete=false

write_result() {
  local status=$1
  local exit_code=$2
  local temporary
  temporary=$(mktemp "$state_dir/setup-result.XXXXXX")
  printf '{"status":"%s","exitCode":%d,"updatedAt":%d}\n' \
    "$status" "$exit_code" "$(date +%s)" >"$temporary"
  mv "$temporary" "$result"
}

finish_setup() {
  local exit_code=$?
  if ! "$setup_complete"; then
    write_result failure "$exit_code"
  fi
}

trap finish_setup EXIT
write_result running 0

omarchy pkg add python qt6-location
write_result success 0
setup_complete=true
omarchy restart shell
