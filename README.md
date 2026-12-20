# LLM Functions

Build reusable LLM tools and agents using Bash, JavaScript, and Python. LLM Functions generates tool declarations from source comments and includes launchers, MCP integrations, examples, and tests.

Tools can execute local code or call external services, so add only trusted tools to an agent. Keep API credentials in ignored local environment files; never expose them in tool output.

**Tools Showcase**
![llm-function-tool](https://github.com/user-attachments/assets/40c77413-30ba-4f0f-a2c7-19b042a1b507)

**Agents showcase**
![llm-function-agent](https://github.com/user-attachments/assets/6e380069-8211-4a16-8592-096e909b921d)

## Prerequisites

Make sure you have the following tools installed:

- [argc](https://github.com/sigoden/argc): A bash command-line framework and command runner
- [jq](https://github.com/jqlang/jq): A JSON processor

## Getting Started with [AIChat](https://github.com/sigoden/aichat)

**Currently, AIChat is the only CLI tool that supports `llm-functions`. We look forward to more tools supporting `llm-functions`.**

### 1. Clone the repository

```sh
git clone https://github.com/Mentallyspammed1/llm-functions
cd llm-functions
```

### 2. Build tools and agents

#### I. Create a `./tools.txt` file with each tool filename on a new line.

```
get_current_weather.sh
execute_command.sh
#execute_py_code.py
``` 

<details>
<summary>Where is the web_search tool?</summary>
<br>

The `web_search` tool itself doesn't exist directly, Instead, you can choose from a variety of web search tools.

To use one as the `web_search` tool, follow these steps:

1. **Choose a Tool:** Available tools include:
    * `web_search_aichat.sh`
    * `web_search_perplexity.sh`
    * `web_search_tavily.sh`
    * `web_search_you.sh`

2. **Link Your Choice:** Use the `argc` command to link your chosen tool as `web_search`. For example, to use `web_search_perplexity.sh`:

    ```sh
    $ argc link-web-search web_search_perplexity.sh
    ```

    This command creates a symbolic link, making `web_search.sh` point to your selected `web_search_perplexity.sh` tool. 

Now there is a `web_search.sh` ready to be added to your `./tools.txt`.

</details>

#### II. Create a `./agents.txt` file with each agent name on a new line.

```
coder
todo
```

#### III. Build `bin` and `functions.json`

```sh
argc build
```

#### IV. Ensure that everything is ready (environment variables, Node/Python dependencies, mcp-bridge server)

```sh
argc check
```

### 3. Link LLM-functions and AIChat

AIChat expects LLM-functions to be placed in AIChat's **functions_dir** so that AIChat can use the tools and agents that LLM-functions provides.

You can symlink this repository directory to AIChat's **functions_dir** with:

```sh
ln -s "$(pwd)" "$(aichat --info | sed -n 's/^functions_dir\s\+//p')"
# OR
argc link-to-aichat
```

Alternatively, you can tell AIChat where the LLM-functions directory is by using an environment variable:

```sh
export AICHAT_FUNCTIONS_DIR="$(pwd)"
```

### 4. Start using the functions

Done! Now you can use the tools and agents with AIChat.

```sh
aichat --role %functions% what is the weather in Paris?
aichat --agent todo list all my todos
```

## Writing Your Own Tools

Building tools for our platform is remarkably straightforward. You can leverage your existing programming knowledge, as tools are essentially just functions written in your preferred language.

LLM Functions generates JSON declarations from source annotations. See [`tools/demo_sh.sh`](./tools/demo_sh.sh), [`tools/demo_js.js`](./tools/demo_js.js), and [`tools/demo_py.py`](./tools/demo_py.py) for language-specific examples. The [tool authoring guide](./docs/tool.md) covers input validation, side effects, and testing.

### Bash

Create a new script in [`tools/`](./tools/). This example formats input as data; it does not execute it as a command.

```sh
#!/usr/bin/env bash
set -euo pipefail

# @describe Print a greeting.
# @option --name <NAME> Name to greet.

main() {
    printf 'Hello, %s!\\n' "${argc_name:-friend}"
}

eval "$(argc --argc-eval "$0" "$@")" # argc-generated argument dispatch
```

### JavaScript

Export a `run` function that accepts the documented arguments. Treat those arguments as data, not source code.

```js
/**
 * Format a greeting.
 * @typedef {Object} Args
 * @property {string} name - Name to greet
 * @param {Args} args
 */
exports.run = function ({ name }) {
  return { greeting: `Hello, ${name}!` };
};
```

### Python

Define a typed `run` function, validate inputs, and return structured output.

```py
def run(name: str) -> dict[str, str]:
    """Format a greeting without executing user-provided source code."""
    if not name or len(name) > 100:
        raise ValueError("name must contain 1 to 100 characters")
    return {"greeting": f"Hello, {name}!"}
```

## Writing Your Own Agents

Agent = Prompt + Tools (Function Calling) + Documents (RAG), which is equivalent to OpenAI's GPTs.

The agent has the following folder structure:
```
└── agents
    └── myagent
        ├── functions.json                  # JSON declarations for functions (Auto-generated)
        ├── index.yaml                      # Agent definition
        ├── tools.txt                       # Shared tools
        └── tools.{sh,js,py}                # Agent tools 
```

The agent definition file (`index.yaml`) defines crucial aspects of your agent:

```yaml
name: TestAgent                             
description: This is test agent
version: 0.1.0
instructions: You are a test ai agent to ... 
conversation_starters:
  - What can you do?
variables:
  - name: foo
    description: This is a foo
documents:
  - local-file.txt
  - local-dir/
  - https://example.com/remote-file.txt
```

Refer to [./agents/demo](https://github.com/Mentallyspammed1/llm-functions/tree/main/agents/demo) for examples of how to implement a agent.

## MCP (Model Context Protocol)

- [`mcp/server`](./mcp/server): expose LLM Functions tools and agents through MCP.
- [`mcp/bridge`](./mcp/bridge): make external MCP tools available to LLM Functions.
- [`des-mcp-server-full`](./des-mcp-server-full): standalone HTTP/SSE MCP server. It requires bearer authentication by default, confines file tools to a sandbox, and disables shell/process-control tools unless explicitly enabled. See its [setup and provider guide](./des-mcp-server-full/README.md).

## Documents

- [Tool Guide](https://github.com/Mentallyspammed1/llm-functions/blob/main/docs/tool.md)
- [Agent Guide](https://github.com/Mentallyspammed1/llm-functions/blob/main/docs/agent.md)
- [Argc Commands](https://github.com/Mentallyspammed1/llm-functions/blob/main/docs/argcfile.md)

## License

The project is under the MIT License, Refer to the [LICENSE](https://github.com/Mentallyspammed1/llm-functions/blob/main/LICENSE) file for detailed information.
