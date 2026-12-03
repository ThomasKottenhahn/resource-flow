"""Start the language server for the end-to-end tests, with hooks set by environment variables.

- ``RF_LSP_TEST_RUN_LOG``: append one JSON line per validation run (path, start time, text).
- ``RF_LSP_TEST_VALIDATE_DELAY``: seconds each validation run sleeps before validating.
- ``RF_LSP_TEST_ANALYSIS_RAISES``: make the analysis functions hit an unexpected exception.
"""

import json
import os
import time

import resource_flow.analysis
from resource_flow.lsp import server

RUN_LOG = os.environ.get("RF_LSP_TEST_RUN_LOG")
DELAY = float(os.environ.get("RF_LSP_TEST_VALIDATE_DELAY") or 0)
_validate_with_closure = server._validate_with_closure


def _instrumented(source, path, files):
    if RUN_LOG:
        with open(RUN_LOG, "a", encoding="utf-8") as log:
            log.write(json.dumps({"path": path, "start": time.time(), "text": source}) + "\n")
    if DELAY:
        time.sleep(DELAY)
    return _validate_with_closure(source, path, files)


def _injected_fault(*args, **kwargs):
    raise RuntimeError("injected fault")


server._validate_with_closure = _instrumented
if os.environ.get("RF_LSP_TEST_ANALYSIS_RAISES"):
    resource_flow.analysis.prepare = _injected_fault  # what all six analysis functions call first

if __name__ == "__main__":
    server.main()
