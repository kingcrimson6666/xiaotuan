"""Offline packaging for the optional, pinned Chinese encoder. See docs/assistant-memory.md."""
import argparse
import hashlib
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from assistant.local_encoder import _MODEL, _verify  # noqa: E402


def pack(source, output):
    import onnx
    from onnx.external_data_helper import set_external_data

    _verify(source, _MODEL)
    model = onnx.load(str(source), load_external_data=False)
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    graph, weights = output / "sentence.onnx", output / "sentence.bin"
    reference = {t.name: t.raw_data for t in model.graph.initializer}
    with weights.open("xb") as stream:
        for tensor in model.graph.initializer:
            data = tensor.raw_data
            if len(data) < 65536:
                continue
            # Fixed file name and aligned offsets on both Windows and Linux.
            stream.write(b"\x00" * (-stream.tell() % 65536))
            set_external_data(tensor, location=weights.name, offset=stream.tell(), length=len(data))
            stream.write(data)
            tensor.ClearField("raw_data")
    with graph.open("xb") as stream:
        stream.write(model.SerializeToString(deterministic=True))
    restored = onnx.load(str(graph))
    if {t.name: t.raw_data for t in restored.graph.initializer} != reference:
        raise ValueError("ONNX tensor round-trip mismatch")
    for path in (graph, weights):
        print(path.name, path.stat().st_size, hashlib.sha256(path.read_bytes()).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    options = parser.parse_args()
    pack(options.source.resolve(strict=True), options.output)
