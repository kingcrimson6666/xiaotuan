"""Reference paths and unit names for the public systemd examples.

Treat this file and the matching service units as trusted operator input.
Do not read these values from a message, an account profile or model output.
"""
from pathlib import PurePosixPath as Path


PA = Path("/opt/xiaotuan")
APP = PA / "app"
VM = PA / "workspace"
BROWSER = VM / "browser"
BIN = VM / "gateway"
GATEWAY_ROOT = PA / "gateway-environment"
CONFIG = Path("/etc/xiaotuan")
HOME = Path("/var/lib/xiaotuan-runtime/hermes")
TOOLS = Path("/run/pa-safe-tools")
HERMES_SOURCE = PA / "hermes-src"
HERMES_TARGET = PA / "hermes"
MOUNTS = f"/usr {PA}/fastenv {HERMES_SOURCE}:{HERMES_TARGET}"
RUN = Path("/run/xiaotuan")
RUNTIME = "xt-runtime-gateway"
PRODUCT = "xt-product"
AUTH = "xt-authority"
PROXY = "xt-model-proxy"
RELAY = "xt-native-relay"
BROKER = "xt-gateway-broker"
TRANSPORT = "xt-gateway-transport"
GATEWAY = "xt-gateway"
CONNECTOR = "xt-connector"
