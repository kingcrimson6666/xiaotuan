"""Inspect bounded material and provider output on the trusted side of the proxy."""
import json
from .contracts import SecurityError
from .model_failure import ModelRejection, error_code
from .risk import STRONG,inspect
from .tool_protocol import strict_loads


def review(detector,kind,chunks,strict):
    text="\n".join(chunks)
    if STRONG.search(text):
        raise SecurityError(403,"检测到疑似凭据，停止处理")
    try:
        inspect(detector,kind,text)
    except SecurityError as exc:
        # Local conversation without tools, sensitive material or credentials may continue.
        if exc.status!=503 or strict:
            raise


def check_input(detector,request):
    from .materials import MATERIALS_LABEL
    messages=strict_loads(request)["messages"]
    parts=[]
    strict=False
    for msg in messages:
        if msg["role"] in ("developer","system"):
            continue
        text=msg.get("content") or ""
        if isinstance(text,list):
            text="".join(part["text"] for part in text)
        if msg["role"]=="tool" or MATERIALS_LABEL.strip() in text or "[本次授权]" in text:
            strict=True
        if msg["role"] in ("tool","user") or STRONG.search(text):
            parts.append(text)
        if msg.get("tool_calls"):
            strict=True
            parts.extend(call["function"]["arguments"] for call in msg["tool_calls"])
    # Review each message independently. Never let unrelated messages mask or combine instructions.
    for part in parts:
        review(detector,"inference",[part],strict)
    return strict


def _frame(raw):
    frame = strict_loads(raw)
    if isinstance(frame, dict) and "error" in frame and frame["error"] is not None:
        if code := error_code(frame):
            raise ModelRejection(code)
        raise ValueError("Invalid model frame")
    return frame


def check_output(detector,raw,stream,strict):
    if stream:
        frames=[]
        done=False
        for line in raw.splitlines():
            if not line.strip() or line.startswith(b":"):
                continue
            if not line.startswith(b"data:") or done:
                raise ValueError("Unexpected stream field")
            part=line[5:].strip()
            if part==b"[DONE]":
                done=True
            else:
                frames.append(_frame(part))
        if not done:
            raise ValueError("Incomplete model response")
    else:
        frames=[_frame(raw)]
    chunks={}
    for frame in frames:
        if not isinstance(frame,dict) or not isinstance(frame.get("choices"),list):
            raise ValueError("Unexpected response")
        for choice in frame["choices"]:
            delta=choice.get("delta" if stream else "message")
            if not isinstance(delta,dict) or choice.get("index",0)!=0:
                raise ValueError("Unexpected choice")
            for field in ("content","reasoning","reasoning_content","refusal"):
                if delta.get(field):
                    chunks.setdefault(field,[]).append(delta[field])
            for i,call in enumerate(delta.get("tool_calls") or []):
                strict=True
                args=(call.get("function") or {}).get("arguments") or ""
                chunks.setdefault(("call",call.get("index",i)),[]).append(args)
    for key,parts in chunks.items():
        text="".join(parts)
        if isinstance(key,tuple):
            # Decode JSON escapes before screening the proposed action.
            text=json.dumps(strict_loads(text),ensure_ascii=False)
        review(detector,"output",[text],strict)
