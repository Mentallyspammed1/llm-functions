#!/usr/bin/env bash
set -euo pipefail

# @env LLM_OUTPUT=/dev/fd/1 The output path

# @cmd Get local runtime information (offline)
get_runtime_info() {
    uname -a > "$LLM_OUTPUT"
}

eval "$(argc --argc-eval "$0" "$@")"
