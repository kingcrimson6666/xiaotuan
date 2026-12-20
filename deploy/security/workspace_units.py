"""Service definitions for the existing private single-VM installation.

Every client keeps the same certificate and identity. Only the vault has the
provider secret. Browser and compute have no routable network interface.
"""
from dataclasses import dataclass
from pathlib import PurePosixPath as Path
import re


PA = Path("/opt/personal-agent")
OLD = PA / "stage3-candidate"
VM = PA / "workspace"
BROWSER = VM / "browser"
BIN = VM / "gateway"
MVP = PA / "gateway-environment"
CONFIG = Path("/etc/personal-agent-stage3")
HOME = Path("/var/lib/personal-agent-stage3-runtime/hermes")
TOOLS = Path("/run/pa-safe-tools")
ROLES = ("detector", "compute", "receipt", "reader", "vault", "network", "browser")
MOUNTS = "/usr /opt/personal-agent/fastenv /opt/personal-agent/stage3-hermes-src:/opt/personal-agent/hermes"
RUNTIME = "pa-stage3-runtime-gateway"
PRODUCT = "pa-stage3-live-product"
AUTH = "pa-stage3-live-authority"
PROXY = "pa-stage3-model-proxy"
RELAY = "pa-stage3-native-relay"
BROKER = "pa-stage3-gateway-broker"
TRANSPORT = "pa-stage3-gateway-transport"
GATEWAY = "pa-mvp-gateway"
CONNECTOR = "pa-mvp-connector"
MAIN = (AUTH, PROXY, RUNTIME, BROKER, TRANSPORT, RELAY, PRODUCT, GATEWAY, CONNECTOR)


def unit(role):
    if role not in ROLES:
        raise ValueError("unknown service")
    return "pa-ws-" + role


def address(role, label="op"):
    return f"/run/{unit(role)}/{label}.sock"


def checked(value):
    if not re.fullmatch(r"[A-Za-z0-9._:-]{1,80}", value):
        raise ValueError("unsafe account")
    return value


