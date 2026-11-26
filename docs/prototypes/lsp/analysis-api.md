# Analysis API (draft contract)

Status: agreed shape, refined in the LSP-rewrite grilling session (2026-11-24).

A transport-free Python module, `resource_flow.analysis`, holds all language
intelligence. The pygls language server and any HTTP adapter are thin wrappers
around it; neither contains analysis logic of its own.

```
 VS Code ──stdio/LSP──▶ resource_flow.lsp ──┐
                                            ├──▶ resource_flow.analysis ──▶ parser / validation
 Web UI  ──HTTP/JSON──▶ (your adapter) ─────┘
```

## Functions

```python
def validate(source: str, path: str, files: dict[str, str] | None = None) -> list[Diagnostic]: ...
def complete(source: str, path: str, position: Position, files: dict[str, str] | None = None) -> list[CompletionItem]: ...
def hover(source: str, path: str, position: Position, files: dict[str, str] | None = None) -> Hover | None: ...
def definition(source: str, path: str, position: Position, files: dict[str, str] | None = None) -> list[Location]: ...
def semantic_tokens(source: str, path: str, files: dict[str, str] | None = None) -> list[SemanticToken]: ...
def document_symbols(source: str, path: str, files: dict[str, str] | None = None) -> list[DocumentSymbol]: ...
```

All six are public. The LSP server calls exactly these; the HTTP adapter may expose any of them.

- `source`: the full current text of the document (may be unsaved and may be syntactically broken).
- `path`: the document's file path. Used to resolve relative imports (`use ./shops/lidl;`) and the implicit file module name. It does not need to exist on disk if the document has no imports.
- `files`: optional overlay mapping file path to text, for imported files that are open/unsaved in the client. When an import resolves to a path present in `files`, that text is used; otherwise the file is read from the server's disk. Omitted or `null` means disk only (VS Code passes its open buffers here).
- Both functions are pure with respect to `source`, never raise on bad input, and return `[]` rather than throwing.

## Conventions (same as LSP, so the JSON maps 1:1)

- `line`: 0-based.
- `character`: 0-based, counted in UTF-16 code units (matters for `€`, `£`; Monaco and VS Code both use UTF-16).
- Ranges are half-open: `end` is exclusive.

## JSON shapes

`POST /validate` with `{ "source": "...", "path": "recipes/soup.rf", "files": { "recipes/shops/lidl.rf": "..." } }` (`files` optional) returns:

```json
{
  "diagnostics": [
    {
      "range": { "start": { "line": 3, "character": 10 }, "end": { "line": 3, "character": 17 } },
      "severity": "error",
      "code": "macro-undefined",
      "message": "Macro 'veggies' is used before declaration or not defined.",
      "source": "resource-flow"
    }
  ]
}
```

- `severity`: `"error" | "warning" | "information" | "hint"`.
- `code`: stable kebab-case identifier; the frontend can branch on it, the message text may change. Full list: `diagnostics.md`.

`POST /complete` with `{ "source": "...", "path": "recipes/soup.rf", "position": { "line": 5, "character": 12 } }` returns:

```json
{
  "items": [
    {
      "label": "carrots",
      "kind": "resource",
      "detail": "basic · 300 g · cost 20 · at Lidl",
      "insertText": "carrots",
      "replaceRange": { "start": { "line": 5, "character": 9 }, "end": { "line": 5, "character": 12 } }
    }
  ]
}
```

- `kind`: `"keyword" | "unit" | "currency" | "tag" | "resource" | "macro" | "process" | "module" | "supplier"`.
- `replaceRange`: the span of the partial word under the cursor that the item replaces.

`POST /hover` (`source`, `path`, `position`, `files?`) returns `null` or:

```json
{
  "range": { "start": { "line": 5, "character": 9 }, "end": { "line": 5, "character": 16 } },
  "markdown": "**carrots** · basic

- 300 g · cost 20 · at Lidl (`shops/lidl.rf:3`)
- 1 kg · cost 55 · at Aldi

Produced by: `wash`"
}
```

Hover lists every definition site (see "Definition Sites" in CONTEXT.md), capped at 10 with `+N more`.

`POST /definition` (`source`, `path`, `position`, `files?`) returns every definition site:

```json
{
  "locations": [
    { "path": "recipes/shops/lidl.rf", "range": { "start": { "line": 2, "character": 10 }, "end": { "line": 2, "character": 17 } } },
    { "path": "recipes/soup.rf",       "range": { "start": { "line": 8, "character": 0 },  "end": { "line": 8, "character": 4 } } }
  ]
}
```

`POST /semantic-tokens` (`source`, `path`, `files?`) returns decoded tokens (the LSP wrapper does the delta-integer encoding):

```json
{
  "tokens": [
    { "range": { "start": { "line": 0, "character": 4 }, "end": { "line": 0, "character": 11 } }, "type": "variable", "modifiers": ["declaration", "readonly"] }
  ]
}
```

Types and modifiers: see `semantic-tokens.md`.

`POST /document-symbols` (`source`, `path`, `files?`): shape in `outline.md`.

