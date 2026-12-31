"""Optional sentence retrieval in the network-isolated memory relay.

No downloads, remote model code, writes to the ledger or persistence of text.
All search results are hints; memory.recall re-authorizes each row against SQLite.
"""
from contextlib import closing
import hashlib
import logging
import os
from pathlib import Path
import sqlite3
import threading
import time

from .memory_rules import sensitive, sanitize
from .memory import epoch

_MODEL = "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc"
_GRAPH = "a14cd4867146707221a3406c58780bec78fcbd0813d3896363f899af9366df71"
_WEIGHTS = "d97889530b6e5d3cdedf5682ef5c66e1e4a8206f2ceb5a05f8c809d5f43f4a66"
_TOKENS = "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26"
_LIMIT = 1536
_BATCH = 32
_DIMS = 512
_MIB = 1 << 20
_LOG = logging.getLogger(__name__)


def _cache_credit(path, current, maximum):
    """Bound the startup allowance for clean pages, even under early reclaim."""
    stats = dict(row.split() for row in (path / "memory.stat").read_text().splitlines())
    inactive = int(stats.get("inactive_file", 0))
    dirty = int(stats.get("file_dirty", 0)) + int(stats.get("file_writeback", 0))
    limit = 8 * _MIB
    clean = inactive
    if "file" in stats:
        mapped = int(stats.get("file_mapped", 0))
        shared = int(stats.get("shmem", 0))
        unmapped = int(stats["file"]) - shared - mapped
        high = (path / "memory.high").read_text().strip() if (path / "memory.high").exists() else "max"
        margin = 0 if high == "max" else maximum - int(high)
        clean = unmapped if margin >= 24 * _MIB else min(inactive, unmapped)
        # With swap disabled, cold imports and vocabulary validation can be
        # charged here in addition to the Python heap. Keep at least half the
        # high-to-max gap in reserve. Never borrow from anonymous/kernel pages.
        required = {"anon", "kernel", "file_dirty", "file_writeback", "shmem", "file_mapped"}
        if (margin >= 24 * _MIB and required.issubset(stats)
                and (path / "memory.swap.max").is_file()
                and (path / "memory.swap.max").read_text().strip() == "0"):
            protected = int(stats["anon"]) + int(stats["kernel"]) + shared + mapped
            clean = min(clean, current - protected)
            limit = min(16 * _MIB, margin // 2)
    return max(0, min(limit, clean - dirty))


def _pressure(*, starting=False, proc=Path("/proc"), cgroups=Path("/sys/fs/cgroup")):
    """Keep a reserve for both the host and the relay without changing either limit."""
    try:
        free = next(int(row.split()[1]) for row in (proc / "meminfo").read_text().splitlines()
                    if row.startswith("MemAvailable:"))
        if free < (224 if starting else 112) * 1024:
            return True
        group = next(row[3:] for row in (proc / "self/cgroup").read_text().splitlines()
                     if row.startswith("0::"))
        path = cgroups / group.lstrip("/")
        if ".." in path.parts:
            return False
        maximum = (path / "memory.max").read_text().strip()
        if maximum == "max":
            return False
        current = int((path / "memory.current").read_text())
        if starting:
            try:
                current -= _cache_credit(path, current, int(maximum))
            except (OSError, ValueError):
                pass
        return int(maximum) - current < (120 if starting else 9) * _MIB
    except (OSError, StopIteration, ValueError, IndexError):
        # Portable offline tests and non-Linux deployments may not expose cgroup v2.
        return False


def _verify(path, expected):
    if not path.is_absolute() or path.is_symlink() or path.stat().st_size > 26_000_000:
        raise ValueError("invalid local model")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(65536), b""):
            digest.update(chunk)
    if digest.hexdigest() != expected:
        raise ValueError("unexpected local model version")


