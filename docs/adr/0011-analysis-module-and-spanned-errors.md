# 11. Transport-Free Analysis Module and Spanned Errors

Date: 2026-11-24

## Status

Accepted (LSP rewrite, in design).

## Context

The original language server (`resource_flow/lsp.py`) never ran: the VS Code extension launches `rflow lsp`, but the CLI has no `lsp` subcommand and treats `lsp` as a file path. When started by hand, it reported every semantic error at line 0, silently dropped all other exceptions, and offered every word in the file as a completion. Semantic checks in the parser raise bare `ValueError`s without source positions, and Lark's Earley parser stops at the first syntax error. A web frontend also needs the same diagnostics and completion over HTTP.

## Decision

1. **The server stays in Python (pygls) and is built on the real parser**, so editor diagnostics always match what `rflow` reports. There is no second grammar implementation in TypeScript.
2. **All language intelligence lives in a transport-free module, `resource_flow.analysis`.** It exposes `validate(source, path, files=None)` and `complete(source, path, position, files=None)` and more. The pygls server and any HTTP adapter are thin wrappers that contain no analysis logic. `files` is an optional overlay (path → text) for unsaved imported files. Paths missing from it are read from disk. Contract: `docs/prototypes/lsp/analysis-api.md`.
3. **Errors carry spans.** Parser and validation raise or collect a `RecipeError(code, message, span)` instead of a bare `ValueError`. `code` is a stable kebab-case identifier.
4. **One syntax error, all semantic errors.** The grammar stays Earley and unchanged. A file reports at most its first syntax error. When it parses, semantic checks collect every error instead of stopping at the first. The CLI keeps its current behaviour by raising the first collected error.
5. **Completion on a broken document is stateless.** `complete` cuts the statement under the cursor (from the previous `;`, `{` or `}` to the next `;`) and parses the rest of the file to collect symbols. It finds the cursor context by scanning tokens backward from the cursor. If the rest still does not parse, it offers keywords and units plus the symbols from imports. There is no cache of the last good parse, so the HTTP adapter needs no sessions. Contexts: `docs/prototypes/lsp/completion-contexts.md`.
6. **Launch.** The CLI gains a real `rflow lsp` subcommand (stdio). The extension runs the `resourceFlow.server.command` setting (default `rflow`) with `["lsp"]`. If the process fails to start, it shows one error notification with "Open settings" and "Show log" actions and does not retry. If the server crashes after starting, it restarts, but after 3 crashes within 3 minutes it stops and shows one notification. TextMate highlighting keeps working without the server.
7. **Every feature degrades per statement, not per file.** When the document has a syntax error, hover, definition, semantic tokens and document symbols analyse the file with the failing statement cut out, the same way completion does. Only that statement loses semantic colours and navigation, so highlighting does not flicker while typing. For a brace error, only the brace is cut. With an unclosed `mod x {`, only the `mod x {` header is cut and its contents are analysed at the enclosing level. With a stray `}`, only that brace is cut. All six functions are public in `resource_flow.analysis`.
8. **Dependents re-validate live.** The server keeps a reverse import graph of open documents. A change to an imported file, including unsaved changes passed through the overlay, re-validates every open file that imports it, directly or transitively. Validation is debounced by about 250 ms after the last keystroke, and stale runs are cancelled. The server validates and publishes diagnostics for every open `.rf` document and every file it imports, transitively. There is no workspace crawl. An imported file's diagnostics are cleared once no open file imports it. The client watches `**/*.rf`, so changes on disk (e.g. `git checkout`) re-validate the affected files. An importer shows a file's errors as one `import-has-errors` summary on the `use` statement.
9. **Highlighting has two layers.** A hand-written TextMate grammar covers keywords, comments, strings, numbers, units and operators. A pytest fails if a literal in `lang.lark` (keyword, `UNIT`, `CURRENCY_SYM`, comment syntax) is missing from it. Semantic tokens from the server use only standard LSP types (`docs/prototypes/lsp/semantic-tokens.md`).
10. **New static checks.** `label-duplicate` and `resource-no-source` (only for resources reachable from `make`) become errors in both the CLI and the editor. `macro-unused` (warning, only in files with a `make`) and `import-unused` (hint) are editor-only. The solver never runs in the language server. Catalog: `docs/prototypes/lsp/diagnostics.md`.
11. **Friendly syntax errors.** Lark terminal names are mapped to source text. A missing `;` before a new line is reported as such, at the end of the previous token. The CLI and the editor show the same text. Rules and examples: `docs/prototypes/lsp/diagnostics.md`.
12. **Clean replacement.** `resource_flow/lsp.py` is deleted and replaced by `resource_flow/analysis/` (logic) and `resource_flow/lsp/` (pygls wrapper). The committed `.vsix` and `vsc-extension-quickstart.md` are removed, and `*.vsix` is gitignored. The extension becomes 0.1.0, built with `npx @vscode/vsce package`. Server and extension log their versions on start. There is no version handshake in v1.
13. **Three test layers.** (a) pytest table tests on `resource_flow.analysis`, including broken documents, CRLF line endings, tabs and non-BMP/€ characters for UTF-16 offsets. (b) pytest-lsp end-to-end tests over stdio: open, change and close, cross-file re-validation, debounce and cancel. (c) One `@vscode/test-electron` smoke test: activation, a diagnostic, a semantic token, and the missing-server notification. Performance budget: `validate` on any `examples/*.rf` takes under 200 ms.
14. **Small defaults.** Completion trigger characters are `[`, `?`, `:`, `,`. Untitled (unsaved) documents are supported. A relative `use` in one reports `import-not-found` with "save the file to resolve relative imports". Files open without a workspace folder work because paths come from document URIs.

## Consequences

- A statement-level recovery pass and an LALR rewrite were rejected for v1 (fragile around nested `{ }`, risk of changing the language).
- Import resolution in the parser reads the disk directly. It needs a file-access seam so the `files` overlay can supply unsaved text.
- Completion and navigation must cope with a document that does not parse. They cannot rely solely on the parse tree of the current text.
