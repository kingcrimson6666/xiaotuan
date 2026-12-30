"""Build an optional read-only Chinese vocabulary. No network or application data access.

See docs/assistant-memory.md for pinned public inputs and their licenses.
Runtime code only uses Python's standard library and a verified immutable database.
"""
import argparse
import hashlib
import os
from pathlib import Path
import re
import sqlite3

FILES = {
    "dict.txt": "7197c3211ddd98962b036cdf40324d1ea2bfaa12bd028e68faa70111a88e12a8",
    "LICENSE": "18ba0984839f85853b29fadaf992f7dba8fd0ca0fbeae34de2b8735222dc7a37",
    "model_quantized.onnx": "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc",
    "tokenizer.json": "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26",
}
DIMS = 128


def vocabulary(folder):
    words = []
    for line in (folder / "dict.txt").read_text(encoding="utf-8").splitlines():
        word, freq, *tag = line.strip().split()
        if not re.fullmatch(r"[\u3400-\u9fff]{2,4}", word):
            continue
        if tag and tag[0] in ("nr", "nrfg", "nrt", "nz", "u", "r", "p", "c", "d", "m", "t"):
            continue
        words.append((-int(freq), word))
    return sorted(set(w for _, w in sorted(words)[:42000]))


def encode(folder, words):
    # Build dependency imports are never needed by the relay or the product service.
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
    tokenizer.enable_padding()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    session = ort.InferenceSession(str(folder / "model_quantized.onnx"), options,
                                   providers=["CPUExecutionProvider"])
    batches = []
    for index in range(0, len(words), 64):
        tokens = tokenizer.encode_batch(words[index:index + 64])
        ids = np.asarray([x.ids for x in tokens], dtype=np.int64)
        mask = np.asarray([x.attention_mask for x in tokens], dtype=np.int64)
        out, = session.run(["last_hidden_state"], {
            "input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)
        })
        batches.append(out[:, 0, :].copy())
    matrix = np.concatenate(batches, axis=0)
    matrix /= np.maximum(1e-9, np.linalg.norm(matrix, axis=1, keepdims=True))
    matrix -= matrix.mean(axis=0, keepdims=True)
    # Keep the strongest non-global components, quantize only after projecting.
    _, axes = np.linalg.eigh(matrix.T @ matrix)
    basis = axes[:, -(DIMS + 2):-2]
    signs = np.sign(basis[np.abs(basis).argmax(axis=0), np.arange(DIMS)])
    vectors = matrix @ (basis * signs)
    vectors /= np.maximum(1e-9, np.linalg.norm(vectors, axis=1, keepdims=True))
    return np.rint(vectors * 127).clip(-127, 127).astype("int8")


def build(folder, target):
    for name, checksum in FILES.items():
        if hashlib.sha256((folder / name).read_bytes()).hexdigest() != checksum:
            raise ValueError("Unexpected public build input: " + name)
    if target.exists():
        raise FileExistsError(target)
    words = vocabulary(folder)
    vectors = encode(folder, words)
    with target.open("xb"):
        pass
    db = sqlite3.connect(target)
    try:
        with db:
            db.execute("CREATE TABLE word(token TEXT PRIMARY KEY, vec BLOB NOT NULL) WITHOUT ROWID")
            db.execute("CREATE TABLE metadata(name TEXT PRIMARY KEY, value TEXT NOT NULL)")
            db.executemany("INSERT INTO metadata VALUES(?,?)", [
                ("format", "xt-word-v1"), ("dimensions", str(DIMS)),
                ("vocabulary", "fxsjy/jieba 67fa2e36e72f69d9134b8a1037b83fbb070b9775"),
                ("vocabulary_license", (folder / "LICENSE").read_text(encoding="utf-8")),
                ("teacher", "BAAI/bge-small-zh-v1.5 via Xenova 75c43b069aac4d136ba6bc1122f995fedcfd2781"),
            ])
            db.executemany("INSERT INTO word VALUES(?,?)",
                           ((word, row.tobytes()) for word, row in zip(words, vectors)))
        db.execute("VACUUM")
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError("Invalid vector table")
    finally:
        db.close()
    print("words", len(words), "bytes", target.stat().st_size,
          "sha256", hashlib.sha256(target.read_bytes()).hexdigest())


if __name__ == "__main__":
    for key in ("OMP_NUM_THREADS", "RAYON_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ[key] = "1"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(args.inputs, args.output)
