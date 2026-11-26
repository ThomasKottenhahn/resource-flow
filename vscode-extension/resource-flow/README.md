# Resource Flow VS Code Extension

This is the official Visual Studio Code extension for **Resource Flow**, a domain-specific language for modeling processes and calculating the resource flows they need.

## Features

- **Diagnostics**: syntax and semantic errors with exact positions.
- **Context-aware completion**
- **Hover** and **go-to-definition**
- **Semantic highlighting**
- **Outline** of the document.

## Requirements

The extension starts the Resource Flow language server with the `rflow` command. Install `resource-flow` with `pip`, then make sure `rflow` is on your PATH or set `resourceFlow.server.command` to its full path:

```bash
pip install git+https://github.com/ThomasKottenhahn/resource-flow.git
```

## Extension Settings

- `resourceFlow.server.command`: the command that starts the language server.
- `resourceFlow.server.args`: the arguments passed to that command (default `["lsp"]`). A custom value replaces the default.
- `resourceFlow.trace.server`: traces the client/server messages for debugging.
