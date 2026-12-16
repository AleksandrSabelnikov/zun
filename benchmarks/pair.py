"""Run the two CLI paths serially, never holding two copies of the model."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

parser = argparse.ArgumentParser()
parser.add_argument("model", type=Path)
parser.add_argument("directory", type=Path)
parser.add_argument("--plain", action="store_true", help="disable DFlash via UZU_TFM_SHAPE=null")
parser.add_argument("--contexts", nargs="+", type=int)
opts = parser.parse_args()
if opts.model.resolve().name in ("Inkling-2-Mini-M", "Inkling-2-Mini-Uncensored-ZUN_q4", "LFM2.5-230M-M"):
    opts.plain = True
root = Path(__file__).resolve().parent
env = os.environ.copy()
env.pop("UZU_TFM_SHAPE", None)
if opts.plain:
    env["UZU_TFM_SHAPE"] = "null"
opts.directory.mkdir(parents=True, exist_ok=True)
for arm, command in (
    ("uzu", [sys.executable, root / "run.py"]),
    ("zun", [root.parent / "target/release/zun", "bench"]),
):
    dest = opts.directory / (arm + ("_plain" if opts.plain else "") + ".jsonl")
    args = [*command, opts.model.resolve(), "--output", dest]
    if opts.contexts:
        args += ["--contexts", *map(str, opts.contexts)]
    print(dest, subprocess.check_output(["pmset", "-g", "batt"], text=True), flush=True)
    subprocess.run(args, env=env, check=True)
