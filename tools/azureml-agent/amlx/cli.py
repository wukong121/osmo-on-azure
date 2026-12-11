"""amlx command line. Prints JSON (logs print text), so the same output works for people and agents.

  amlx init --subscription S --resource-group G --workspace W [--compute C --instance-type T --image I]
  amlx status                                       workspace, computes, instance types, active jobs
  amlx dev start [--hours 8] [--code DIR] [--data name=asset ...] [--setup CMD] [--tensorboard DIR]
  amlx dev connect NAME | dev list | dev stop NAME   JupyterLab / VS Code / SSH of a GPU dev container
  amlx dev ssh-config NAME [--jump HOST]             ~/.ssh/config block for VS Code Remote-SSH
  amlx dev jupyter NAME                              JupyterLab in the container, opened over SSH
  amlx run [--code DIR] [--data k=asset] [--env-var K=V] [--name N] -- <command ...>
  amlx run -f job.yml [--set key=value ...]          submit a training job
  amlx job status|logs|metrics|wait|cancel NAME     follow a job; amlx job list [--active]
  amlx model register JOB PATH --name MODEL          register a job output folder as a model version
  amlx list data|models|environments                 assets in the workspace
  amlx env create NAME IMAGE                          register a container image as an environment
  amlx env build NAME DIR [--no-wait]                 build DIR/Dockerfile with ACR Tasks + register
"""

from __future__ import annotations

import argparse
import json
import sys
import time

from . import config, core


def _kv(items: list[str] | None) -> dict[str, str]:
    out = {}
    for it in items or []:
        if "=" not in it:
            raise SystemExit(f"expected key=value, got {it!r}")
        k, v = it.split("=", 1)
        out[k] = v
    return out


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, default=str, ensure_ascii=False))


