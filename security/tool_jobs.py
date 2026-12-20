"""Task-bound file grants. Paths from clients and models never touch the host FS."""
import base64
import hashlib
import json
import re
import time
import unicodedata
from uuid import uuid4

from .contracts import SecurityError, fingerprint
from .compute import MANAGED_TOOLS, file_scope
from .ledger import audit
from .policy import authority, require_device
from .tool_protocol import validate, ProtocolError

CHUNK = 49152
MAX_BYTES = 1024 ** 2
EXPIRY = 900
FILE_TOOLS = ("pa_read_file", "pa_create_report")
WORK_SCHEMA = """
CREATE TABLE IF NOT EXISTS tool_files(
 id TEXT PRIMARY KEY, account TEXT NOT NULL, device TEXT NOT NULL, client TEXT,
 job TEXT UNIQUE, name TEXT NOT NULL, size INTEGER NOT NULL, sha TEXT NOT NULL,
 data BLOB NOT NULL, created REAL NOT NULL, UNIQUE(account,client));
CREATE INDEX IF NOT EXISTS tool_file_owner ON tool_files(account,created);
CREATE TABLE IF NOT EXISTS workspace_pins(
 account TEXT NOT NULL, file_id TEXT NOT NULL, device TEXT NOT NULL, pinned REAL NOT NULL,
 PRIMARY KEY(account,file_id));
CREATE TABLE IF NOT EXISTS tool_jobs(
 id TEXT PRIMARY KEY, account TEXT NOT NULL, device TEXT NOT NULL, rid TEXT NOT NULL,
 digest TEXT NOT NULL, file_id TEXT, scope TEXT NOT NULL, status TEXT NOT NULL,
 expires REAL NOT NULL, session TEXT, attempt TEXT, child TEXT, reads INTEGER DEFAULT 0,
 UNIQUE(account,rid));
CREATE UNIQUE INDEX IF NOT EXISTS running_work ON tool_jobs(account,session) WHERE status='active';
CREATE INDEX IF NOT EXISTS tool_job_owner ON tool_jobs(account,child);
CREATE TABLE IF NOT EXISTS tool_references(
 job TEXT PRIMARY KEY, source TEXT NOT NULL, digest TEXT NOT NULL,
 attempts INTEGER NOT NULL DEFAULT 0, returned_sha TEXT);
CREATE TABLE IF NOT EXISTS tool_pages(
 job TEXT PRIMARY KEY, url TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tool_citations(
 job TEXT PRIMARY KEY, label TEXT NOT NULL, url TEXT NOT NULL, sha TEXT NOT NULL);
"""


def require(ok, code=400, why="文件参数无效"):
    if not ok:
        raise SecurityError(code, why)


def safe_name(name, *, output=False):
    require(type(name) is str and 1 <= len(name) <= 100 and name == name.strip()
            and not name.startswith(".") and not any(
                unicodedata.category(c)[0] == "C" or c in '<>:"/\\|?*' for c in name))
    require(not re.fullmatch(r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])", name.split(".")[0].strip()))
    require(name.lower().endswith((".md", ".txt") if output else (".txt",".md",".csv")))
    return name


def checked_id(value):
    require(type(value) is str and re.fullmatch(r"[A-Za-z0-9_-]{1,200}", value))
    return value


def sha(data):
    return hashlib.sha256(data).hexdigest()


def meta(row):
    return {"id":row["id"],"name":row["name"],"size":row["size"],"sha256":row["sha"]}


def live(db, account, device):
    require_device(db,account,device)
    require(not authority(db,account)["paused"],403,"操作已暂停")


