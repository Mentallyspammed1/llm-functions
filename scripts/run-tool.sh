#!/usr/bin/env bash

# Usage: ./run-tool.sh <tool-name> <tool-data-json>
set -e

main() {
    root_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." >/dev/null 2>&1 && pwd)"
    self_name=run-tool.sh
    LLM_OUTPUT="${LLM_OUTPUT:-}"
    LLM_DUMP_RESULTS="${LLM_DUMP_RESULTS:-}"
    is_temp_llm_output=0
    parse_argv "$@"
    setup_env
    tool_path="$root_dir/tools/$tool_name.sh"
    run_tool
}

parse_argv() {
    if [[ "$0" == *"$self_name" ]]; then
        tool_name="${1:-}"
        tool_data="${2:-}"
    else
        tool_name="$(basename "$0")"
        tool_data="${1:-}"
    fi
    if [[ "$tool_name" == *.sh ]]; then
        tool_name="${tool_name%.sh}"
    fi
    if [[ ! "$tool_name" =~ ^[A-Za-z0-9_-]+$ ]]; then
        die "error: invalid tool name"
    fi
    if [[ -z "$tool_data" ]]; then
        die "usage: ./run-tool.sh <tool-name> <tool-data-json>"
    fi
}

setup_env() {
    load_env "$root_dir/.env"
    export LLM_ROOT_DIR="$root_dir"
    export LLM_TOOL_NAME="$tool_name"
    export LLM_TOOL_CACHE_DIR="$LLM_ROOT_DIR/cache/$tool_name"
}

load_env() {
    local env_file="$1" key value
    [[ -f "$env_file" ]] || return 0
    while IFS='=' read -r key value || [[ -n "$key$value" ]]; do
        key="${key%$'\r'}"
        value="${value%$'\r'}"
        [[ -z "$key" || "$key" == \#* ]] && continue
        if [[ "$key" == export\ * ]]; then key="${key#export }"; fi
        key="${key//[[:space:]]/}"
        [[ "$key" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
        # Do not overwrite values already supplied by the parent process.
        [[ -n "${!key+x}" ]] && continue
        if [[ "$value" == \"*\" && "$value" == *\" ]]; then
            value="${value:1:${#value}-2}"
        elif [[ "$value" == \'*\' && "$value" == *\' ]]; then
            value="${value:1:${#value}-2}"
        fi
        export "$key=$value"
    done < "$env_file"
}

run_tool() {
    if [[ -z "$tool_data" ]]; then die "error: no JSON data"; fi
    if ! jq -e 'def all_strings: if type == "string" then . elif type == "array" then .[] | all_strings elif type == "object" then (keys_unsorted[]), (.[] | all_strings) else empty end; type == "object" and ([all_strings | select((explode | index(0)) != null)] | length == 0)' >/dev/null <<<"$tool_data"; then
        die "error: expected a JSON object without NUL characters"
    fi
    if [[ ! -f "$tool_path" ]]; then die "error: tool not found: $tool_name"; fi

    if [[ "${OS:-}" == "Windows_NT" ]]; then
        set -o igncr
        tool_path="$(cygpath -w "$tool_path")"
    fi

    args=()
    while IFS= read -r -d '' arg; do
        args+=("$arg")
    done < <(jq -j '
        to_entries[]
        | .key as $key
        | .value as $value
        | ("--" + ($key | gsub("_"; "-"))) as $option
        | if $value == null then empty
          elif ($value | type) == "boolean" then
            if $value then $option + "\u0000" else empty end
          elif ($value | type) == "array" then
            $value[] | $option + "\u0000" + (tostring) + "\u0000"
          else
            $option + "\u0000" + ($value | tostring) + "\u0000"
          end
    ' <<<"$tool_data")

    if [[ -z "$LLM_OUTPUT" ]]; then
        is_temp_llm_output=1
        LLM_OUTPUT="$(mktemp)"
        export LLM_OUTPUT
    fi

    "$tool_path" "${args[@]}"
    if [[ "$is_temp_llm_output" -eq 1 ]]; then
        cat "$LLM_OUTPUT"
        rm -f -- "$LLM_OUTPUT"
    else
        dump_result "$tool_name"
    fi
}

dump_result() {
    if [[ "$LLM_OUTPUT" == "/dev/stdout" || -z "$LLM_DUMP_RESULTS" || ! -t 1 ]]; then return; fi
    if grep -q -w -E "$LLM_DUMP_RESULTS" <<<"$1"; then
        printf '\033[2m----------------------\n'
        cat "$LLM_OUTPUT"
        printf '\n----------------------\033[0m\n'
    fi
}

die() {
    echo "$*" >&2
    exit 1
}

main "$@"
