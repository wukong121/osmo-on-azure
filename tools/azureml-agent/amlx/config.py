"""Workspace and defaults: ~/.config/amlx/config.json, overridden by AMLX_* environment variables.

Keys: subscription_id, resource_group, workspace (required); compute, instance_type, image,
experiment, ssh_public_key (defaults for dev containers and jobs); kubeconfig (the GPU compute's
Kubernetes cluster, only for `env build --builder cluster`).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

PATH = Path(os.environ.get("AMLX_CONFIG", Path.home() / ".config" / "amlx" / "config.json"))
KEYS = ("subscription_id", "resource_group", "workspace", "compute", "instance_type", "image",
        "experiment", "ssh_public_key", "kubeconfig")
DEFAULTS = {"experiment": "dev", "ssh_public_key": str(Path.home() / ".ssh" / "id_rsa.pub")}


def load() -> dict:
    cfg = dict(DEFAULTS)
    if PATH.exists():
        cfg.update({k: v for k, v in json.loads(PATH.read_text()).items() if v not in (None, "")})
    for k in KEYS:
        v = os.environ.get(f"AMLX_{k.upper()}")
        if v:
            cfg[k] = v
    return cfg


def save(values: dict) -> dict:
    cfg = json.loads(PATH.read_text()) if PATH.exists() else {}
    cfg.update({k: v for k, v in values.items() if k in KEYS and v is not None})
    PATH.parent.mkdir(parents=True, exist_ok=True)
    PATH.write_text(json.dumps(cfg, indent=2) + "\n")
    return cfg


def require(cfg: dict, *keys: str) -> None:
    missing = [k for k in keys if not cfg.get(k)]
    if missing:
        raise ValueError(f"missing configuration: {', '.join(missing)} "
                         f"(run `amlx init`, or set AMLX_{missing[0].upper()})")
