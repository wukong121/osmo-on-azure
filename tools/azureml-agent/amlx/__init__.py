"""amlx: agent-friendly Azure Machine Learning (CLI + MCP server over the Azure ML SDK v2)."""

__version__ = "0.1.0"

import os as _os

_os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")  # keep CLI / MCP output clean

import logging as _logging

# The SDK logs "experimental class" notices for every job submission; keep stderr for real problems
for _name in ("azure.ai.ml", "azure.identity", "azure.core.pipeline.policies.http_logging_policy"):
    _logging.getLogger(_name).setLevel(_logging.ERROR)
