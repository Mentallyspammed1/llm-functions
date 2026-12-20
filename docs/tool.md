# Authoring a tool

This guide describes the conventions used by this repository's command-line tools. Keep tool behavior explicit, validate untrusted arguments, use environment variables for credentials, and return a non-zero exit status when an operation fails.

## Tool interface

A tool should document:

- A stable name and one-sentence description.
- Required and optional arguments, accepted types, defaults, and bounds.
- Required environment variables and external services.
- Whether it reads or writes files, makes network requests, or performs other side effects.
- The result format and failure behavior.

Example JSON Schema:

```json
{
  "name": "fetch_status",
  "description": "Fetch a status document from a public endpoint.",
  "parameters": {
    "type": "object",
    "properties": {
      "url": {
        "type": "string",
        "format": "uri",
        "description": "HTTP(S) endpoint to query"
      },
      "timeout_seconds": {
        "type": "integer",
        "minimum": 1,
        "maximum": 30,
        "default": 10
      }
    },
    "required": ["url"],
    "additionalProperties": false
  }
}
```

## Language conventions

### Bash

Use a portable shebang (`#!/usr/bin/env bash`), enable strict mode (`set -euo pipefail`), quote variables, and declare arguments with `# @describe`, `# @option`, and `# @flag` comments where argc integration is used. Avoid `eval`; do not interpolate user input into shell commands.

### JavaScript

Use JSDoc to document inputs and outputs. Validate arguments at the boundary, use `execFile` with an argument array rather than shell command strings, set request timeouts and response-size limits, and keep credentials in ignored environment files.

### Python

Use type hints and a descriptive docstring. Parse CLI arguments with `argparse`, validate paths and network destinations, use `subprocess.run` with an argument list and timeout, and report errors on stderr with a non-zero exit code.

## Runtime output

Write machine-readable results to stdout (or the configured `$LLM_OUTPUT` path where applicable) and diagnostics to stderr. Avoid color or progress output when stdout is being consumed by an LLM. Never print API tokens or other secrets.

## Layout

A tool may be a single executable file under `tools/`, or a directory for a multi-file implementation:

```text
tools/
├── fetch_status.py
└── catalog/
    ├── catalog.py
    └── README.md
```

## Testing checklist

1. `--help` succeeds and documents every argument.
2. Invalid input is rejected without side effects.
3. Network calls use explicit timeouts and bound response sizes.
4. Paths remain inside the intended working directory or sandbox.
5. Secrets are read from environment variables and never included in output.
6. Offline unit tests cover success, provider errors, malformed responses, and edge cases.
