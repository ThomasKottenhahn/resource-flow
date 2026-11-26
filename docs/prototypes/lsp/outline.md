# Outline / document symbols (agreed)

Status: agreed in the LSP-rewrite grilling session (2026-11-25).

The outline mirrors the file's module nesting. Inside each module, items appear in source
order. Only symbols written in this file appear; imported symbols do not.

```
soup.rf
├─ use ./shops/lidl                 Package    detail: "import"
├─ mod kitchen                      Module
│   ├─ chop                         Function   detail: "process"
│   ├─ roast                        Function   detail: "process"
│   └─ mod oven                     Module
│       └─ bake                     Function   detail: "process"
├─ carrots                          Variable   detail: "def · 300 g · at Lidl"
├─ carrots                          Variable   detail: "def · 1 kg · at Aldi"
├─ veggies                          Constant   detail: "let"
├─ cook_soup                        Function   detail: "process"
├─ convert 1 € = 7.48 DKK           Operator   detail: "convert"
├─ intersect organic, vegan         Property   detail: "intersect"
└─ make 2 l soup [cheapest]         Event      detail: "query"
```

`propagation` statements are not listed.

JSON (`POST /document-symbols`):

```json
{
  "symbols": [
    {
      "name": "kitchen",
      "kind": "module",
      "detail": "",
      "range":          { "start": { "line": 2, "character": 0 }, "end": { "line": 9, "character": 1 } },
      "selectionRange": { "start": { "line": 2, "character": 4 }, "end": { "line": 2, "character": 11 } },
      "children": [ { "name": "chop", "kind": "process", "detail": "process", "range": { "...": "..." }, "selectionRange": { "...": "..." }, "children": [] } ]
    }
  ]
}
```

`kind`: `"import" | "module" | "process" | "def" | "macro" | "convert" | "intersect" | "query"`.
The LSP wrapper maps these to the `SymbolKind`s shown above.
