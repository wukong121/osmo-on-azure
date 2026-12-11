"""Mirror TensorBoard scalars into the job's MLflow run while training runs, so curves show up live
in Azure ML studio (and in `amlx job metrics`) for trainers that only write TensorBoard (e.g. rsl_rl).

  python tb2mlflow.py <log_dir> [--interval 30]      runs until killed; flushes once more on SIGTERM

Inside an Azure ML job MLflow is preconfigured (tracking URI and run id), so no setup is needed.
"""

from __future__ import annotations

import argparse
import signal
import sys
import time
from pathlib import Path


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("log_dir")
    ap.add_argument("--interval", type=float, default=30)
    a = ap.parse_args()

    import mlflow
    from mlflow.entities import Metric
    from tensorboard.backend.event_processing.event_multiplexer import EventMultiplexer

    client = mlflow.tracking.MlflowClient()
    run = mlflow.start_run()  # attaches to the Azure ML job's run
    run_id = run.info.run_id
    sent: dict[str, int] = {}  # tag -> last step logged
    stop = False

    def on_term(*_):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, on_term)

    def sync() -> int:
        if not Path(a.log_dir).exists():
            return 0
        mux = EventMultiplexer(size_guidance={"scalars": 0})
        mux.AddRunsFromDirectory(a.log_dir)
        mux.Reload()
        batch = []
        for run_name, tags in mux.Runs().items():
            for tag in tags.get("scalars", []):
                key = tag.replace("/", ".").replace(" ", "_")
                fresh = [Metric(key, float(ev.value), int(ev.wall_time * 1000), ev.step)
                         for ev in mux.Scalars(run_name, tag) if ev.step > sent.get(key, -1)]
                if fresh:
                    batch += fresh
                    sent[key] = max(m.step for m in fresh)
        for i in range(0, len(batch), 1000):
            for attempt in range(5):
                try:
                    client.log_batch(run_id, metrics=batch[i:i + 1000])
                    break
                except Exception as e:  # noqa: BLE001 - throttling: back off and retry
                    print(f"tb2mlflow: log_batch failed ({e}); retrying", file=sys.stderr)
                    time.sleep(5 * (attempt + 1))
        return len(batch)

    while not stop:
        n = sync()
        if n:
            print(f"tb2mlflow: logged {n} points", flush=True)
        for _ in range(int(a.interval * 10)):
            if stop:
                break
            time.sleep(0.1)
    print(f"tb2mlflow: final sync, {sync()} points", flush=True)


if __name__ == "__main__":
    main()
