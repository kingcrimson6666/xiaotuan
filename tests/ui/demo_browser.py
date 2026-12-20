"""Use a temporary local workspace to check the Web demo. No private endpoint accepted."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from demo import workspace


if __name__ == "__main__":
    with workspace() as (url, token):
        subprocess.run(["node", str(Path(__file__).with_suffix(".cjs"))],
                       env=dict(os.environ, XT_DEMO_URL=url, XT_DEMO_TOKEN=token),
                       check=True, timeout=80)
