"""Offline metadata inspection. No engine invocation or tensor data reads."""
import json
import mmap
import os
from pathlib import Path
import shutil
import subprocess
import sys


# Hugging Face file metadata at the revisions listed in docs/STAGE_002.md.
PROFILES = {
    "quiet": ("Qwen4-35B-A3B-Uncensored-Mirai-M", 31406873566, None),
    "inkling": ("trymirai/Inkling-2-Mini-M", 14966223860, None),
    "inkling-uncensored": ("Inkling-2-Mini-Uncensored-ZUN_q4", 14966223860, None),
    "mini": ("thinkingmachines/Inkling-2-Mini", 19526019168,
             "HF Inkling2Loop checkpoint; Uzu export required"),
    "base": ("thinkingmachines/Inkling-2-Mini-Base", 19526019168,
             "pretrained HF checkpoint; needs a separate Uzu export and raw completion protocol"),
    "strata": ("strata-engine/Qwen4-35B-A3B-Strata", 11489329152 + 11520226288,
               "Compact + PLE-Q4; no native .strata loader in this Uzu revision"),
}


def matches_inkling(config):
    # Mirai-M config at 24a59330: 24 physical layers, 48 scheduled steps.
    order = list(range(6)) + list(range(6, 18)) * 3 + list(range(18, 24))
    try:
        transformer = config["decoder_config"]["transformer_config"]
        return (config["type"] == "LanguageModelConfig"
                and config["token_codec_config"]["type"] == "ChatCodecConfig"
                and isinstance(transformer["layer_configs"], list)
                and len(transformer["layer_configs"]) == 24
                and transformer["layer_order"] == order)
    except (KeyError, TypeError):
        return False


GIB = 1024 ** 3
DISK_NGRAM = 11040212934  # Verified only for the local Mirai-M revision.
DRAFT_BYTES = 115622302


def available_bytes():
    try:
        vm = subprocess.check_output(["/usr/bin/vm_stat"], text=True, timeout=3,
                                     env={"LC_ALL": "C"}, stderr=subprocess.DEVNULL)
        pages = {k: v.strip().rstrip(".") for k, v in
                 (line.split(":", 1) for line in vm.splitlines() if ":" in line)}
        size = int(os.sysconf("SC_PAGE_SIZE"))
        return size * sum(int(pages["Pages " + key]) for key in ("free", "inactive", "speculative"))
    except (OSError, KeyError, ValueError, subprocess.SubprocessError):
        return None


