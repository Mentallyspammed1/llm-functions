#!/usr/bin/env bash
set -e

# Usage: ./run-agent.sh <agent-name> <agent-function> <agent-data-json>
agent_name="${1:-}"
agent_func="${2:-}"
agent_data="${3:-}"
root_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." >/dev/null 2>&1 && pwd)"

if [[ ! "$agent_name" =~ ^[A-Za-z0-9_-]+$ ]]; then
    echo "error: invalid agent name" >&2
    exit 2
fi
if [[ ! "$agent_func" =~ ^[A-Za-z_][A-Za-z0-9_-]*$ ]]; then
    echo "error: invalid agent function name" >&2
    exit 2
fi
if [[ -z "$agent_data" ]] || ! jq -e 'def all_strings: if type == "string" then . elif type == "array" then .[] | all_strings elif type == "object" then (keys_unsorted[]), (.[] | all_strings) else empty end; type == "object" and ([all_strings | select((explode | index(0)) != null)] | length == 0)' >/dev/null <<<"$agent_data"; then
    echo "error: expected a JSON object without NUL characters" >&2
    exit 2
fi

agent_path="$root_dir/agents/$agent_name/tools.sh"
if [[ ! -f "$agent_path" ]]; then
    echo "error: agent tools script not found" >&2
    exit 3
fi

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
        [[ -n "${!key+x}" ]] && continue
        if [[ "$value" == \"*\" && "$value" == *\" ]]; then
            value="${value:1:${#value}-2}"
        elif [[ "$value" == \'*\' && "$value" == *\' ]]; then
            value="${value:1:${#value}-2}"
        fi
        export "$key=$value"
    done < "$env_file"
}
load_env "$root_dir/.env"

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
' <<<"$agent_data")

export LLM_ROOT_DIR="$root_dir"
export LLM_AGENT_NAME="$agent_name"
export LLM_AGENT_FUNC="$agent_func"
export LLM_AGENT_ROOT_DIR="$root_dir/agents/$agent_name"
export LLM_AGENT_CACHE_DIR="$root_dir/cache/$agent_name"
export LLM_OUTPUT="${LLM_OUTPUT:-/dev/stdout}"

exec "$agent_path" "$agent_func" "${args[@]}"
