"""Offline, revision-pinned Inkling Mini-M LoRA conversion. No inference or remote code."""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

os.environ["VECLIB_MAXIMUM_THREADS"] = "1"
os.environ["OPENBLAS_NUM_THREADS"] = "1"
import numpy as np


ROOT = Path.home() / "Models"
BASE = ROOT / "Inkling-2-Mini-M"
SOURCE = BASE / "model.safetensors"
ADAPTER = ROOT / "Inkling-2-Mini-Uncensored-LoRA/adapter_model.safetensors"
DEST = ROOT / "Inkling-2-Mini-Uncensored-ZUN_q4"
BASE_HASH = "b23ed6ff4ad6c7eddeed31c9eabe84ba07989236e357801403f0a266b4599442"
ADAPTER_HASH = "c67b9d8d18c4a916440eafaf57a42f1510bc00562f52c8a0a29f8f417ed41443"
COMPANIONS = {
    "config.json": "3bf99d7b80b8c5b7c4a1efd60c1c55354e049b93",
    "tokenizer.json": "c1706446496c8717a6e503ff4a5665dd86e31daa90ac042bd20935eeae023b0f",
    "LICENSE": "d645695673349e3947e8e5ae42332d0ac3164cd7",
}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def pressure():
    require(subprocess.check_output(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"]).strip() == b"1",
            "memory pressure elevated")


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as f:
        for i, block in enumerate(iter(lambda: f.read(2**20), b"")):
            if i % 64 == 0:
                pressure()
            sha.update(block)
    return sha.hexdigest()


def verify_companions(directory):
    for name, expected in COMPANIONS.items():
        path = directory / name
        require(path.is_file() and not path.is_symlink(), name)
        if len(expected) == 40:
            data = path.read_bytes()
            checksum = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        else:
            checksum = digest(path)
        require(checksum == expected, "companion revision mismatch: " + name)


class Tensors:
    def __init__(self, path):
        self.path = path
        with path.open("rb") as f:
            size = int.from_bytes(f.read(8), "little")
            require(0 < size < 4_000_000, "invalid header")
            self.header = json.loads(f.read(size))
            self.start = f.tell()
        self.metadata = self.header.pop("__metadata__")
        end = 0
        for a, b in sorted(t["data_offsets"] for t in self.header.values()):
            require(a == end and b >= a, "invalid tensor offsets")
            end = b
        require(end + self.start == path.stat().st_size, "invalid file size")

    def read(self, key, kind, shape):
        t = self.header[key]
        a, b = t["data_offsets"]
        require(t["dtype"] == kind and tuple(t["shape"]) == shape, key)
        with self.path.open("rb") as f:
            f.seek(self.start + a)
            raw = f.read(b - a)
        arr = np.frombuffer(raw, {"F32": "<f4", "I32": "<i4", "U8": "u1", "BF16": "<u2"}[kind]).reshape(shape)
        if kind == "BF16":
            arr = (arr.astype("<u4") << 16).view("<f4")
        require(np.isfinite(arr).all(), key)
        return arr


def rotate(x, signs):
    # Uzu input basis H D; inverse output basis is D H.
    require(np.all(np.abs(signs) == 1), "invalid RHT factors")
    y = (x * signs.astype("f")).copy(order="C")
    for step in (1, 2, 4, 8, 16):
        z = y.reshape(-1, 2, step)
        a, b = z[:, 0].copy(), z[:, 1].copy()
        z[:, 0], z[:, 1] = a + b, a - b
    return y / np.float32(32**0.5)


def norm(x):
    return float(np.sqrt(np.sum(x * x, dtype=np.float64)))


def convert(base, adapter, i):
    prefix = f"decoder.transformer.layers.{i}.mixer.body.out_projection.weights."
    key = prefix + "quantized.weights"
    spec = json.loads(base.metadata[prefix + "spec"])
    require(spec["quantization_spec"] == dict(type="IntSpec", bits=8, group_size=64,
                                               is_symmetric=True, layout="output_input"), key)
    require(spec["incoherence_spec"] == dict(type="HadamardSpec", block_size=32, processing_mode="input_output"), key)
    lora = f"base_model.model.model.llm.layers.{i}.attn.wo_ud."
    a = rotate(adapter.read(lora + "lora_A.weight", "F32", (2, 3072)),
               base.read(prefix + "incoherence_signs.input_signs", "I32", (3072,)))
    b = rotate(adapter.read(lora + "lora_B.weight", "F32", (2304, 2)).T,
               base.read(prefix + "incoherence_signs.output_signs", "I32", (2304,))).T
    strength = 2.5 if 6 <= i <= 17 else 4.0
    q = -b / strength
    require(np.allclose(q.T @ q, np.eye(2), atol=1e-4), "unexpected LoRA basis")
    codes = base.read(key, "U8", (2304, 3072))
    scales = base.read(prefix + "quantized.scales", "BF16", (48, 2304)).T
    require(np.all(scales > 0), "invalid scales")
    delta = b @ a
    projected = np.empty_like(a)
    target = -strength * a
    result = np.empty_like(codes)
    error2 = 0.
    baseline2 = 0.
    # Work in column slices. Correct rounding only in the two edited directions.
    for col in range(0, 3072, 256):
        pressure()
        sl = slice(col, col + 256)
        scale = np.repeat(scales[:, col // 64:col // 64 + 4], 64, axis=1)
        old = codes[:, sl].astype("f")
        projected[:, sl] = q.T @ ((old - 128) * scale)
        wanted = delta[:, sl]
        update = wanted.copy()
        best = np.full(256, np.inf)
        chosen = np.empty_like(old)
        for iteration in range(4):
            candidate = np.clip(np.rint(old + update / scale), 0, 255)
            residual = target[:, sl] - q.T @ ((candidate - old) * scale)
            loss = np.sum(residual**2, axis=0)
            if iteration == 0:
                baseline2 += np.sum(loss, dtype=np.float64)
            better = loss < best
            chosen[:, better] = candidate[:, better]
            best[better] = loss[better]
            update += q @ residual
        result[:, sl] = chosen
        error2 += norm((chosen - old) * scale - wanted)**2
    # Independent check: A was made as Q^T W from the unquantized source.
    mismatch = norm(projected - a) / norm(a)
    change = (result.astype("f") - codes) * np.repeat(scales, 64, axis=1)
    realized = q.T @ change
    residual = norm(realized - target) / norm(target)
    baseline = np.sqrt(baseline2) / norm(target)
    alignment = np.sum(realized * target, dtype=np.float64) / norm(target)**2
    off = np.sqrt(max(0., error2 - (residual * norm(target))**2)) / norm((codes.astype("f") - 128) * np.repeat(scales, 64, axis=1))
    print(f"layer {i:02} source_error={mismatch:.5f} naive_error={baseline:.5f} "
          f"projection_error={residual:.5f} alignment={alignment:.5f} offaxis/weight={off:.5f}", flush=True)
    require(mismatch < .1 and residual < .05 and off < .03, "projection audit failed")
    return key, result


def clone(source, dest):
    fn = ctypes.CDLL(None, use_errno=True).clonefile
    if fn(os.fsencode(source), os.fsencode(dest), 0):
        raise OSError(ctypes.get_errno(), "APFS clone failed")


def verify(base, dest, changes):
    # Hash the original file and compare every unmodified byte, including the header.
    sha = hashlib.sha256()
    original = hashlib.sha256()
    with base.path.open("rb") as src, dest.open("rb") as out:
        def compare(end, expected=None):
            while src.tell() < end:
                if src.tell() % (64 << 20) < 2**20:
                    pressure()
                before = src.read(min(2**20, end - src.tell()))
                after = out.read(len(before))
                require(before and len(after) == len(before), "truncated model")
                original.update(before)
                sha.update(after)
                if expected is None:
                    require(before == after, "unexpected modification")
                else:
                    expected.update(after)
        for start, end, checksum in sorted(changes):
            compare(start)
            edited = hashlib.sha256()
            compare(end, edited)
            require(edited.digest() == checksum, "changed tensor mismatch")
        compare(base.path.stat().st_size)
        require(not out.read(1) and original.hexdigest() == BASE_HASH, "source or length mismatch")
    print("verified", len(base.header), "tensors; edited", len(changes), "sha256", sha.hexdigest())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--build", action="store_true", help="create a separate APFS clone after audit")
    build = parser.parse_args().build
    pressure()
    require(not build or not DEST.exists(), "destination exists")
    verify_companions(BASE)
    require(digest(ADAPTER) == ADAPTER_HASH and digest(SOURCE) == BASE_HASH, "revision mismatch")
    base, adapter = Tensors(SOURCE), Tensors(ADAPTER)
    require(len(adapter.header) == 40 and len(base.header) == 787, "unexpected tensor count")
    with tempfile.TemporaryDirectory(dir=ROOT, prefix=".inkling-") as tmp:
        stage = Path(tmp) / DEST.name
        stage.mkdir(mode=0o700)
        path = stage / SOURCE.name
        if build:
            clone(SOURCE, path)
        changes = []
        for i in range(4, 24):
            key, result = convert(base, adapter, i)
            if build:
                a, b = base.header[key]["data_offsets"]
                require(result.nbytes == b - a, key)
                with path.open("r+b") as out:
                    out.seek(base.start + a)
                    out.write(result)
                changes.append((base.start + a, base.start + b, hashlib.sha256(result).digest()))
        if build:
            verify(base, path, changes)
            for name in COMPANIONS:
                clone(BASE / name, stage / name)
            verify_companions(stage)
            # DFlare is unsupported by this Uzu revision; do not attach the draft.
            (stage / "encoding.json").write_text('[{"type":"hanashi","name":"inkling-2-mini"}]\n')
            require(not DEST.exists(), "destination exists")
            stage.rename(DEST)


if __name__ == "__main__":
    main()
