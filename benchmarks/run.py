"""Loopback-only Uzu CLI benchmark. One freshly loaded server per arm."""
import argparse
import ctypes
import json
import math
import os
from pathlib import Path
import re
import socket
import subprocess as sp
import tempfile
import threading
import time
import urllib.request as http

CASES = {
    "ru": ("Ответь одним словом: столица Франции?", "Париж"),
    "en": ("One word only: what is the capital of Italy?", "Rome"),
    "code": ("Return only Python expression multiplying x by itself. Use *.", "x*x"),
    "reasoning": ("A is twice B. B plus 3 is 10. Reply only with A as digits.", "14"),
}


def cmd(*args):
    return sp.check_output(args, text=True)


def memory():
    pressure, swap = cmd("sysctl", "-n", "kern.memorystatus_vm_pressure_level",
                         "vm.swapusage").splitlines()
    return int(pressure), float(re.search(r"used =\s*([\d.,]+)M", swap)[1].replace(",", "."))


def footprint(pid):
    # macOS sys/resource.h, rusage_info_v4: UUID then 35 uint64_t fields.
    info = (ctypes.c_uint64 * 37)()
    if ctypes.CDLL(None).proc_pid_rusage(pid, 4, ctypes.byref(info)):
        raise RuntimeError("proc_pid_rusage failed")
    return info[9], info[30], info[18]


def sample(pid, stop, samples):
    while not stop.is_set():
        rss = int(cmd("ps", "-o", "rss=", "-p", str(pid)))
        gpu = re.search(r'"Device Utilization %"=(\d+)', cmd("ioreg", "-r", "-c", "IOAccelerator", "-d", "1"))
        samples.append((rss, int(gpu[1]) if gpu else None, *memory(), footprint(pid)[0]))
        stop.wait(.25)


INKLING_MODELS = ("Inkling-2-Mini-M", "Inkling-2-Mini-Uncensored-ZUN_q4")


def calibrated_profile(model):
    return model.startswith("LFM2") or model in INKLING_MODELS


def request(url, model, case, n, pid, log, overhead=41):
    text = ("Read:" + " a" * (n - overhead) +
            "\nPrint integers from 1 through 100 separated by commas only.") if n else CASES[case][0]
    data = dict(model=model, messages=[dict(role="user", content=text)], seed=42,
                temperature=0, stream=True, max_tokens=128 if case == "reasoning" else 64)
    if not calibrated_profile(model):
        data["reasoning_effort"] = "low" if case == "reasoning" else "disabled"
    stop, samples = threading.Event(), []
    worker = threading.Thread(target=sample, args=(pid, stop, samples))
    before = footprint(pid)
    worker.start()
    times, answer, usage = [], "", None
    start = time.monotonic()
    try:
        with http.urlopen(http.Request(url + "/v1/chat/completions", json.dumps(data).encode(),
                                       {"Content-Type": "application/json"}), timeout=600) as response:
            for line in response:
                if not line.startswith(b"data:") or line[5:].strip() == b"[DONE]":
                    continue
                obj = json.loads(line[5:])
                delta = obj["choices"][0]["delta"]
                if any(delta.get(k) for k in ("content", "reasoning", "reasoning_content")):
                    times.append(time.monotonic())
                answer += delta.get("content") or ""
                usage = obj.get("usage") or usage
    finally:
        stop.set()
        worker.join()
    if not usage or not times or not samples:
        raise RuntimeError("missing usage, events or telemetry")
    gaps = sorted(1000*(b-a) for a,b in zip(times,times[1:]))
    stats = next(line for line in reversed(log.read_text().splitlines())
                 if obj["id"][:8] in line and "completed in" in line)
    after = footprint(pid)
    rss, gpu, pressure, swap, physical = zip(*samples)
    clean = answer.strip().strip(".!`").replace(" ", "")
    ok = (len(clean)>16 and ",".join(map(str, range(1,101))).startswith(clean)
          if n else clean == CASES[case][1])
    return dict(case=case, target=n, **usage, answer=answer, correct=ok,
                prefill_tps=float(re.search(r"prefilled @ ([\d.]+)", stats)[1]),
                decode_tps=float(re.search(r"decode \d+ tok @ ([\d.]+)", stats)[1]),
                ttft_ms=1000*(times[0]-start), events=len(times),
                p95_event_ms=gaps[math.ceil(.95*len(gaps))-1] if gaps else None,
                p95_token_ms=None, acceptance_rate=None, samples=len(samples),
                footprint_bytes=max(*physical,before[0],after[0]), lifetime_peak_bytes=after[1],
                disk_read_bytes=after[2]-before[2],
                peak_rss_kib=max(rss), gpu_pct=sum(gpu)/len(gpu) if None not in gpu else None,
                pressure_max=max(pressure), swap_mib=[swap[0],max(swap),swap[-1]], log=stats)