class Work:
    def __init__(self, ledger, clock=time.time, *, executors=None, detector=None):
        self.detector=detector
        self.ledger = ledger
        self.clock = clock
        self.executors = executors or {}
        with ledger.connect() as db:
            db.executescript(WORK_SCHEMA)

    def screen(self,kind,data):
        if self.detector is not None:
            from .risk import inspect
            inspect(self.detector,kind,data)

    def upload(self, account, device, body):
        require(set(body) == {"id","data","offset","name","size"})
        client = checked_id(body["id"])
        name = safe_name(body["name"])
        off, size = body["offset"], body["size"]
        require(type(size) is int and 0 < size <= MAX_BYTES and type(off) is int and 0 <= off < size)
        require(type(body["data"]) is str and len(body["data"]) <= CHUNK*4//3)
        try:
            part = base64.b64decode(body["data"], validate=True)
        except ValueError:
            raise SecurityError(400,"文件数据不完整") from None
        require(len(part) == min(CHUNK, size-off) and off % CHUNK == 0)
        now = self.clock()
        with self.ledger.connect(write=True) as db:
            live(db, account, device)
            db.execute("""DELETE FROM tool_files WHERE account=? AND client IS NOT NULL AND created<?
                       AND NOT EXISTS(SELECT 1 FROM workspace_pins p WHERE p.account=tool_files.account AND p.file_id=tool_files.id)
                       AND NOT EXISTS(SELECT 1 FROM tool_jobs j WHERE file_id=tool_files.id
                       AND status IN ('ready','active') AND expires>?)""",(account,now-86400,now))
            row = db.execute("SELECT * FROM tool_files WHERE account=? AND client=?",(account,client)).fetchone()
            if not row:
                require(off == 0,409,"请从头上传")
                reserved = db.execute("SELECT COALESCE(SUM(size),0),count(*) FROM tool_files WHERE account=?",
                                      (account,)).fetchone()
                require(reserved[0]+size <= 64*MAX_BYTES and reserved[1] < 2048,413,"工作区存储空间不足")
                fid = uuid4().hex
                db.execute("INSERT INTO tool_files VALUES(?,?,?,?,NULL,?,?,?,X'',?)",
                           (fid,account,device,client,name,size,"",now))
                buf = b""
            else:
                require(device == row["device"] and size == row["size"] and name == row["name"],
                        409,"上传标识已绑定其他文件")
                fid, buf = row["id"], row["data"]
            if off == len(buf):
                buf += part
                if len(buf) == size:
                    try:
                        text = buf.decode("utf-8-sig")
                    except UnicodeDecodeError:
                        raise SecurityError(400,"请上传 UTF-8 文本文件") from None
                    require(text.strip() and "\0" not in text)
                db.execute("UPDATE tool_files SET data=?,sha=? WHERE id=?",
                           (buf,sha(buf) if len(buf)==size else "",fid))
            else:
                require(buf[off:off+len(part)] == part,409,"文件块顺序或内容不一致")
            return {"id":fid,"offset":len(buf),"ready":len(buf)==size,
                    "sha256":sha(buf) if len(buf)==size else ""}

    # Inputs are device-local for 24 hours unless explicitly retained. Reports are
    # immutable account artefacts. An asset id alone is never a reusable grant.
    def library(self, account, device, offset=0):
        require(type(offset) is int and 0 <= offset <= 2048)
        with self.ledger.connect() as db:
            live(db, account, device)
            rows = db.execute("""SELECT f.id,f.name,f.size,f.sha,f.created,f.job,p.pinned
                FROM tool_files f LEFT JOIN workspace_pins p ON p.account=f.account AND p.file_id=f.id
                WHERE f.account=? AND f.sha!='' AND (f.job IS NOT NULL OR
                 (f.device=? AND (f.created>? OR p.pinned IS NOT NULL)))
                ORDER BY (p.pinned IS NOT NULL) DESC, f.created DESC, f.id DESC LIMIT 21 OFFSET ?""",
                 (account, device, self.clock()-86400, offset)).fetchall()
            assets = [dict(meta(r), kind="report" if r["job"] else "input",
                           pinned=r["pinned"] is not None, created=r["created"],
                           expires=None if r["job"] or r["pinned"] is not None else r["created"]+86400)
                      for r in rows[:20]]
            return {"files": assets, "next": offset+20 if len(rows)>20 else None}

    def retain(self, account, device, body):
        require(type(body) is dict and set(body)=={"file_id","sha256","pinned"}
                and type(body["pinned"]) is bool)
        key, now = checked_id(body["file_id"]), self.clock()
        with self.ledger.connect(write=True) as db:
            live(db, account, device)
            row = db.execute("""SELECT f.sha, f.created, p.file_id AS pin FROM tool_files f
                LEFT JOIN workspace_pins p ON p.account=f.account AND p.file_id=f.id
                WHERE f.id=? AND f.account=? AND f.device=? AND f.client IS NOT NULL AND f.sha!=''""",
                (key, account, device)).fetchone()
            require(row and (row["pin"] or row["created"]>now-86400),404,"源文件不可用")
            require(row["sha"] == body["sha256"],409,"文件版本已变化")
            if body["pinned"] == bool(row["pin"]):
                return {"pinned": body["pinned"]}
            if body["pinned"]:
                db.execute("INSERT INTO workspace_pins VALUES(?,?,?,?)",(account,key,device,now))
            else:
                db.execute("DELETE FROM workspace_pins WHERE account=? AND file_id=?",(account,key))
            audit(db, account, "workspace_keep" if body["pinned"] else "workspace_release",
                  now, device=device, action_id=key)
            return {"pinned":body["pinned"]}

    def outputs(self, account, device, child):
        with self.ledger.connect() as db:
            require_device(db,account,device)
            rows=db.execute("""SELECT f.id,f.name,f.size,f.sha,j.rid FROM tool_files f
                 JOIN tool_jobs j ON j.id=f.job AND j.account=f.account
                 WHERE f.account=? AND j.child=? ORDER BY f.created DESC LIMIT 100""",(account,checked_id(child)))
            return {"files":[dict(meta(r),request_id=r["rid"]) for r in rows]}

    def part(self, account, device, fid, offset):
        require(type(offset) is int and 0 <= offset < MAX_BYTES and offset % CHUNK == 0)
        with self.ledger.connect() as db:
            require_device(db,account,device)
            row=db.execute("""SELECT id,name,size,sha,substr(data,?,?) AS part FROM tool_files
                            WHERE id=? AND account=? AND job IS NOT NULL AND sha!=''""",
                           (offset+1,CHUNK,checked_id(fid),account)).fetchone()
            require(row is not None and row["part"],404,"找不到产物")
            return dict(meta(row), data=base64.b64encode(row["part"]).decode("ascii"), offset=offset)

    def summaries(self, account, device, ids):
        require(isinstance(ids,list) and 0 < len(ids) <= 500 and all(type(k) is str for k in ids))
        with self.ledger.connect() as db:
            require_device(db,account,device)
            placeholders = ",".join("?" for _ in ids)
            rows = db.execute(f"""SELECT j.rid,f.id,f.name,f.size,f.sha,c.url,c.label,c.sha AS source_sha
                    FROM tool_jobs j LEFT JOIN tool_files f ON f.job=j.id AND f.account=j.account
                    LEFT JOIN tool_citations c ON c.job=j.id
                    WHERE j.account=? AND j.rid IN ({placeholders})""",[account,*ids])
            result={}
            for r in rows:
                card={}
                if r["id"]:
                    card["artifact"]=meta(r)
                if r["url"]:
                    card["citation"]={"url":r["url"],"label":r["label"],"sha256":r["source_sha"]}
                if card:
                    result[r["rid"]]=card
            return result

    def capabilities(self, account, device):
        with self.ledger.connect() as db:
            require_device(db,account,device)
        reader=self.executors.get("reference")
        from .sources import source_digest
        return {"sources":[dict(s.public(),digest=source_digest(s)) for s in reader.sources.values()] if reader else [],
                "compute":"compute" in self.executors, "library":True}

    def prepare(self, account, device, rid, selection, entry, text):
        checked_id(rid)
        require(type(selection) is dict and bool(selection) and set(selection) <= {"file_id","file_sha256","source_id","source_digest","source_url"})
        require("source_url" not in selection or "source_id" in selection and type(selection["source_url"]) is str)
        require("file_sha256" not in selection or "file_id" in selection)
        require(("source_digest" in selection)==("source_id" in selection),409,"请重新选择公开资料")
        fid = checked_id(selection["file_id"]) if "file_id" in selection else None
        scope = list(FILE_TOOLS) if fid else ["pa_create_report"]
        source = None
        if "source_id" in selection:
            from .sources import source_digest
            reader=self.executors.get("reference")
            source=reader.sources.get(checked_id(selection["source_id"])) if reader else None
            require(source,403,"未登记此公开资料")
            require(selection["source_digest"]==source_digest(source),409,"资料地址发生变化，请重新确认")
            if "source_url" in selection:
                from .sources import resolve_source
                source = resolve_source(reader.sources,source.id,selection["source_url"])
            scope.append("pa_read_source")
        self.screen("dialogue", text)
        digest = fingerprint([device,selection,entry,text])
        with self.ledger.connect(write=True) as db:
            live(db,account,device)
            prior = db.execute("SELECT id,digest FROM tool_jobs WHERE account=? AND rid=?",
                               (account,rid)).fetchone()
            if prior:
                require(prior["digest"] == digest,409,"该消息已绑定其他操作")
                return prior["id"]
            from_library = "file_sha256" in selection
            f = fid and db.execute("""SELECT f.id,f.name,f.sha FROM tool_files f
                         LEFT JOIN workspace_pins p ON p.account=f.account AND p.file_id=f.id
                         WHERE f.id=? AND f.account=? AND f.sha!='' AND
                          ((f.device=? AND f.client IS NOT NULL AND (f.created>? OR (? AND p.pinned IS NOT NULL)))
                           OR (? AND f.job IS NOT NULL))""",
                         (fid,account,device,self.clock()-86400,from_library,from_library)).fetchone()
            require(not fid or f,404,"未找到此文件或文件已过期")
            if from_library:
                require(f["sha"]==selection["file_sha256"],409,"工作区文件版本不一致")
            if f and "compute" in self.executors:
                scope.extend(file_scope(f["name"]))
            key = uuid4().hex
            db.execute("""INSERT INTO tool_jobs(id,account,device,rid,digest,file_id,scope,status,expires)
                       VALUES(?,?,?,?,?,?,?,'ready',?)""",
                       (key,account,device,rid,digest,fid,json.dumps(scope),self.clock()+EXPIRY))
            if source:
                db.execute("INSERT INTO tool_references(job,source,digest) VALUES(?,?,?)",
                           (key,source.id,source_digest(source)))
                if "source_url" in selection:
                    db.execute("INSERT INTO tool_pages VALUES(?,?)", (key,source.url))
            audit(db,account,"work_prepared",self.clock(),device=device,action_id=key)
            return key

    def start(self, account, key, sid, attempt, child):
        checked_id(attempt)
        checked_id(child)
        require(type(sid) is str and 0 < len(sid) <= 256)
        with self.ledger.connect(write=True) as db:
            row=db.execute("SELECT * FROM tool_jobs WHERE id=? AND account=?",(key,account)).fetchone()
            require(row and row["status"]=="ready" and row["expires"]>self.clock(),409,"授权已使用或已过期")
            live(db, account, row["device"])
            db.execute("UPDATE tool_jobs SET status='expired' WHERE status='active' AND expires<=?",(self.clock(),))
            require(not db.execute("SELECT 1 FROM tool_jobs WHERE account=? AND session=? AND status='active'",
                                   (account,sid)).fetchone(),409,"该会话已有工具任务")
            db.execute("UPDATE tool_jobs SET status='active',session=?,attempt=?,child=? WHERE id=?",
                       (sid,attempt,child,key))
            return {"tools":json.loads(row["scope"])}

    def finish(self, account, key, attempt):
        with self.ledger.connect(write=True) as db:
            db.execute("""UPDATE tool_jobs SET status='closed' WHERE id=? AND account=? AND attempt=?
                       AND status='active'""",(key,account,attempt))
            return True

    def _current(self, db, account, sid):
        row=db.execute("""SELECT * FROM tool_jobs WHERE account=? AND session=?
                          AND status='active' AND expires>?""",(account,sid,self.clock())).fetchone()
        require(row,403,"本次任务未授权或已过期")
        live(db,account,row["device"])
        return row

    def turn_scope(self, account, sid):
        """Read-only names for the native model hook, never a capability token."""
        require(type(sid) is str and 0 < len(sid) <= 256)
        with self.ledger.connect() as db:
            return {"tools":json.loads(self._current(db, account, sid)["scope"])}

    def invoke(self, account, sid, name, args):
        if name == "pa_read_source":
            require(args=={},403,"只允许读取已选来源")
            return self._read_reference(account,sid)
        if name in MANAGED_TOOLS:
            return self._calculate(account,sid,name,args)
        with self.ledger.connect(write=True) as db:
            job = self._current(db,account,sid)
            try:
                validate(name,args,json.loads(job["scope"]))
            except ProtocolError:
                raise SecurityError(403,"当前任务不能执行该操作") from None
            if name == "pa_read_file":
                require(job["reads"] < 192,429,"文件读取次数已达上限")
                f = db.execute("SELECT name,data FROM tool_files WHERE account=? AND id=?",
                               (account,job["file_id"])).fetchone()
                require(f,404,"原始文件已过期")
                text = f["data"].decode("utf-8-sig")
                offset = args["offset"]
                require(offset < len(text),400,"偏移量超出范围")
                self.screen("file",f["name"]+"\n"+text[max(offset-192,0):offset+6192])
                db.execute("UPDATE tool_jobs SET reads=reads+1 WHERE id=?", (job["id"],))
                result = {"source":"untrusted_file","name":f["name"],"text":text[offset:offset+6000],
                          "next_offset":offset+6000 if offset+6000 < len(text) else None}
            elif name == "pa_create_report":
                require(not job["file_id"] or job["reads"]>0,409,"请先读取当前任务资料")
                if "pa_read_source" in json.loads(job["scope"]):
                    require(db.execute("SELECT 1 FROM tool_references WHERE job=? AND returned_sha IS NOT NULL",
                                       (job["id"],)).fetchone(),409,"请先核验本次选定的公开资料")
                filename = safe_name(args["name"],output=True)
                self.screen("output",filename+"\n"+args["text"])
                data = args["text"].encode()
                require(data.strip() and len(data)<=32768)
                prior = db.execute("SELECT id,name,size,sha FROM tool_files WHERE account=? AND job=?",
                                   (account,job["id"])).fetchone()
                if prior:
                    require(filename == prior["name"] and sha(data)==prior["sha"],409,"此任务已有产物，禁止覆盖")
                    return meta(prior)
                volume = db.execute("SELECT COALESCE(SUM(size),0),count(*) FROM tool_files WHERE account=?",
                                    (account,)).fetchone()
                require(volume[0]+len(data) <= 64*MAX_BYTES and volume[1]<2048,413,"工作区存储空间不足")
                result={"id":uuid4().hex,"name":filename,"size":len(data),"sha256":sha(data)}
                db.execute("INSERT INTO tool_files VALUES(?,?,?,NULL,?,?,?,?,?,?)",
                           (result["id"],account,job["device"],job["id"],filename,len(data),
                            result["sha256"],data,self.clock()))
            else:
                raise SecurityError(403,"未配置的执行器")
            audit(db,account,"work_tool",self.clock(),device=job["device"],action_id=job["id"],reason=name)
            return result

    def _read_reference(self,account,sid):
        with self.ledger.connect(write=True) as db:
            j=self._current(db,account,sid)
            fn=self.executors.get("reference")
            ref=db.execute("""SELECT t.*,p.url FROM tool_references t
                LEFT JOIN tool_pages p ON p.job=t.job WHERE t.job=?""",(j["id"],)).fetchone()
            require(fn and ref and "pa_read_source" in json.loads(j["scope"]),403,"本次未授权联网")
            require(ref["attempts"]<3,429,"已达到本次读取次数上限")
            db.execute("UPDATE tool_references SET attempts=attempts+1 WHERE job=?",(j["id"],))
            audit(db,account,"reference_requested",self.clock(),device=j["device"],action_id=j["id"],reason=ref["source"])
        self.screen("probe","")
        value=(fn(ref["source"],ref["digest"],ref["url"]) if ref["url"] else fn(ref["source"],ref["digest"]))
        self.screen("web",value["text"])
        from .sources import resolve_source,source_digest
        registered=resolve_source(fn.sources,ref["source"],ref["url"])
        require(registered and source_digest(registered)==ref["digest"] and value.get("url")==registered.url
                and re.fullmatch("[a-f0-9]{64}", value.get("sha256","")),409,"公开资料未能核实")
        with self.ledger.connect(write=True) as db:
            require(self._current(db,account,sid)["id"]==j["id"],409,"任务授权已变更")
            db.execute("INSERT OR IGNORE INTO tool_citations(job,label,url,sha) VALUES(?,?,?,?)",
                       (j["id"],registered.label,registered.url,value["sha256"]))
            require(db.execute("SELECT 1 FROM tool_citations WHERE job=? AND sha=?",
                               (j["id"],value["sha256"])).fetchone(),409,"读取期间资料发生改变，请重新发起任务")
            db.execute("UPDATE tool_references SET returned_sha=? WHERE job=?",(value["sha256"],j["id"]))
            audit(db,account,"reference_verified",self.clock(),device=j["device"],action_id=j["id"],reason=ref["source"])
        return value

    def _calculate(self,account,sid,name,args):
        # Never hold an authority transaction open while waiting on a worker.
        with self.ledger.connect(write=True) as db:
            j = self._current(db,account,sid)
            try:
                validate(name,args,json.loads(j["scope"]))
            except ProtocolError:
                raise SecurityError(403,"仅支持本次获准的文件分析") from None
            tool, params, guide = name, args, None
            if name == "pa_skill":
                from .managed_skills import resolve
                tool, guide = resolve(args["skill"], json.loads(j["scope"]))
                params = {}
                validate(tool, params, json.loads(j["scope"]))
            fn=self.executors.get("compute")
            require(fn and j["reads"]>0,403,"请先读取本轮资料")
            count=db.execute("SELECT COUNT(*) FROM audit WHERE account=? AND action_id=? AND kind='compute_started'",
                             (account,j["id"])).fetchone()[0]
            require(count<6,429,"已达到此任务的计算次数上限")
            f=db.execute("SELECT data FROM tool_files WHERE account=? AND id=?",(account,j["file_id"])).fetchone()
            require(f,404,"原文件不可用")
            audit(db,account,"compute_started",self.clock(),device=j["device"],action_id=j["id"],reason=name)
        text=f["data"].decode("utf-8-sig")
        self.screen("file",text)
        self.screen("tool",args)
        value=fn(tool,params,text)
        self.screen("tool",value)
        with self.ledger.connect(write=True) as db:
            require(self._current(db,account,sid)["id"]==j["id"],409,"任务授权已变更")
            audit(db,account,"compute_complete",self.clock(),device=j["device"],action_id=j["id"],reason=tool)
            if guide:
                audit(db,account,"skill_complete",self.clock(),device=j["device"],action_id=j["id"],reason=args["skill"])
                return {"skill": args["skill"], "guide": guide, "observations": value}
        return value