def check_inkling(directory, config, engine):
    transformer = config["decoder_config"]["transformer_config"]
    if transformer["model_dim"] != 2304:
        raise ValueError("unexpected Inkling model width")
    with (directory / "model.safetensors").open("rb") as f:
        size = int.from_bytes(f.read(8), "little")
        if not 0 < size <= 8 * 1024 * 1024:
            raise ValueError("invalid safetensors header length")
        header = json.loads(f.read(size))
    for i, layer in enumerate(transformer["layer_configs"]):
        prefix = f"decoder.transformer.layers.{i}."
        mixer = layer["mixer"]
        body = mixer["body_config"]
        stacked = body["stacked_projection_config"]
        relative = stacked["relative_bias_config"]
        grouped = i % 6 == 5
        layout = "grouped_with_conv_taps" if grouped else "stacked_query_first"
        mode = "separate" if grouped else ("shared" if i else "partial")
        scaling = {"alpha": 0.1, "position_floor": 8192} if grouped else None
        conv = {"kernel_size": 4, "conv_config": {"has_biases": False}}
        if (stacked["layout"] != layout or mixer["connection_config"]["read_mode"] != mode
                or body["log_scaling_config"] != scaling or body["logit_soft_cap"] is not None
                or body["sliding_window_size"] != (None if grouped else 1024)
                or not (body["has_gate"] and body["has_sinks"] and body["is_causal"])
                or (body["num_heads"], relative["num_channels"], relative["extent"]) != (24, 16, 1024)
                or stacked["key_value_conv_config"] != conv
                or mixer["output_conv_config"] != conv or layer["mlp"]["output_conv_config"] != conv):
            raise ValueError(f"unsupported Inkling layout at layer {i}")
        expected = {
            "mixer.output_conv.weights": [2304, 4], "mlp.output_conv.weights": [2304, 4],
            "mixer.body.key_conv.weights": [1024, 4], "mixer.body.value_conv.weights": [1024, 4],
            "mixer.body.relative_profiles": [16, 1024],
        }
        projections = {"qkvg_projection": 6552 if grouped else 8600}
        if grouped:
            projections.update({"key_value_projections.0": 1056, "key_value_projections.1": 1056})
        for name, rows in projections.items():
            base = f"mixer.body.{name}.weights."
            expected[base + "quantized.weights"] = [rows, 2304]
            expected[base + "quantized.scales"] = [36, rows]
            expected[base + "incoherence_signs.input_signs"] = [2304]
        for name, shape in expected.items():
            if header.get(prefix + name, {}).get("shape") != shape:
                raise ValueError(f"unexpected tensor shape: {prefix}{name}")
    binary = shutil.which(engine)
    if binary:
        with open(binary, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
            if data.find(b"zun-inkling-v1") < 0:
                raise ValueError("engine lacks ZUN Inkling v1 support")


def inkling_memory_plan(config, available):
    transformer = config["decoder_config"]["transformer_config"]
    # LayerSchedule allocates a separate cache for every application of a layer.
    windows = []
    for physical in transformer["layer_order"]:
        layer = transformer["layer_configs"][physical]
        body = layer["mixer"]["body_config"]
        if (layer.get("kv_source_layer_index") is not None or body["is_kv_sharing"]
                or body["type"] != "AttentionConfig" or (body["num_groups"], body["head_dim"]) != (8, 128)):
            raise ValueError("unexpected attention layout")
        windows.append(body["sliding_window_size"])
    if windows.count(1024) != 40 or windows.count(None) != 8:
        raise ValueError("unexpected attention windows")
    weights = PROFILES["inkling"][1]
    rows = []
    for context in (4096, 32768, 65536, 131072):
        # All windows and contexts are multiples of Metal TILE_KEYS (32).
        keys = sum((window or context) + 4096 for window in windows)
        # Per step: 3 FP32 history rows for K, V and both sublayer outputs.
        history = len(windows) * 3 * (2 * 1024 + 2 * 2304) * 4
        kv = keys * 2 * 8 * (128 + 2) + history
        rows.append(memory_row(context, weights, kv, 0, available))
    return {"weights_gib": round(weights / GIB, 2), "window_steps": 40, "full_steps": 8,
            **memory_summary(rows, available)}


RESERVE = 3 * GIB  # Planning margin, not a measured runtime footprint.


def memory_row(context, weights, kv, index, available):
    needed = weights + kv + index + RESERVE
    return {"context": context, "kv_bytes": kv, "index_bytes": index,
            "budget_gib": round(needed / GIB, 2),
            "margin_gib": None if available is None else round((available - needed) / GIB, 2)}


def memory_summary(rows, available):
    return {"reserve_gib": RESERVE // GIB,
            "estimated_available_gib": None if available is None else round(available / GIB, 2),
            "scenarios": rows}


def memory_plan(config, available):
    # Mirror Metal KVLayout, attention/state.rs and IndexerCache::new.
    transformer = config["decoder_config"]["transformer_config"]
    bodies = [layer["mixer"]["body_config"] for layer in transformer["layer_configs"]]
    sparse = [b for b in bodies if b["type"] == "SparseAttentionConfig"]
    if (len(sparse) != 10 or sum(b["type"] == "DeltaNetConfig" for b in bodies) != 30
            or transformer.get("layer_order") is not None):
        raise ValueError("unexpected layer layout")
    weights = PROFILES["quiet"][1] - DISK_NGRAM + DRAFT_BYTES
    rows = []
    for context in (4096, 32768, 65536, 131072):
        kv = index = 0
        suffix = 4096
        keys = ((context + suffix + 31) // 32) * 32
        for body in sparse:
            attn, idx = body["attention_config"], body["indexer_config"]
            if (attn["num_groups"], attn["head_dim"], idx["compression_ratio"], idx["head_dim"]) != (2, 256, 4, 128):
                raise ValueError("unexpected attention dimensions")
            kv += 2 * keys * attn["num_groups"] * (attn["head_dim"] + 2)
            ratio, dim = idx["compression_ratio"], idx["head_dim"]
            index += (suffix + ratio - 1) * dim * 2 + (context // ratio + suffix) * (dim + 2)
        rows.append(memory_row(context, weights, kv, index, available))
    return {"weights_with_draft_gib": round(weights / GIB, 2), "disk_ngram_bytes": DISK_NGRAM,
            **memory_summary(rows, available)}


def check_quiet(directory, config, problems):
    try:
        layers = config["decoder_config"]["transformer_config"]["layer_configs"]
        draft = json.loads((directory / "speculator/config.json").read_text())
        encoding = json.loads((directory / "encoding.json").read_text())
        if not (config["type"] == "LanguageModelConfig"
                and config["token_codec_config"]["type"] == "ChatCodecConfig"
                and isinstance(layers, list) and len(layers) == 40
                and draft["type"] == "DFlashSpeculatorConfig"
                and isinstance(encoding, list) and encoding
                and all(item["name"] and item["type"] for item in encoding)):
            problems.append("expected Qwen4 chat, 40 layers, DFlash and encoding metadata")
    except (OSError, ValueError, TypeError, KeyError):
        problems.append("invalid Qwen4, encoding or draft metadata")
    if (directory / "speculator/model.safetensors").stat().st_size != DRAFT_BYTES:
        problems.append("unexpected DFlash checkpoint size")


def plan(root, engine, profile):
    repo, size, blocker = PROFILES[profile]
    directory = root / repo.split("/")[-1]
    problems = []
    memory = None
    quiet = profile == "quiet"
    if blocker:
        problems.append(blocker)
    else:
        files = ("config.json", "tokenizer.json", "model.safetensors")
        if profile == "inkling-uncensored":
            files += ("encoding.json",)
            if (directory / "speculator").exists():
                problems.append("unexpected speculator; DFlare unsupported")
        if quiet:
            files += ("encoding.json", "speculator/config.json", "speculator/model.safetensors",
                      "speculator/shapes.json")
        missing = [name for name in files if not (directory / name).is_file()]
        if missing:
            problems.append("missing files: " + ", ".join(missing))
        else:
            if (directory / "model.safetensors").stat().st_size != size:
                problems.append("unexpected checkpoint size; check revision")
            try:
                config = json.loads((directory / "config.json").read_text())
                if quiet:
                    check_quiet(directory, config, problems)
                elif not matches_inkling(config):
                    problems.append("expected Inkling Mini-M chat config with 24 layers and 48 steps")
                elif profile == "inkling-uncensored":
                    encoding = json.loads((directory / "encoding.json").read_text())
                    if encoding != [{"type": "hanashi", "name": "inkling-2-mini"}]:
                        problems.append("unexpected Inkling chat encoding")
                if not problems:
                    try:
                        estimate = memory_plan if quiet else inkling_memory_plan
                        memory = estimate(config, available_bytes())
                        if not quiet:
                            check_inkling(directory, config, engine)
                        margin = memory["scenarios"][0]["margin_gib"]
                        if margin is None or margin <= 0:
                            problems.append("insufficient or unknown estimated memory for 4K with reserve")
                    except ValueError as exc:
                        problems.append(str(exc))
                    except (KeyError, TypeError, AttributeError):
                        problems.append("unsupported memory layout")
            except (OSError, ValueError):
                problems.append("unreadable configuration or encoding")
    if quiet and not os.getenv("ZUN_ENGINE"):
        problems.append("set ZUN_ENGINE to a local build supporting --zun-quiet")
    if not shutil.which(engine):
        problems.append("engine missing or not executable")
    return {
        "status": "BLOCKED" if problems else "PREFLIGHT_OK",
        "model": repo,
        **({"quantization": "NVFP4 + INT4, attention INT8", "base": PROFILES["inkling"][0]}
           if profile == "inkling-uncensored" else {}),
        "directory": str(directory),
        "target_bytes": size,
        "engine": engine,
        "contexts": [] if blocker else [1024, 4096],
        "draft": "DFlash" if quiet else ("off" if not blocker else None),
        "memory_estimate": memory,
        **({"server": "127.0.0.1:8003", "prefix_cache": True,
            "unchecked": ["engine flags and Metal support", "live sensors", "actual memory footprint"]} if quiet else {}),
        "problems": problems,
    }


if __name__ == "__main__":
    key = sys.argv[3] if len(sys.argv) > 3 else "inkling"
    key = next((name for name, (repo, _, _) in PROFILES.items() if repo == key), key)
    if key not in PROFILES:
        sys.exit("Unknown profile: " + key)
    result = plan(Path(sys.argv[1]), sys.argv[2], key)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    sys.exit(1 if result["problems"] else 0)