def calibrate(measure, smallest):
    # Check that adding one " a" adds one token before extrapolating.
    overhead = measure(64) - 64
    if not 0 <= overhead < smallest or measure(128) != 128 + overhead:
        raise RuntimeError("nonlinear tokenizer padding or context too short")
    return overhead


def run(args, url, pid, log):
    with http.urlopen(url + "/v1/models", timeout=5) as response:
        model = json.load(response)["data"][0]["id"]
    if model != args.model.name:
        raise RuntimeError("unexpected model")
    request(url, model, "en", 0, pid, log)
    overhead = 41
    if calibrated_profile(model):
        def measure(padding):
            if memory()[0] != 1:
                raise RuntimeError("memory pressure elevated")
            return request(url, model, "count", padding, pid, log, 0)["prompt_tokens"]

        overhead = calibrate(measure, min(args.contexts))
    with args.output.open("x") as out:
        for n in args.contexts:
            tasks = [("count", n)]
            if n == 1024:
                tasks.extend((case, 0) for case in CASES)
            for case, target in tasks:
                for _ in range(args.repeats):
                    if memory()[0] != 1:
                        raise RuntimeError("memory pressure elevated")
                    row = request(url, model, case, target, pid, log, overhead)
                    if target and row["prompt_tokens"] != target:
                        raise RuntimeError("context mismatch; check template overhead")
                    row.update(model=model, template_overhead=overhead)
                    print(json.dumps(row, ensure_ascii=False), file=out, flush=True)
                    if row["pressure_max"] != 1:
                        raise RuntimeError("memory pressure elevated")


def launch(args):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    launcher = os.getenv("ZUN_LAUNCHER")
    if launcher:
        command = [launcher, "run", str(args.model), "--server", str(port), "--no-prefix-cache"]
    else:
        command = [args.engine, "server", "--host", "127.0.0.1", "--model", str(args.model),
                   "--port", str(port), "--no-prefix-cache"]
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp) / "server.log"
        with log.open("w") as stream:
            proc = sp.Popen(command, stdout=stream, stderr=sp.STDOUT,
                            env=dict(os.environ, ZUN_ENGINE=args.engine))
            try:
                for _ in range(600):
                    if proc.poll() is not None:
                        raise RuntimeError(log.read_text()[-1500:])
                    try:
                        with http.urlopen(url + "/v1/models", timeout=1):
                            break
                    except OSError:
                        time.sleep(.2)
                else:
                    raise TimeoutError("local server failed to start")
                run(args, url, proc.pid, log)
            finally:
                proc.terminate()
                proc.wait(timeout=30)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("model", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--contexts", type=int, nargs="+")
    parser.add_argument("--engine", default=os.getenv("ZUN_ENGINE", "mirai"))
    args = parser.parse_args()
    args.model = args.model.resolve()
    if calibrated_profile(args.model.name):
        args.contexts = args.contexts or [1024, 4096]
    else:
        args.contexts = args.contexts or [1024,4096,8192,16384,32768,65536]
    if args.repeats < 1 or min(args.contexts) < 42 or args.output.exists():
        parser.error("Use positive repeats, contexts >=42 and a new output file")
    if memory()[0] != 1:
        parser.error("memory pressure elevated")
    if not (args.model / "model.safetensors").is_file():
        parser.error("Local model directory required")
    if args.model.name in INKLING_MODELS:
        os.environ["UZU_TFM_SHAPE"] = "null"
    if args.model.name == "LFM2.5-230M-M":
        if not 0 < (args.model / "model.safetensors").stat().st_size <= 256 * 1024**2:
            parser.error("LFM2.5-230M-M weights outside the small profile limit")
        os.environ["UZU_TFM_SHAPE"] = "null"
    launch(args)