class SentenceModel:
    def __init__(self, folder):
        folder = Path(folder)
        model, tokenizer = folder / "sentence.onnx", folder / "tokenizer.json"
        mapped = model.exists() or (folder / "sentence.bin").exists()
        if mapped:
            # Verify both the graph (including its fixed external file name) and its tensors.
            _verify(model, _GRAPH)
            _verify(folder / "sentence.bin", _WEIGHTS)
        else:
            model = folder / "model_quantized.onnx"
            _verify(model, _MODEL)
        _verify(tokenizer, _TOKENS)
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.np = np
        settings = ort.SessionOptions()
        settings.intra_op_num_threads = settings.inter_op_num_threads = 1
        settings.enable_cpu_mem_arena = False
        settings.enable_mem_pattern = False
        settings.add_session_config_entry("session.intra_op.allow_spinning", "0")
        if mapped:
            settings.add_session_config_entry("session.disable_prepacking", "1")
        self.encoder = ort.InferenceSession(str(model), settings, providers=["CPUExecutionProvider"])
        self.tokens = Tokenizer.from_file(str(tokenizer))
        self.tokens.enable_truncation(96)

    def __call__(self, text):
        np = self.np
        ids = np.array([self.tokens.encode(text[:512]).ids], dtype=np.int64)
        result, = self.encoder.run(["last_hidden_state"], {
            "input_ids": ids, "attention_mask": np.ones_like(ids), "token_type_ids": np.zeros_like(ids)})
        vector = result[0, 0, :]
        return vector / max(1e-8, float(np.linalg.norm(vector)))


class LocalIndex:
    """One account, a bounded in-memory projection and an epoch barrier for revocations."""
    def __init__(self, account, model, *, pressure=None):
        self.account = account
        self.model = model
        self._guard = threading.Lock()
        self._cpu = threading.Lock()
        self._pending = threading.Event()
        self._closing = threading.Event()
        self._matrix = model.np.zeros((_LIMIT, _DIMS), dtype="float32")
        self._rows = {}
        self._epoch = None
        self._worker = None
        self._pressure = pressure
        self._last_probe = 0.0

    def _shed(self):
        if self._closing.is_set():
            return True
        if not self._pressure or time.monotonic() - self._last_probe < 1:
            return False
        self._last_probe = time.monotonic()
        if not self._pressure():
            return False
        self._closing.set()
        self._pending.set()
        # The warm-up worker is the sole caller. Wait only for an in-flight encoder call.
        with self._cpu, self._guard:
            self._reset(None)
            self.model = self._matrix = None
        _LOG.warning("PA sentence index released due to memory pressure; lightweight recall active")
        return True

    def _reset(self, value):
        self._rows.clear()
        if self._matrix is not None:
            self._matrix.fill(0)
        self._epoch = value

    def refresh(self, db, now):
        """One small batch per turn. No transaction or file lock during inference."""
        if self._shed():
            return False
        value = epoch(db, self.account)
        rows = db.execute("""SELECT f.id,f.revision FROM pa_mem_facts f JOIN pa_mem_sources s
            USING(account,source_id) WHERE f.account=? AND s.role='user'
            AND (s.blocked=0 OR f.revision>1) AND f.expires IS NULL
            AND f.valid_from<=? AND (f.valid_to IS NULL OR f.valid_to>?)
            AND f.slot NOT LIKE 'style:%' AND f.slot NOT LIKE 'format:%'
            ORDER BY f.valid_from DESC,f.rowid DESC LIMIT ?""",
            (self.account, now, now, _LIMIT)).fetchall()
        current = {tuple(row) for row in rows}
        with self._guard:
            if value != self._epoch:
                self._reset(value)
            for key in self._rows.keys() - current:
                idx = self._rows.pop(key)
                self._matrix[idx].fill(0)
            missing = [tuple(r) for r in rows if tuple(r) not in self._rows]
            available = iter(sorted(set(range(_LIMIT)) - set(self._rows.values())))
        for key in missing[:_BATCH]:
            if self._shed():
                return False
            row = db.execute("""SELECT f.text FROM pa_mem_facts f JOIN pa_mem_sources s
                USING(account,source_id) WHERE f.account=? AND f.id=? AND f.revision=?
                AND (s.blocked=0 OR f.revision>1) AND s.role='user'""", (self.account, *key)).fetchone()
            if not row:
                continue
            vec = None
            if sanitize(row[0]) and not sensitive(row[0]):
                with self._cpu:
                    vec = self.model(row[0])
            with self._guard:
                if self._closing.is_set() or self._epoch != value:
                    return True
                idx = self._rows[key] = next(available)
                if vec is not None:
                    self._matrix[idx] = vec
        return len(missing) > _BATCH

    def search(self, account, value, query):
        if account != self.account or self._closing.is_set():
            return {}
        with self._guard:
            if self._closing.is_set():
                return {}
            if value != self._epoch:
                self._reset(value)
                self._pending.set()
                return {}
            if not self._rows:
                return {}
        if not self._cpu.acquire(timeout=.006):
            return {}
        try:
            if self._closing.is_set():
                return {}
            vector = self.model(query)
        finally:
            self._cpu.release()
        with self._guard:
            if self._closing.is_set() or value != self._epoch:
                return {}
            # Sum directly to avoid spawning BLAS worker threads for a small matrix.
            sims = self.model.np.einsum("ij,j->i", self._matrix, vector)
            hits = [(key, float(sims[index])) for key, index in self._rows.items() if sims[index] >= .38]
        return dict(sorted(hits, key=lambda pair: -pair[1])[:24])

    def start(self, database):
        uri = Path(database).as_uri() + "?mode=ro"

        def warm():
            logged = False
            while not self._closing.is_set():
                self._pending.clear()
                try:
                    with closing(sqlite3.connect(uri, uri=True, timeout=.025)) as db:
                        version = db.execute("PRAGMA data_version").fetchone()
                        more = self.refresh(db, time.time())
                        if not more and not logged and not self._closing.is_set():
                            _LOG.info("PA sentence index ready")
                            logged = True
                        if not more:
                            # Observe commits even if no previous query used the index. The
                            # connection holds no read transaction between these tiny checks.
                            for _ in range(60):
                                if self._closing.is_set() or self._pending.wait(.5) or self._shed():
                                    break
                                if db.execute("PRAGMA data_version").fetchone() != version:
                                    break
                except Exception:
                    # Availability of this optional accelerator never controls the clock or authorization.
                    self._closing.wait(2)
                    continue
                self._closing.wait(.2)

        self._worker = threading.Thread(target=warm, daemon=True, name="local-memory-index")
        self._worker.start()
        return self

    def prime(self):
        """Load inference and ordinary lookup paths before offering the optional index."""
        from . import memory
        from .context import compose

        query = "我之前把蓝围巾放在哪里？"
        vector = self.model(query)
        self.model.np.einsum("ij,j->i", self._matrix, vector)
        # With a low cgroup ceiling, importing native libraries can evict Python
        # pages and dictionary blocks. A throwaway database exercises those paths
        # without opening the user's ledger or adding any rows to the real index.
        with closing(sqlite3.connect(":memory:")) as scratch:
            scratch.row_factory = sqlite3.Row
            memory.initialize(scratch)
            at = "2026-01-01T08:00:00+08:00"
            memory.ingest(scratch, "warm", "a", "w", "user", "我把蓝围巾放在门口的木柜里。", at)
            compose(memory.recall(scratch, "warm", query, at), ())

    def close(self):
        self._closing.set()
        self._pending.set()
        if self._worker:
            self._worker.join(1)
        with self._guard:
            self._reset(None)