def _run_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--code", help="local folder uploaded as the working directory")
    p.add_argument("--image", help="container image (default: config image)")
    p.add_argument("--env", dest="environment", help="registered environment name[:version]")
    p.add_argument("--compute")
    p.add_argument("--instance-type")
    p.add_argument("--data", action="append", metavar="NAME=ASSET", help="mount a data asset read-only as ${{inputs.NAME}}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="amlx", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="save the workspace and defaults to ~/.config/amlx/config.json")
    p.add_argument("--subscription", dest="subscription_id")
    p.add_argument("--resource-group")
    p.add_argument("--workspace")
    p.add_argument("--compute")
    p.add_argument("--instance-type")
    p.add_argument("--image")
    p.add_argument("--experiment")
    p.add_argument("--ssh-key", dest="ssh_public_key")
    p.add_argument("--kubeconfig", help="kubeconfig of the GPU compute's cluster (env build --builder cluster)")

    sub.add_parser("status", help="workspace, computes, instance types and active jobs")

    dev = sub.add_parser("dev", help="GPU dev containers (interactive jobs)").add_subparsers(dest="dev_cmd", required=True)
    p = dev.add_parser("start")
    _run_args(p)
    p.add_argument("--name")
    p.add_argument("--hours", type=float, default=8, help="the container stops after this many hours (default 8)")
    p.add_argument("--setup", help="shell command run before the container idles, e.g. pip install -e .")
    p.add_argument("--tensorboard", dest="tensorboard_dir", help="log dir served by TensorBoard")
    p.add_argument("--no-wait", action="store_true")
    p = dev.add_parser("connect")
    p.add_argument("name")
    p.add_argument("--wait", type=int, default=0, help="seconds to wait for the container to run")
    dev.add_parser("list")
    p = dev.add_parser("stop")
    p.add_argument("name")
    p = dev.add_parser("ssh-config", help="OpenSSH config block for VS Code Remote-SSH / ssh")
    p.add_argument("name")
    p.add_argument("--jump", help="host in the workspace network to tunnel through (laptops outside it)")
    p.add_argument("--identity", default="~/.ssh/id_rsa")
    p.add_argument("--alias")
    p.add_argument("--raw", action="store_true", help="print only the config block")
    p = dev.add_parser("jupyter", help="start JupyterLab in the container (localhost only, use over SSH)")
    p.add_argument("name")
    p.add_argument("--port", type=int, default=8888)
    p.add_argument("--host", help="SSH host alias (default aml-<name>)")

    p = sub.add_parser("run", help="submit a training job")
    _run_args(p)
    p.add_argument("-f", "--file", dest="yaml_file", help="job YAML")
    p.add_argument("--set", action="append", metavar="KEY=VALUE", help="override a YAML field")
    p.add_argument("--env-var", action="append", metavar="K=V")
    p.add_argument("--experiment")
    p.add_argument("--name")
    p.add_argument("--tag", action="append", metavar="K=V")
    p.add_argument("--tensorboard", dest="tensorboard_dir")
    p.add_argument("command", nargs=argparse.REMAINDER, help="-- command to run")

    job = sub.add_parser("job", help="follow jobs").add_subparsers(dest="job_cmd", required=True)
    for c in ("status", "cancel", "wait"):
        job.add_parser(c).add_argument("name")
    p = job.add_parser("logs")
    p.add_argument("name")
    p.add_argument("--tail", type=int, default=200)
    p.add_argument("--follow", action="store_true", help="stream until the job ends")
    p = job.add_parser("metrics")
    p.add_argument("name")
    p.add_argument("--key", action="append")
    p.add_argument("--history", action="store_true")
    p = job.add_parser("list")
    p.add_argument("--experiment")
    p.add_argument("--active", action="store_true")
    p.add_argument("--limit", type=int, default=20)

    p = sub.add_parser("model", help="models").add_subparsers(dest="model_cmd", required=True).add_parser("register")
    p.add_argument("job")
    p.add_argument("path", help="folder in the job outputs, e.g. outputs/model")
    p.add_argument("--name", required=True)
    p.add_argument("--description")
    p.add_argument("--tag", action="append", metavar="K=V")

    p = sub.add_parser("list", help="list assets")
    p.add_argument("kind", choices=["data", "models", "environments"])
    p.add_argument("--curated", action="store_true", help="environments: include Azure ML's prebuilt ones")

    envp = sub.add_parser("env", help="environments").add_subparsers(dest="env_cmd", required=True)
    p = envp.add_parser("create")
    p.add_argument("name")
    p.add_argument("image")
    p.add_argument("--description")
    p = envp.add_parser("build")
    p.add_argument("name")
    p.add_argument("context", help="folder with a Dockerfile")
    p.add_argument("--tag")
    p.add_argument("--no-wait", action="store_true")
    p.add_argument("--description")
    p.add_argument("--builder", choices=["acr", "cluster"], default="acr",
                   help="acr: ACR Tasks; cluster: kaniko in the compute's Kubernetes cluster (network-restricted registry)")

    a = ap.parse_args(argv)
    try:
        if a.cmd == "init":
            _print(config.save({k: getattr(a, k) for k in config.KEYS if hasattr(a, k)}))
        elif a.cmd == "status":
            _print(core.status())
        elif a.cmd == "dev":
            if a.dev_cmd == "start":
                _print(core.dev_start(name=a.name, hours=a.hours, code=a.code, image=a.image,
                                      environment=a.environment, compute=a.compute, instance_type=a.instance_type,
                                      data=_kv(a.data), setup=a.setup, tensorboard_dir=a.tensorboard_dir,
                                      wait=not a.no_wait))
            elif a.dev_cmd == "connect":
                _print(core.dev_connect(a.name, timeout=a.wait))
            elif a.dev_cmd == "list":
                _print(core.dev_list())
            elif a.dev_cmd == "ssh-config":
                r = core.dev_ssh_config(a.name, jump=a.jump, identity=a.identity, alias=a.alias)
                print(r["ssh_config"]) if a.raw else _print(r)
            elif a.dev_cmd == "jupyter":
                _print(core.dev_jupyter(a.name, port=a.port, host=a.host))
            else:
                _print(core.cancel(a.name))
        elif a.cmd == "run":
            cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
            _print(core.submit(command=" ".join(cmd) if cmd else None, code=a.code, image=a.image,
                               environment=a.environment, compute=a.compute, instance_type=a.instance_type,
                               data=_kv(a.data), env=_kv(a.env_var), experiment=a.experiment, name=a.name,
                               tags=_kv(a.tag), yaml_file=a.yaml_file, set_values=_kv(a.set),
                               tensorboard_dir=a.tensorboard_dir))
        elif a.cmd == "job":
            if a.job_cmd == "status":
                _print(core.job_status(a.name))
            elif a.job_cmd == "cancel":
                _print(core.cancel(a.name))
            elif a.job_cmd == "wait":
                while True:
                    s = core.job_status(a.name)
                    if s["status"] in core.DONE:  # normalized by core._status
                        break
                    time.sleep(20)
                _print(s)
                return 0 if s["status"] == "Completed" else 1
            elif a.job_cmd == "logs":
                if a.follow:
                    core.client().jobs.stream(a.name)
                else:
                    r = core.logs(a.name, tail=a.tail)
                    print(r["log"] if r.get("log") else r.get("hint"))
            elif a.job_cmd == "metrics":
                _print(core.metrics(a.name, keys=a.key, history=a.history))
            else:
                _print(core.list_jobs(limit=a.limit, experiment=a.experiment, active_only=a.active))
        elif a.cmd == "model":
            _print(core.register_model(a.job, a.path, a.name, a.description, _kv(a.tag)))
        elif a.cmd == "list":
            _print(core.list_assets(a.kind, include_curated=a.curated))
        elif a.cmd == "env":
            if a.env_cmd == "build":
                _print(core.build_environment(a.name, a.context, a.tag, wait=not a.no_wait, description=a.description, builder=a.builder))
            else:
                _print(core.create_environment(a.name, a.image, a.description))
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
