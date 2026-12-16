"""Rebuild baseline.json from the Stage 001 raw JSONL streams."""
import argparse
import json
import re
from pathlib import Path
from statistics import median

parser = argparse.ArgumentParser()
parser.add_argument("directory", nargs="?", type=Path, default=Path(__file__).parent)
ROOT = parser.parse_args().directory
CONTEXTS = (1024, 4096, 8192, 16384, 32768, 65536)
REPORT = {
    "stage": "001",
    "upstream": "ece2249704aefd1297153427d37bf610fdfeb781",
    "metal_source_build": "BLOCKED: xcrun metal unavailable",
    "cpu_source_build": "release cli 0.7.14; not used for GPU measurements",
    "blocked_contexts": {
        "zun:65536": "warning pressure 2, only two completed requests",
        "zun_plain:65536": "SIGTERM, then mirai Permission denied; one completed request",
    },
    "runtime": "mirai 0.7.14; source revision unverified",
    "runtime_sha256": "32fcd09c8c4eafec1a726448ab53f2d9e307dfa4ae339a62d2c664f25f576a0d",
    "zun": "0.0.1-dev",
    "host": "macOS 27.2.1 / Apple M5 Max 18 CPU 32 GPU 36 GiB",
    "model": "Qwen4-35B-A3B-Uncensored-Mirai-M",
    "config_sha256": "4ee21668f5a4d67b8984348008f78f328a2227cfe56e052dbfb1b35a8d18b880",
    "protocol": "run.py; 1 warmup, cache off, temperature 0, seed 42, 64 output tokens",
    "unavailable": {
        "p95_token_ms": "SSE deltas are not tokens",
        "draft_acceptance_rate": "no proposal count in CLI",
    },
    "arms": {},
}


def summarize(rows):
    result = {"n": len(rows), "status": "OK" if len(rows) >= 5 else "BLOCKED"}
    if not rows:
        return result
    result["correct"] = sum(row["correct"] for row in rows)
    result["unique_outputs"] = len({row["answer"] for row in rows})
    for key in ("prefill_tps", "decode_tps", "ttft_ms", "p95_event_ms", "gpu_pct",
                "spec_verify_ct", "disk_read_bytes"):
        values = [r.get(key) for r in rows]
        result["median_" + key] = None if None in values else round(median(values), 3)
    result["peak_sampled_gib"] = round(max(r["footprint_bytes"] for r in rows) / 2**30, 3)
    result["peak_lifetime_gib"] = round(max(r["lifetime_peak_bytes"] for r in rows) / 2**30, 3)
    result["pressure_max"] = max(r["pressure_max"] for r in rows)
    result["swap_mib_range"] = [min(min(r["swap_mib"]) for r in rows),
                                max(max(r["swap_mib"]) for r in rows)]
    passes = [re.search(r"spec ([\d.]+) tok/pass", r["log"]) for r in rows]
    if all(passes):
        result["median_tokens_per_pass"] = median(float(m[1]) for m in passes)
    return result


archive = ROOT.resolve() == Path(__file__).parent.resolve()
if not archive:
    # Never carry Stage 001 host or engine identity into a new run.
    REPORT = {"unavailable": REPORT["unavailable"], "arms": {}}

for arm in ("uzu", "zun", "uzu_plain", "zun_plain"):
    sources = [p.name for p in sorted(ROOT.glob(arm + "*.jsonl"))
               if ("_plain" in p.stem) == arm.endswith("_plain")]
    rows = [json.loads(line) for name in sources for line in (ROOT / name).read_text().splitlines()]
    if not archive and not rows:
        continue
    for row in rows:
        if "model" in row and REPORT.setdefault("model", row["model"]) != row["model"]:
            parser.error("Mixed models: use a separate results directory for each model")
        assert bool(row.get("spec_verify_ct")) != arm.endswith("_plain") or not row["target"]
        if row["target"]:
            assert row["target"] == row["prompt_tokens"]
            if archive:
                assert row["completion_tokens"] == 64
            assert "0 cached," in row["log"]
    contexts = CONTEXTS if archive else sorted({r["target"] for r in rows if r["target"]})
    REPORT["arms"][arm] = {
        "source": sources,
        "draft": "off" if arm.endswith("_plain") else "DFlash",
        "contexts": {n: summarize([r for r in rows if r["target"] == n]) for n in contexts},
        "tasks": {c: summarize([r for r in rows if r["case"] == c])
                  for c in ("ru", "en", "code", "reasoning")},
    }

if not any(data["source"] for data in REPORT["arms"].values()):
    parser.error("No benchmark streams found")
(ROOT / "baseline.json").write_text(json.dumps(REPORT, indent=2) + "\n")