def configured(database, account):
    location = os.environ.get("PA_SENTENCE_MODEL")
    if not location:
        return None
    if _pressure(starting=True):
        _LOG.warning("PA insufficient memory for sentence index; lightweight recall active")
        return None
    try:
        index = LocalIndex(account, SentenceModel(location), pressure=_pressure)
        index.prime()
        if index._shed():
            return None
        return index.start(database)
    except Exception:
        _LOG.warning("PA sentence index unavailable; lightweight recall active")
        return None


class BackgroundIndex:
    """Make the Unix socket usable while native libraries and model weights are loading."""

    def __init__(self, database, account):
        self._guard = threading.Lock()
        self._closed = False
        self._loaded = threading.Event()
        self.index = None

        def load():
            try:
                result = configured(database, account)
                with self._guard:
                    if not self._closed:
                        self.index = result
                        return
                if result is not None:
                    result.close()
            finally:
                self._loaded.set()

        threading.Thread(target=load, name="load-local-memory", daemon=True).start()

    def search(self, account, value, query):
        with self._guard:
            index = self.index
        return index.search(account, value, query) if index is not None else {}

    def close(self):
        with self._guard:
            self._closed = True
            index, self.index = self.index, None
        if index is not None:
            index.close()
        self._loaded.wait(1)
