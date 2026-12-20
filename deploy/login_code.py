"""Print the owner's application login code when invoked over an authenticated SSH session."""
import json
from pathlib import Path

if __name__ == "__main__":
    config = json.loads(Path("/etc/personal-agent/server.json").read_text())
    print(config["accounts"]["owner"]["token"])
