"""One non-interactive CSV computation. Only stdin/stdout; no credential, network or file APIs."""
import ast
import csv
import ctypes
from datetime import date
import errno
import io
import json
import os
import socket
import sys
from pathlib import Path


def rows_from(text):
    if type(text) is not str or len(text.encode()) > 1048576 or "\0" in text:
        raise ValueError()
    reader = csv.reader(io.StringIO(text.lstrip("\ufeff"),newline=""),strict=True)
    header = [v.strip() for v in next(reader, [])]
    if (not 1 <= len(header) <= 64 or len(set(header)) != len(header)
            or not all(1<=len(k)<=128 for k in header)):
        raise ValueError("header")
    rows=[]
    for raw in reader:
        if not raw or not any(v.strip() for v in raw):
            continue
        if len(raw)!=len(header) or len(rows)>=10000:
            raise ValueError("row")
        rows.append(dict(zip(header,(v.strip() for v in raw))))
    return rows


def local_day(value):
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("date")
    return parsed


def weekly(rows, as_of):
    today = local_day(as_of)
    latest = {}
    for row in rows:
        if not {"任务","状态","截止日期"} <= row.keys() or not row["任务"] or not row["状态"]:
            raise ValueError("fields")
        identity = row.get("编号") or row["任务"]
        latest[identity] = row
    done = past = now = undated = 0
    for r in latest.values():
        deadline = local_day(r["截止日期"]) if r["截止日期"] else None
        if r["状态"].casefold() in {"已完成","完成","done","completed"}:
            done += 1
        elif deadline is None:
            undated += 1
        elif deadline < today:
            past += 1
        elif deadline == today:
            now += 1
    return dict(total=len(latest),completed=done,overdue=past,due_today=now,undated=undated)


SAFE = {"len":len,"sum":sum,"min":min,"max":max,"sorted":sorted,"abs":abs,"round":round,
        "int":int,"float":float,"str":str,"bool":bool,"set":set,"list":list,"any":any,"all":all}
ALLOWED = (ast.Module,ast.Assign,ast.Name,ast.Load,ast.Store,ast.List,ast.Tuple,ast.Dict,ast.Set,
           ast.Subscript,ast.Slice,ast.Constant,ast.ListComp,ast.DictComp,ast.GeneratorExp,ast.SetComp,
           ast.comprehension,ast.Call,ast.UnaryOp,ast.USub,ast.UAdd,ast.Not,ast.BoolOp,ast.And,ast.Or,
           ast.BinOp,ast.Add,ast.Sub,ast.Div,ast.FloorDiv,ast.Mult,ast.Compare,ast.Eq,ast.NotEq,
           ast.Lt,ast.Gt,ast.LtE,ast.GtE,ast.In,ast.NotIn,ast.IfExp)


def evaluate(program, rows):
    """A small Python expression language. Production evaluation always runs in the worker."""
    if type(program) is not str or len(program) > 3000:
        raise ValueError()
    tree=ast.parse(program,mode="exec")
    if not 1<=len(tree.body)<=14:
        raise ValueError()
    for i,node in enumerate(ast.walk(tree)):
        if i>320 or type(node) not in ALLOWED:
            raise ValueError()
        if isinstance(node,ast.Name) and (node.id.startswith("_") or isinstance(node.ctx,ast.Store)
                                          and node.id in {*SAFE,"rows"}):
            raise ValueError()
        if isinstance(node,ast.Assign) and (len(node.targets)!=1 or not isinstance(node.targets[0],ast.Name)):
            raise ValueError()
        if isinstance(node,ast.comprehension) and (not isinstance(node.target,ast.Name) or node.is_async):
            raise ValueError()
        if isinstance(node,ast.Call) and (not isinstance(node.func,ast.Name) or node.func.id not in SAFE or node.keywords):
            raise ValueError()
        if isinstance(node,ast.Constant) and (type(node.value) not in (type(None),int,float,str,bool)
                                               or len(str(node.value))>512):
            raise ValueError()
        if isinstance(node,ast.BinOp) and isinstance(node.op,ast.Mult):
            if any(isinstance(v,(ast.List,ast.Tuple)) or isinstance(v,ast.Constant) and type(v.value) is str
                   for v in (node.left,node.right)):
                raise ValueError()
    context={"__builtins__":{},"rows":rows,**SAFE}
    exec(compile(tree,"<task>","exec",dont_inherit=True),context,context)
    if "result" not in context:
        raise ValueError()
    return context["result"]


