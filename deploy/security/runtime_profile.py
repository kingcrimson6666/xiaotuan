"""Build an immutable registry overlay for the exact audited Hermes release."""
import ast
import hashlib
from pathlib import Path
import shutil

from .example_layout import HERMES_SOURCE, HERMES_TARGET

HERMES = Path(HERMES_SOURCE)
PIN = "6589558de2ccc474d7668315ba98f121f5084ec7ff504b61e6ab96c16c856942"
NAMES = ("pa_read_file", "pa_create_report", "pa_read_source", "pa_python", "pa_weekly",
         "pa_script", "pa_skill", "pa_mcp_profile", "pa_mcp_actions")


def registry_source(raw, *, owner_tools=False):
    if hashlib.sha256(raw).hexdigest() != PIN:
        raise ValueError("unreviewed Hermes tool registry")
    lines = raw.decode("utf-8").splitlines(keepends=True)
    module = ast.parse(raw)
    registry = next(n for n in module.body if isinstance(n, ast.ClassDef) and n.name=="ToolRegistry")
    register = next(n for n in registry.body if isinstance(n, ast.FunctionDef) and n.name=="register")
    modules = next(n for n in module.body if isinstance(n, ast.AnnAssign) and
                   isinstance(n.target, ast.Name) and n.target.id=="_TOOL_MODULES")
    # Restrict import-time discovery as well as explicit registrations from
    # modules imported for other Hermes functionality. Keep core checks intact.
    names=NAMES
    if owner_tools:
        from security.tool_protocol import NATIVE_TOOLS
        names+=NATIVE_TOOLS
    guard = (f"        if toolset != 'pa_safe' or name not in {names!r}:\n"
             "            return None\n")
    lines.insert(register.body[0].end_lineno, guard)
    lines[modules.lineno-1:modules.end_lineno]=["_TOOL_MODULES: tuple[str, ...] = ()\n"]
    text = "".join(lines)
    compile(text, "managed_registry.py", "exec")
    return text


def prepare(directory):
    directory=Path(directory)
    if directory.exists():
        raise FileExistsError(directory)
    directory.mkdir(mode=0o755)
    directory.chmod(0o755)
    derived=directory/"registry.py"
    derived.write_text(registry_source((HERMES/"tools/registry.py").read_bytes()), encoding="utf-8")
    derived.chmod(0o644)
    plugins=directory/"bundled"
    for part in ("model-providers/custom", "security-guidance"):
        src=HERMES/"plugins"/part
        if not src.is_dir() or any(p.is_symlink() for p in src.rglob("*")):
            raise ValueError("unexpected plugin layout")
        shutil.copytree(src,plugins/part,ignore=shutil.ignore_patterns("__pycache__","*.pyc"))
    for p in (plugins,*plugins.rglob("*")):
        p.chmod(0o755 if p.is_dir() else 0o644)


def mounts(directory):
    return f"{directory}/registry.py:{HERMES_TARGET}/tools/registry.py {directory}/bundled:/opt/pa-bundled"
