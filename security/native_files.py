"""User files live under one data root. Dot paths, links and host paths cannot escape it."""
from __future__ import annotations

import base64
import hashlib
import mimetypes
import os
from pathlib import Path
import re
import stat
import secrets
import subprocess
import tempfile
import threading
import uuid

from .native_executor import run
from .native_mcp import McpDirectory
from .native_control import SECRET_TEXT

PREFIX="/workspace"
PIECE=65536
MAX_TRANSFER=8*1024*1024
MAX_READ=160000
LANGUAGES={".py":"python",".js":"javascript",".ts":"typescript",".jsx":"jsx",".tsx":"tsx",
           ".go":"go",".css":"css",".html":"html",".md":"markdown",".json":"json",".sh":"shell",
           ".yaml":"yaml",".yml":"yaml",".rust":"rust",".sql":"sql",".toml":"toml",".java":"java"}
REF=re.compile(r"[\w][\w./-]{0,110}")


def validate_name(name):
    if (not isinstance(name,str) or name in ("",".","..",".git") or "/" in name or "\\" in name
        or not name.isprintable() or len(name.encode())>245):
        raise ValueError()
    return name


def revision(value):
    if not isinstance(value,str) or not REF.fullmatch(value) or ".." in value or "//" in value:
        raise ValueError()
    return value


def fingerprint(item):
    return hashlib.sha256(str((item.st_dev,item.st_ino,item.st_mtime_ns,item.st_ctime_ns,item.st_size)).encode()).hexdigest()


def write_file(target,content):
    if not isinstance(content,str) or len(content.encode())>126000:
        raise ValueError()
    fd,tmp=tempfile.mkstemp(dir=target.parent,prefix=".edit-")
    try:
        with os.fdopen(fd,"wb") as stream:
            if target.exists():
                os.fchmod(stream.fileno(),0o600|(target.stat().st_mode&0o100))
            stream.write(content.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp,target)
    finally:
        Path(tmp).unlink(missing_ok=True)


