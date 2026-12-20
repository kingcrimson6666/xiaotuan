"""Only the deployment can install a skill. A skill cannot enlarge the turn grant."""
from functools import lru_cache
from pathlib import Path

from .contracts import SecurityError

ROOT = Path(__file__).resolve().parents[1] / "deploy" / "skills"
SKILLS = {"meeting-followup": "pa_mcp_actions", "table-audit": "pa_mcp_profile"}


@lru_cache(maxsize=8)
def recipe(name):
    if name not in SKILLS:
        raise SecurityError(403, "技能未登记")
    folder = ROOT / name
    path = folder / "SKILL.md"
    if folder.is_symlink() or path.is_symlink() or not path.is_file() or path.stat().st_size > 2048:
        raise SecurityError(503, "技能定义不完整")
    parts = path.read_text("utf-8").split("---\n")
    if len(parts) != 3 or parts[0] or not parts[2].strip():
        raise SecurityError(503, "技能定义无效")
    header = parts[1].splitlines()
    if (len(header) != 3 or header[0] != "name: " + name
            or not header[1].startswith("description: ") or header[2] != "tool: " + SKILLS[name]):
        raise SecurityError(503, "技能参数与已授权工具不一致")
    return SKILLS[name], parts[2].strip()


def resolve(name, scope):
    tool, instructions = recipe(name)
    if "pa_skill" not in scope or tool not in scope:
        raise SecurityError(403, "本轮资料不支持该技能")
    return tool, instructions
