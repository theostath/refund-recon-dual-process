"""The contract's dependencies must load together in one process (fact F-20)."""

import importlib

import pytest

MODULES = [
    "a2a.server.routes",
    "dbos",
    "fastapi",
    "mcp.server",
    "openai",
    "opentelemetry.exporter.otlp.proto.http.trace_exporter",
    "recon",
    "truststore",
    "typesafe_sdk",
]


@pytest.mark.parametrize("module", MODULES)
def test_dependency_imports(module: str) -> None:
    assert importlib.import_module(module)
