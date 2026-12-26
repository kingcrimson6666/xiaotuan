"""Small offline stdio MCP resource for the user's own workspace."""
import json
from pathlib import Path
import sys

TOOLS=[
    {"name":"list_documents","description":"列出云端工作区里的文档和大小。",
     "inputSchema":{"type":"object","properties":{},"additionalProperties":False}},
    {"name":"document_stats","description":"统计工作区文档的行数、字数和大小。",
     "inputSchema":{"type":"object","properties":{"path":{"type":"string"}},"required":["path"],"additionalProperties":False}},
]
def answer(method,params):
    if method=="initialize":
        return {"protocolVersion":"2025-06-18","capabilities":{"tools":{}},
                "serverInfo":{"name":"xiaotuan-workspace","version":"1.0"}}
    if method=="tools/list":
        return {"tools":TOOLS}
    if method=="tools/call":
        name=params.get("name")
        if name=="list_documents":
            result=[{"name":p.name,"bytes":p.stat().st_size} for p in sorted(Path.cwd().iterdir())
                    if not p.name.startswith(".") and p.is_file() and not p.is_symlink()][:140]
        elif name=="document_stats":
            file=Path(params["arguments"]["path"])
            if file.is_absolute() or not file.resolve().is_relative_to(Path.cwd()) or file.is_symlink() or not file.is_file():
                raise ValueError()
            text=file.read_bytes() if file.stat().st_size<=1048576 else None
            if text is None:
                raise ValueError()
            s=text.decode("utf8")
            result={"lines":len(s.splitlines()),"characters":len(s),"bytes":len(text)}
        else:
            raise ValueError()
        return {"content":[{"type":"text","text":json.dumps(result,ensure_ascii=False)}]}
    raise ValueError()

if __name__=="__main__":
    for line in sys.stdin:
        obj=json.loads(line)
        if "id" not in obj:
            continue
        res={"jsonrpc":"2.0","id":obj["id"]}
        try:
            res["result"]=answer(obj["method"],obj.get("params",{}))
        except (ValueError,KeyError,TypeError,OSError):
            res["error"]={"code":-32602,"message":"Invalid workspace request"}
        print(json.dumps(res,ensure_ascii=False),flush=True)