@dataclass(frozen=True)
class Deployment:
    release: Path
    account: str
    authority: int
    authority_gid: int
    proxy: int
    runtime: int
    runtime_gid: int
    product: int

    def __post_init__(self):
        checked(self.account)
        if (self.release.parent != VM or not re.fullmatch("workspace-[a-f0-9]{12}", self.release.name)
                or len({self.authority, self.proxy, self.runtime, self.product}) != 4
                or min(self.authority, self.authority_gid, self.proxy, self.runtime,
                       self.runtime_gid, self.product) < 1):
            raise ValueError("unexpected release or principals")

    @property
    def source(self):
        return self.release / "src"

    @property
    def catalogue(self):
        return self.source / "deploy/security/sources.workspace.json"

    def worker(self, role, *, reader=None, vault=None):
        name = unit(role)
        if role in ("network","browser") and (not reader or reader<=0):
            raise ValueError("reader unavailable")
        if role=="network" and (not vault or vault<=0 or vault==reader):
            raise ValueError("credential transport unavailable")
        friends = [unit("reader")] if role in ("network","browser") else []
        if role=="network":
            friends.append(unit("vault"))
        main = [f"Description=Personal Agent workspace {role}"]
        if friends:
            peers = " ".join(n+".service" for n in friends)
            main.extend(["After="+peers, "BindsTo="+peers,"PartOf="+peers])
        settings = ["DynamicUser=yes", "User="+name, "SupplementaryGroups=pa-stage3-authority",
                    "PrivateTmp=yes", "PrivateDevices=yes", "ProtectSystem=strict", "ProtectHome=yes",
                    "ProtectKernelModules=yes","ProtectKernelTunables=yes","ProtectControlGroups=yes",
                    "ProtectProc=invisible","NoNewPrivileges=yes","CapabilityBoundingSet=",
                    "UMask=0077", "LimitCORE=0", "RuntimeDirectory="+name,"RuntimeDirectoryMode=0711",
                    "Environment=PYTHONDONTWRITEBYTECODE=1 HOME=/tmp PYTHONNOUSERSITE=1",
                    "Restart=on-failure","RestartSec=3","TimeoutStopSec=10"]
        cwd = self.source
        if role!="network":
            settings.extend(["PrivateNetwork=yes"])
        if role!="browser":
            settings.extend(["RestrictNamespaces=yes","TasksMax=40","CPUQuota=75%",
                             "MemoryHigh=52M","MemoryMax=90M","MemorySwapMax=36M",
                             "RestrictAddressFamilies=AF_UNIX"+(" AF_INET AF_INET6" if role=="network" else "")])
        if role in ("receipt","browser"):
            settings.extend(["StateDirectory="+name, "StateDirectoryMode=0700"])
        worker = {"reader":"source_server","detector":"risk","compute":"compute","receipt":"trial_sink",
                  "vault":"inference_vault","network":"egress","browser":"browser_server"}[role]
        sock = "--socket "+address(role)
        authority = f"--authority-uid {self.authority} --authority-gid {self.authority_gid}"
        group = f"--socket-gid {self.authority_gid}"
        if role=="detector":
            params=f"{sock} {group} --allow-uid {self.authority} --allow-uid {self.proxy}"
        elif role=="compute":
            params=f"{sock} {authority}"
        elif role=="receipt":
            params=f"{sock} {authority} --account {self.account} --db /var/lib/{name}/receipts.sqlite"
        elif role=="reader":
            params=(f"{sock} {authority} --catalogue {self.catalogue} "
                    f"--browser-socket {address('browser','read')} --egress-socket {address('network','read')}")
        elif role=="vault":
            settings.extend(["LoadCredential=model_key:"+str(CONFIG/"model.key"),
                             "LoadCredential=model_config:"+str(self.release/"model.json")])
            params=(f"{sock} {group} --config %d/model_config --proxy-uid {self.proxy} "
                    f"--egress-socket {address('network','model')}")
        elif role=="network":
            settings.extend(["LoadCredential=model_config:"+str(self.release/"model.json"),
                             "IPAddressDeny=127.0.0.0/8 ::1/128 169.254.0.0/16 fe80::/10",
                             "IPAddressDeny=10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 100.64.0.0/10 fc00::/7",
                             "IPAddressAllow=127.0.0.53/32"])
            params=(f"{group} --catalogue {self.catalogue} --model-config %d/model_config "
                    f"--source-uid {reader} --proxy-uid {vault} "
                    f"--proxy-socket {address('network','model')} --source-socket {address('network','read')}")
        elif role=="browser":
            cwd=Path("/opt/pa")
            libs=("/usr/bin /usr/lib/x86_64-linux-gnu /usr/lib64 /usr/lib/python3 /usr/lib/python3.14 "
                  "/usr/share /etc/ld.so.cache /etc/alternatives")
            settings.extend(["MountAPIVFS=yes",f"RootDirectory={BROWSER}/root",
                f"BindReadOnlyPaths={libs} {BROWSER}/ubuntu/usr/share/fonts:/opt/fonts "
                f"{BROWSER}/ubuntu/usr/lib/x86_64-linux-gnu:/opt/libs {BROWSER}/pw:/opt/pw {self.source}:/opt/pa",
                "Environment=LD_LIBRARY_PATH=/opt/libs PYTHONPATH=/opt/pw FONTCONFIG_FILE=/etc/fonts/fonts.conf",
                "TasksMax=145","MemoryHigh=346M","MemoryMax=394M","MemorySwapMax=155M","CPUQuota=110%"])
            params=(f"{group} --authority-uid {self.authority} --source-uid {reader} --account {self.account} "
                    f"--form-socket {address(role,'form')} --read-socket {address(role,'read')} "
                    f"--state /var/lib/{name}/forms.sqlite --catalogue /opt/pa/deploy/security/sources.workspace.json")
        settings.extend([f"WorkingDirectory={cwd}", f"ExecStart=/usr/bin/python3 -B -u -m security.{worker} {params}"])
        return "\n".join(["[Unit]",*main,"","[Service]",*settings,""])

    def override(self, name, original):
        if name not in MAIN:
            raise ValueError("unexpected target")
        args = [x[10:] for x in original.splitlines() if x.startswith("ExecStart=") and x!="ExecStart="]
        if not args or any(c in args[-1] for c in ("\n","\r")):
            raise ValueError("unexpected command")
        start = args[-1]
        bind=f"BindReadOnlyPaths={self.source}:{OLD}"
        lines=["[Service]"]
        if name in (CONNECTOR,GATEWAY):
            binary="gateway" if name==GATEWAY else "connector"
            path=MVP/"bin"/binary
            if str(path) not in start:
                raise ValueError("unexpected gateway version")
            lines.append(f"BindReadOnlyPaths={BIN/binary}:{path}")
            if name==CONNECTOR:
                lines.append(bind)
        elif name in (RUNTIME, BROKER, TRANSPORT):
            if not all(path in original for path in (MOUNTS, str(OLD))):
                raise ValueError("unrecognized private mounts")
            lines+=["BindReadOnlyPaths=",f"BindReadOnlyPaths={MOUNTS}",bind]
            if name==RUNTIME:
                from .runtime_profile import mounts
                lines+=["BindReadOnlyPaths="+mounts(self.release/"profile"),
                        "Environment=HERMES_BUNDLED_PLUGINS=/opt/pa-bundled",
                        "BindReadOnlyPaths=/opt/personal-agent/stage3-memory-overlay "
                        "/run/personal-agent-stage3/memory.sock",
                        f"BindReadOnlyPaths={self.release}/gateway.yaml:{HOME}/config.yaml",
                        f"BindReadOnlyPaths={self.release}/plugins:{HOME}/plugins {TOOLS}",
                        "Environment=HERMES_ENABLE_PROJECT_PLUGINS=0 UV_OFFLINE=1 PIP_NO_INDEX=1 PYTHONNOUSERSITE=1"]
        elif name==PROXY:
            if " -m security.model_proxy " not in start or "/run/personal-agent-stage3/model.sock" not in start:
                raise ValueError("unexpected proxy")
            cmd=start.replace(str(CONFIG/"model.json"),str(self.release/"model.json"))
            if cmd==start:
                raise ValueError("unexpected model config")
            lines+=[bind,"LoadCredential=","PrivateNetwork=yes","RestrictAddressFamilies=",
                    "RestrictAddressFamilies=AF_UNIX","SupplementaryGroups=pa-stage3-authority",
                    "MemoryMax=80M","ExecStart=",
                    f"ExecStart={cmd} --detector-socket {address('detector')} --vault-socket {address('vault')}"]
        elif name==AUTH:
            if " -m security.ipc " not in start or "--source-fence " not in start or "--source-socket " not in start:
                raise ValueError("unexpected authority")
            params=(f"--tool-socket {TOOLS}/invoke.sock --runtime-account {self.account} "
                    f"--runtime-uid {self.runtime} --runtime-gid {self.runtime_gid} "
                    f"--detector-socket {address('detector')} --compute-socket {address('compute')} "
                    f"--reference-catalogue {self.catalogue} --reference-socket {address('reader')} "
                    f"--form-socket {address('browser','form')} --trial-socket {address('receipt')}")
            lines+=[bind,"SupplementaryGroups=pa-stage3-authority pa-stage3-runtime",
                    "RestrictAddressFamilies=AF_UNIX","MemoryMax=98M",f"ReadWritePaths={TOOLS}",
                    "ExecStart=",f"ExecStart={start} {params}"]
        elif name==RELAY:
            if " -m security.native_relay " not in start or f"--account {self.account} " not in start:
                raise ValueError("unexpected native relay")
            lines+=[bind,"ExecStart=",f"ExecStart={start} --safe-tools"]
        elif name==PRODUCT:
            if f"{OLD}/server.py --config {CONFIG}/product-boundary.json" not in start:
                raise ValueError("unexpected product version")
            lines+=[bind,"MemoryMax=130M","ExecStart=",f"ExecStart={start} --managed-tools-account {self.account}"]
        return "\n".join(lines+[""])
