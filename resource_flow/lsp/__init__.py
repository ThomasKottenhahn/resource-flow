"""The pygls language server behind ``rflow lsp`` (ADR-0011 D6, D8).

All language logic is in ``resource_flow.analysis``.
"""


def main() -> None:
    """Serve LSP over stdio until the client sends ``exit``."""
    from .server import main as serve  # imported here, so that ``lsp.workspace`` loads without pygls

    serve()
