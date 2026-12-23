"""Create an isolated small synthetic run for the workstation integration suite."""

import argparse
import os
from pathlib import Path

import uvicorn

from machinarch.config import load_config
from machinarch.learning.detectors import DetectorId
from machinarch.learning.pipeline import Data
from machinarch.learning.protocol import frozen_protocol
from machinarch.learning.runs import evaluate, score, train
from machinarch.m4_cli import credential
from machinarch.streaming.api import create_app
from machinarch.streaming.registry import Registry
from machinarch.streaming.workstation import Workstation


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("work", type=Path)
    parser.add_argument("port", type=int)
    args = parser.parse_args()
    root, port = args.work, args.port
    limits = load_config(Path("../machinarch.toml")).resources
    repo = os.environ.get("M5_ACCEPTED_CHECKOUT")
    data_root = Path(repo) / "data" if repo else root / "data"
    if os.environ.get("M4_DATA_ROOT"):
        data_root = Path(os.environ["M4_DATA_ROOT"])
    runs_root = Path(repo) / "runs" if repo else root / "runs"
    if repo is None and not Registry(data_root, runs_root, root).run_ids():
        protocol = frozen_protocol()
        data = Data("synthetic", protocol, limits)
        run = train(
            runs_root,
            data,
            [DetectorId.MAD, DetectorId.PCA],
            protocol.alarm,
            "0" * 40,
        )
        score(runs_root, run, data)
        evaluate(runs_root, run)
    build = Workstation.load()
    if build is None:
        raise RuntimeError("Build the workstation assets before starting the browser fixture")
    with credential(root / "credentials") as (_, token, cleanup):
        app = create_app(
            Registry(data_root, runs_root, root),
            limits,
            token,
            port=port,
            cleanup=cleanup,
            workstation=build,
        )
        uvicorn.run(
            app,
            host="127.0.0.1",
            port=port,
            proxy_headers=False,
            access_log=False,
            http="h11",
            ws="none",
            timeout_graceful_shutdown=3,
        )


if __name__ == "__main__":
    main()