class Workspace:
    def __init__(self,state):
        self.state=Path(state)
        self.root=self.state/"files"
        self.root.mkdir(mode=0o700,exist_ok=True)
        self.bin=self.state/"trash"
        self.bin.mkdir(mode=0o700,exist_ok=True)
        self.mcp=McpDirectory(self.state,self.root)
        from .native_boards import Boards
        self.boards=Boards(self.state)
        self.lock=threading.RLock()
        self.transfer=None
        self.incoming=self.state/"transfer.part"
        self.incoming.unlink(missing_ok=True)
        self.index=self.state/"project-index"
        self.index.mkdir(exist_ok=True)
        self.index.chmod(0o755)

    def project(self,paths):
        # Only this index (never files/) is mounted read-only as /workspace
        # in the runtime. The workspace remains the sole owner of real files.
        with self.lock:
            targets=[self.path(path) for path in paths]
            if not targets or not all(p.is_dir() for p in targets):
                raise PermissionError()
            for target in targets:
                parent=self.index
                for part in target.relative_to(self.root).parts:
                    parent=parent/validate_name(part)
                    if parent.is_symlink():
                        raise PermissionError()
                    parent.mkdir(exist_ok=True)
                    parent.chmod(0o755)
            return [200,{"ready":True}]

    def path(self,value):
        if not isinstance(value,str) or len(value)>2560 or not value.isprintable():
            raise ValueError()
        if value in (".","~",PREFIX):
            return self.root
        if value.startswith(str(self.root)+"/"):
            value=value[len(str(self.root))+1:]
        elif value.startswith(PREFIX+"/"):
            value=value[len(PREFIX)+1:]
        elif value.startswith("~/"):
            value=value[2:]
        elif value.startswith("/") or ":" in value or "\\" in value:
            raise PermissionError()
        target=self.root
        for part in value.split("/"):
            if part=="..":
                raise PermissionError()
            target=target/validate_name(part)
            if target.is_symlink():
                raise PermissionError()
        if not target.resolve().is_relative_to(self.root.resolve()):
            raise PermissionError()
        if target.exists() and not target.is_dir() and (not target.is_file() or target.stat().st_nlink!=1):
            raise PermissionError()
        return target

    def public(self,value):
        rel=value.relative_to(self.root).as_posix()
        return PREFIX if rel=="." else PREFIX+"/"+rel

    def handle_file(self,verb,path,q,b):
        if path=="fs/default-cwd":
            branch=""
            if (self.root/".git").is_dir():
                code,out=self.git_run(self.root,["branch","--show-current"],allowed=(0,128))
                if code==0:
                    branch=out.strip()
            return dict(cwd=PREFIX,branch=branch)
        target=self.path((q if verb=="GET" else b).get("path",PREFIX))
        shown=self.public(target)
        if path=="fs/git-root":
            repo=target if target.is_dir() else target.parent
            while repo!=self.root.parent:
                if (repo/".git").exists() and not (repo/".git").is_symlink():
                    return dict(root=self.public(repo))
                repo=repo.parent
            return dict(root=None)
        if path=="fs/list":
            entries=[]
            for row in target.iterdir():
                if row.is_symlink() or row.name==".git" or not (row.is_dir() or row.is_file()):
                    continue
                if len(entries)>=1500:
                    raise ValueError()
                entries.append({"name":row.name,"path":self.public(row),"isDirectory":row.is_dir()})
            return dict(entries=sorted(entries,key=lambda row:(not row["isDirectory"],row["name"].casefold())))
        if target==self.root:
            raise PermissionError()
        if path=="fs/transfer" and verb=="POST":
            return self.chunk(target,b)
        if path in ("fs/read-text","fs/stat","fs/read-data-url"):
            with os.fdopen(os.open(target,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as file:
                item=os.fstat(file.fileno())
                if not stat.S_ISREG(item.st_mode) or item.st_nlink!=1:
                    raise PermissionError()
                size=item.st_size
                stamp=fingerprint(item)
                if path=="fs/stat":
                    return dict(path=shown,size=size,mtimeMs=item.st_mtime_ns/1e6,stamp=stamp)
                mime=mimetypes.guess_type(target.name)[0] or "text/plain"
                if path=="fs/read-data-url":
                    if mime not in ("image/jpeg","image/png","image/webp","image/gif","application/pdf") or size>670000:
                        raise ValueError()
                    return dict(dataUrl="data:"+mime+";base64,"+base64.b64encode(file.read(670000)).decode())
                data=file.read(MAX_READ)
                text=data.decode("utf8","replace")
                redacted=bool(SECRET_TEXT.search(text))
                return dict(path=shown,text=SECRET_TEXT.sub("••••••••",text),binary=b"\0" in data[:4096],
                            redacted=redacted,truncated=size>MAX_READ or redacted or text.encode("utf8")!=data,
                            mimeType=mime,byteSize=size,stamp=stamp,
                            language=LANGUAGES.get(target.suffix.lower(),"text"))
        if path=="fs/write-text":
            if b.get("create") and target.exists():
                raise FileExistsError()
            if target.exists():
                previous=self.handle_file("GET","fs/read-text",{"path":shown},{})
                if previous["binary"] or previous["truncated"]:
                    raise PermissionError()
                if previous["stamp"]!=b.get("stamp"):
                    return None
            elif b.get("stamp"):
                return None
            write_file(target,b["content"])
        elif path=="files/mkdir":
            target.mkdir(mode=0o700)
        elif path=="fs/rename":
            dest=target.parent/validate_name(b["name"])
            if dest.exists() or dest.is_symlink():
                raise FileExistsError()
            target.rename(dest)
            shown=self.public(dest)
        elif path=="fs/trash":
            target.rename(self.bin/(uuid.uuid4().hex+"-"+target.name[:60]))
        else:
            raise ValueError()
        return dict(ok=True,path=shown)

    def chunk(self,target,b):
        """One transfer per owner. Unfinished bytes are never visible to tools."""
        start=b["offset"]
        length=b["size"]
        if (type(start) is not int or type(length) is not int or start%PIECE or
            not 0<=start<=length<=MAX_TRANSFER or (length>0 and start==length)):
            raise ValueError()
        take=min(PIECE,length-start)
        shown=self.public(target)
        end=start+take
        if b.get("action")=="export":
            if set(b)!={"action","size","offset","stamp","path"}:
                raise ValueError()
            with os.fdopen(os.open(target,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),"rb") as file:
                info=os.fstat(file.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_size!=length or
                        fingerprint(info)!=b["stamp"]):
                    return None
                file.seek(start)
                payload=file.read(take)
                if len(payload)!=take or fingerprint(os.fstat(file.fileno()))!=b["stamp"]:
                    return None
                return dict(data=base64.b64encode(payload).decode("ascii"),offset=end,done=end==length)
        if (set(b)!={"action","path","size","offset","id","sha256","data"} or b["action"]!="import"
            or not re.fullmatch("[a-f0-9]{32}",b["id"]) or not re.fullmatch("[a-f0-9]{64}",b["sha256"])):
            raise ValueError()
        if target.exists():
            raise FileExistsError()
        payload=base64.b64decode(b["data"],validate=True)
        if len(payload)!=take:
            raise ValueError()
        identity=(b["id"],shown,length,b["sha256"])
        if start==0:
            self.transfer=None
            self.incoming.unlink(missing_ok=True)
            self.transfer=(identity,0,hashlib.sha256())
        if not self.transfer or self.transfer[:2]!=(identity,start):
            raise ValueError()
        digest=self.transfer[2]
        self.transfer=None
        flags=os.O_WRONLY|os.O_NOFOLLOW|(os.O_EXCL|os.O_CREAT if not start else os.O_APPEND)
        with os.fdopen(os.open(self.incoming,flags,0o600),"wb") as file:
            if os.fstat(file.fileno()).st_size!=start:
                raise ValueError()
            file.write(payload)
            digest.update(payload)
            if end==length:
                file.flush()
                os.fsync(file.fileno())
        if end==length:
            try:
                if not secrets.compare_digest(digest.hexdigest(),b["sha256"]):
                    raise ValueError()
                # Link rather than replace. If a second writer won, keep their file.
                os.link(self.incoming,target,follow_symlinks=False)
            finally:
                self.incoming.unlink(missing_ok=True)
        else:
            self.transfer=(identity,end,digest)
        return dict(path=shown,offset=end,done=end==length)

    def git_run(self,cwd,args,allowed=(0,),write=False):
        result=run(self.root,cwd,["/usr/bin/git","--no-pager","--literal-pathspecs",
            "-c","core.hooksPath=/dev/null","-c","core.fsmonitor=false","-c","core.untrackedCache=false",
            "-c","protocol.allow=never","-c","credential.helper=","-c","commit.gpgsign=false",
            "-c","core.pager=cat","-c","color.ui=false","-c","core.quotePath=false",*args],readonly=not write)
        if result[0] not in allowed:
            raise ValueError()
        return result

    def worktrees(self,cwd):
        args=["worktree","list","--porcelain"]
        status,result=self.git_run(cwd,[*args,"-z"],allowed=(0,129))
        sep="\0"
        # Git 2.34 only has the line-delimited porcelain format. Fall back
        # exclusively for its unsupported-option exit, never for a repo error.
        if status==129:
            _,result=self.git_run(cwd,args)
            sep="\n"
        items=[]
        for row in result.rstrip(sep).split(sep+sep):
            props={}
            for line in row.split(sep):
                key,_,value=line.partition(" ")
                if key in props or key not in {"worktree","HEAD","branch","detached","bare","locked","prunable"}:
                    raise ValueError()
                props[key]=value
            if not props.get("worktree") or not row.startswith("worktree "):
                raise ValueError()
            # Git's own records may refer to detached or moved directories.
            # Never accept a client path based on an arbitrary .git file.
            target=Path(props["worktree"])
            if target==self.root:
                shown=PREFIX
            elif target.is_relative_to(self.root):
                shown=self.public(self.path(self.public(target)))
            else:
                raise PermissionError()
            items.append(dict(path=shown,isMain=not items,detached="detached" in props,
                              locked="locked" in props,branch=props.get("branch","").removeprefix("refs/heads/") or None))
        return items

    def change_worktree(self,cwd,action,req):
        trees=self.worktrees(cwd)
        main=self.path(trees[0]["path"])
        if not (main/".git").is_dir() or (main/".git").is_symlink():
            raise PermissionError()
        holder=self.path(self.public(main)+"/.worktrees")
        if action=="git/worktree/remove":
            if set(req)-{"path","force","worktreePath"} or type(req.get("force",False)) is not bool:
                raise ValueError()
            dest=self.path(req["worktreePath"])
            match=next((t for t in trees if t["path"]==self.public(dest)),None)
            if not match or match["isMain"] or match["locked"] or dest.parent!=holder:
                raise PermissionError()
            self.git_run(main,["worktree","remove",*(["--force"] if req.get("force") else []),"--",str(dest)],write=True)
            return {"removed":match["path"]}
        if set(req)-{"path","name","existingBranch","branch","base"}:
            raise ValueError()
        existing=req.get("existingBranch")
        if existing and (req.get("branch") or req.get("base")):
            raise ValueError()
        if existing:
            existing=revision(existing)
            match=next((t for t in trees if t["branch"]==existing),None)
            if match:
                return dict(path=match["path"],branch=existing,repoRoot=self.public(main))
        label=validate_name(req.get("name") or (existing or "work-"+uuid.uuid4().hex[:8]).replace("/","-"))
        slug=re.sub(r"[^\w.-]+","-",label).strip("-.")[:70]
        if not slug or ".." in slug:
            raise ValueError()
        branch=existing or revision(req.get("branch") or "hermes/"+slug)
        self.git_run(main,["check-ref-format","--branch",branch])
        base=revision(req.get("base") or "HEAD")
        start=["-b",branch]
        if existing:
            code,_=self.git_run(main,["show-ref","--verify","--quiet","refs/heads/"+existing],allowed=(0,1))
            if code==0:
                start=[]
                base=existing
            else:
                self.git_run(main,["show-ref","--verify","--quiet","refs/remotes/"+existing])
                branch=revision(existing.split("/",1)[1])
                start=["--track","-b",branch]
                base=existing
        if not holder.exists():
            holder.mkdir(mode=0o700)
            write_file(holder/".gitignore","*\n")
        for i in range(1,101):
            dest=self.path(self.public(holder)+"/"+(slug if i==1 else f"{slug}-{i}"))
            if not dest.exists():
                break
        else:
            raise FileExistsError()
        self.git_run(main,["worktree","add",*start,"--",str(dest),base],write=True)
        return dict(path=self.public(dest),branch=branch,repoRoot=self.public(main))

    def git(self,verb,path,q,b):
        req=q if verb=="GET" else b
        cwd=self.path(req["path"])
        if not cwd.is_dir():
            raise ValueError()
        def git(*args,**kwargs):
            return self.git_run(cwd,list(args),**kwargs)[1]
        def update(*args):
            return git(*args,write=True)
        if path=="git/gh-auth":
            return {"authenticated":False,"available":False}
        code,repo=self.git_run(cwd,["rev-parse","--show-toplevel"],allowed=(0,128))
        if code!=0:
            if path=="git/status":return None
            if path=="git/branches":return {"branches":[]}
            if path=="git/worktrees":return {"worktrees":[]}
            raise ValueError()
        cwd=Path(repo.strip())
        if not cwd.resolve().is_relative_to(self.root.resolve()):
            raise PermissionError()
        file=req.get("file")
        if file is not None:
            if not isinstance(file,str) or file.startswith("/") or not file:
                raise ValueError()
            self.path(self.public(cwd)+"/"+file)
        branch=git("branch","--show-current").strip()
        if path in ("git/worktree/add","git/worktree/remove") and verb=="POST":
            return self.change_worktree(cwd,path,req)
        if path in ("git/branches","git/base-branches"):
            active={t["branch"]:t["path"] for t in self.worktrees(cwd) if t["branch"]}
            branches=[]
            for row in git("for-each-ref","--format=%(refname:short)","refs/heads","refs/remotes").splitlines():
                branches.append(dict(name=row,checkedOut=row in active,isDefault=row in ("main","master"),
                                     isRemote=row.startswith("origin/"),worktreePath=active.get(row)))
            return {"branches":branches}
        if path=="git/worktrees":
            return {"worktrees":self.worktrees(cwd)}
        if path in ("git/status","git/review/list","git/review/commit-context"):
            raw=git("-c","status.renames=false","status","--porcelain=v1","-z","--untracked-files=all")
            files=[]
            stats={}
            for flag in ([],["--cached"]):
                for entry in git("diff","--no-ext-diff","--no-textconv","--numstat","-z",*flag).split("\0"):
                    row=entry.split("\t",2)
                    if len(row)==3:
                        lines=stats.setdefault(row[2],[0,0])
                        for i in (0,1):
                            lines[i]+=int(row[i]) if row[i].isdigit() else 0
            for entry in raw.split("\0"):
                if not entry:continue
                code=entry[:2]
                added,removed=stats.get(entry[3:],(0,0))
                files.append(dict(path=entry[3:],status=code.strip(),added=added,removed=removed,staged=code[0] not in " ?",
                                  unstaged=code[1] not in " ?",untracked=code=="??",conflicted="U" in code or code in ("DD","AA")))
            if path=="git/review/list":
                return dict(files=files,base=None)
            if path=="git/review/commit-context":
                return dict(branch=branch,files=files,diff=git("diff","--no-ext-diff","--no-textconv","--cached"))
            upstream=git("for-each-ref","--format=%(upstream:short)","refs/heads/"+branch).strip() if branch else ""
            ahead=behind=0
            if upstream:
                code,counts=self.git_run(cwd,["rev-list","--left-right","--count","HEAD...@{upstream}"],allowed=(0,128))
                if not code:
                    ahead,behind=map(int,counts.split())
            return dict(branch=branch or None,defaultBranch=branch if branch in ("main","master") else None,detached=not branch,
                        ahead=ahead,behind=behind,changed=len(files),files=files,
                        **{k:sum(f[k] for f in files) for k in ("added","removed","staged","unstaged","conflicted","untracked")})
        if path in ("git/file-diff","git/review/diff"):
            options=["--cached"] if req.get("staged")=="true" else []
            if req.get("scope")=="branch" and req.get("base"):
                options=[revision(req["base"])+"...HEAD"]
            return {"diff":git("diff","--no-ext-diff","--no-textconv",*options,"--",file or ".")}
        if path=="git/review/rev-parse":
            return {"sha":git("rev-parse","--verify","--end-of-options",revision(req["ref"])).strip()}
        if path=="git/review/stage":
            update("add","--",file or ".")
        elif path=="git/review/unstage":
            update("restore","--staged","--",file or ".")
        elif path=="git/review/revert" and file:
            update("restore","--worktree","--",file)
        elif path=="git/review/commit" and not req.get("push"):
            msg=req["message"]
            if not isinstance(msg,str) or not 1<=len(msg)<=900:
                raise ValueError()
            update("commit","-m",msg)
            return dict(ok=True,sha=git("rev-parse","HEAD").strip())
        elif path=="git/branch/switch":
            update("switch",revision(req["branch"]))
            return dict(branch=req["branch"])
        else:
            raise PermissionError()
        return dict(ok=True)

    def __call__(self,verb,path,q,body):
        if path.startswith("plugins/kanban/"):
            return self.boards(verb,path,q,body)
        with self.lock:
            try:
                b=body or {}
                if path.startswith("mcp/") or (path=="config" and verb=="GET"):
                    return self.mcp(verb,path,b)
                if path.startswith("git/"):
                    return [200,self.git(verb,path,q,b)]
                if path in ("terminal/run","terminal/python") and verb=="POST":
                    cwd=self.path(b.get("path",PREFIX))
                    python=path=="terminal/python"
                    cmd=b["code" if python else "command"]
                    if not isinstance(cmd,str) or not 0<len(cmd)<=1000 or "\x00" in cmd or not cwd.is_dir():
                        raise ValueError()
                    argv=["/usr/bin/python3","-I","-S","-B","-c",cmd] if python else ["/bin/sh","-c",cmd]
                    code,out=run(self.root,cwd,argv)
                    return [200,dict(ok=code==0,exit=code,output=out.replace(str(self.root),PREFIX),path=self.public(cwd))]
                result=self.handle_file(verb,path,q,b)
                if result is None:
                    return [409,{"detail":"文件已变化，请重新打开后再保存。"}]
                return [200,result]
            except FileNotFoundError:
                return [404,{"detail":"工作区里没有这个文件或目录。"}]
            except FileExistsError:
                return [409,{"detail":"已存在同名文件。"}]
            except PermissionError:
                return [403,{"detail":"仅能访问此账号的隔离工作区。"}]
            except (TimeoutError,subprocess.TimeoutExpired):
                return [408,{"detail":"命令超时，已终止。"}]
            except (TypeError,ValueError,KeyError,OSError,IndexError):
                return [422,{"detail":"操作未完成，请检查路径、文件大小和操作参数。"}]
