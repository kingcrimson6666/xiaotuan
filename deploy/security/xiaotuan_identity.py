"""Seed an explicitly selected, private Xiaotuan Hermes profile as its owner."""
import argparse
import hashlib
import os
from pathlib import Path
import stat
import tempfile


TEMPLATE = Path(__file__).with_name("xiaotuan-soul.md")
# Reviewed SOUL.md shipped with the matching Hermes release. Unknown files
# (including other upstream releases) belong to the operator.
UPSTREAM_SHA256 = "36c1f5a2e92cd1d018311eaf4c8f1e8886672eae78212e033c681d0e3d5d506f"


def _validate(path, directory=False):
    info = path.lstat()
    if directory:
        safe = stat.S_ISDIR(info.st_mode)
    else:
        safe = stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if not safe or (os.name == "posix" and
                    (info.st_uid != os.geteuid() or info.st_mode & 0o077)):
        raise ValueError("expected a private profile owned by the runtime account")
    return info


def install_identity(home: Path, *, apply=False):
    if not home.is_absolute() or home.name != "hermes" or home.resolve(strict=True) != home:
        raise ValueError("use an explicit, real Xiaotuan runtime directory ending in /hermes")
    _validate(home, directory=True)
    target = home / "SOUL.md"
    content = TEMPLATE.read_text(encoding="utf-8").encode("utf-8")
    if not content.startswith("你是小团（Xiaotuan）".encode()):
        raise ValueError("invalid Xiaotuan identity template")
    try:
        previous = _validate(target)
    except FileNotFoundError:
        previous = None
    if previous is not None:
        original = target.read_bytes()
        if original == content:
            return "current"
        if hashlib.sha256(original).hexdigest() != UPSTREAM_SHA256:
            raise ValueError("custom or unknown SOUL.md preserved")
    if not apply:
        return "replace-default" if previous else "create"

    fd, name = tempfile.mkstemp(dir=home, prefix=".soul-")
    staged = Path(name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        if previous is None:
            os.link(staged, target)  # Never replace a concurrent first install.
        else:
            # Reading the default may itself advance atime. Compare the file
            # identity and bytes, not volatile read timestamps.
            if not os.path.samestat(_validate(target), previous) or target.read_bytes() != original:
                raise ValueError("SOUL.md changed during installation")
            os.replace(staged, target)
    finally:
        staged.unlink(missing_ok=True)
    return "installed"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--apply", action="store_true", help="Install after checking the profile")
    args = parser.parse_args()
    print(install_identity(args.home, apply=args.apply))
