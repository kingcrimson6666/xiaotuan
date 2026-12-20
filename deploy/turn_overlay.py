"""Generate a reviewable Hermes turn-context overlay for an isolated build only."""
import inspect
import sys
from pathlib import Path

def wire_copy(api_msg, recall, compose, _unused=None):
    if not recall or "PA-RECALL-V1" not in recall:
        return
    text=compose(recall,"")
    content=api_msg.get("content")
    if text and isinstance(content,str):
        api_msg["content"]=content+"\n\n"+text
    elif text and isinstance(content,list):
        api_msg["content"]=[*content,{"type":"text","text":text}]


def transform(src):
    if "def wire_copy(" in src:
        raise ValueError("重复应用上下文补丁")
    def once(old,new):
        nonlocal src
        if src.count(old)!=1:
            raise ValueError("Hermes 上下文接口已变化，拒绝应用补丁")
        src=src.replace(old,new)
    marker='    # Sidecar skipped for codex_app_server/MoA; list content carries its context as a part in every mode.'
    once(marker,'    _pa_durable = "" if "PA-RECALL-V1" in (ext_prefetch_cache or "") else ext_prefetch_cache\n'+marker)
    once('agent, messages[current_turn_user_idx], ext_prefetch_cache, plugin_user_context,',
         'agent, messages[current_turn_user_idx], _pa_durable, plugin_user_context,')
    once('agent, messages, current_turn_user_idx, ext_prefetch_cache,',
         'agent, messages, current_turn_user_idx, _pa_durable,')
    once('api_msg.get("content", ""), ext_prefetch_cache, plugin_user_context',
         'api_msg.get("content", ""), "" if "PA-RECALL-V1" in (ext_prefetch_cache or "") else ext_prefetch_cache, plugin_user_context')
    once('                    api_msg["content"] = _composed\n',
         '                    api_msg["content"] = _composed\n            wire_copy(api_msg, ext_prefetch_cache, compose_multimodal_context_part)\n')
    src+="\n\nPA_EPHEMERAL_VERSION = 1\n"+inspect.getsource(wire_copy)
    compile(src,"turn_context.py","exec")
    return src

if __name__=="__main__":
    source,target=map(Path,sys.argv[1:])
    result=transform(source.read_text(encoding="utf8"))
    with target.open("x",encoding="utf8",newline="\n") as out:
        out.write(result)