def calculate(req):
    name,args = req["name"],req["args"]
    if name == "pa_script" and set(args) == {"program"}:
        try:
            data = rows_from(req["text"])
        except (ValueError, csv.Error):
            data = []
        return run_filtered(args["program"], req["text"], data)
    rows = rows_from(req["text"])
    if name=="pa_weekly" and set(args)=={"as_of"}:
        return weekly(rows,args["as_of"])
    if name=="pa_python" and set(args)=={"program"}:
        return evaluate(args["program"],rows)
    raise ValueError()


def isolate():
    """Fail closed without the kernel filter, user separation or resource limits."""
    if sys.platform!="linux" or os.geteuid()==0:
        raise RuntimeError()
    import resource
    for kind,limit in ((resource.RLIMIT_CORE,0),(resource.RLIMIT_FSIZE,0),(resource.RLIMIT_AS,64<<20),
                       (resource.RLIMIT_NOFILE,8),(resource.RLIMIT_CPU,2)):
        hard=resource.getrlimit(kind)[1]
        value=limit if hard==resource.RLIM_INFINITY else min(limit,hard)
        resource.setrlimit(kind,(value,value))
    lib=ctypes.CDLL("libseccomp.so.2",use_errno=True)
    libc=ctypes.CDLL(None)
    if libc.prctl(38,1,0,0,0)!=0:  # PR_SET_NO_NEW_PRIVS
        raise RuntimeError()
    lib.seccomp_init.restype=ctypes.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes=[ctypes.c_char_p]
    lib.seccomp_rule_add.argtypes=[ctypes.c_void_p,ctypes.c_uint32,ctypes.c_int,ctypes.c_uint]
    lib.seccomp_load.argtypes=[ctypes.c_void_p]
    lib.seccomp_release.argtypes=[ctypes.c_void_p]
    ctx=lib.seccomp_init(0x00050000 | errno.EPERM)
    if not ctx:
        raise RuntimeError()
    calls = ("read write close fstat lseek exit exit_group brk mmap mremap munmap mprotect "
             "madvise rt_sigaction rt_sigprocmask rt_sigreturn clock_gettime futex getpid "
             "gettid sched_yield getrandom restart_syscall")
    try:
        for name in calls.split():
            nr=lib.seccomp_syscall_resolve_name(name.encode("ascii"))
            if nr<0 or lib.seccomp_rule_add(ctx,0x7fff0000,nr,0)!=0:
                raise RuntimeError()
        if lib.seccomp_load(ctx)!=0:
            raise RuntimeError()
    finally:
        lib.seccomp_release(ctx)
    # Check the actual process before parsing any material.
    for probe in (lambda:os.open("/dev/null",os.O_RDONLY),lambda:socket.socket()):
        try:
            probe()
        except PermissionError:
            continue
        raise RuntimeError()


def main():
    global run_filtered
    if not sys.flags.isolated or not sys.flags.no_site:
        raise SystemExit("isolated worker required")
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from analysis_program import run_filtered
    # Preload codecs and AST helpers before installing the access restrictions.
    ast.parse("result=1")
    json.dumps({"v":"预检"},ensure_ascii=False).encode("utf8")
    list(csv.reader(["a,b"]))
    try:
        isolate()
    except BaseException:
        os.write(1,b'{"error":"isolation_unavailable"}\n')
        return
    try:
        raw=sys.stdin.buffer.read(2200001)
        if len(raw)>2200000:
            raise ValueError()
        result=calculate(json.loads(raw))
        out=json.dumps({"result":result,"isolation":"linux-seccomp"},ensure_ascii=False,
                       allow_nan=False,separators=(",",":")).encode()
        if len(out)>8192:
            raise ValueError()
    except BaseException:
        out=b'{"error":"calculation_rejected"}'
    os.write(1,out+b"\n")


if __name__=="__main__":
    main()
