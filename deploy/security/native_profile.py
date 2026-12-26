"""Produce reviewed, read-only overlays for the pinned Hermes release."""
from hashlib import sha256

CONFIG_SHA256="47750b51d043f9b9cc068e5ebe7101026d1e53da336b5d406f8413fb87f18e2a"


def config_source(raw):
    if sha256(raw).hexdigest()!=CONFIG_SHA256:
        raise ValueError("unreviewed Hermes configuration module")
    text=raw.decode("utf-8")
    for flag in ("True","False"):
        value=f"_load_config_impl(want_deepcopy={flag})"
        source="    return "+value
        if text.count(source)!=1:
            raise ValueError("unexpected config loader")
        text=text.replace(source,"    from security.native_settings import load_overlay\n    return load_overlay("+value+")")
    compile(text,"managed_config.py","exec")
    return text


def runtime_tool_config(base):
    from security.tool_protocol import NATIVE_TOOLS
    # The same immutable tool names must reach registry, proxy and vault.
    result=dict(base)
    names=tuple(result.get("allowed_tools",()))
    if not names or set(names).intersection(NATIVE_TOOLS):
        raise ValueError("invalid base tool profile")
    result["allowed_tools"]=[*names,*NATIVE_TOOLS]
    return result
