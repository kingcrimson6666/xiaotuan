"""One reviewed report -> one single-purpose action. Never upgrades a simulated action."""
from uuid import uuid4

from .contracts import SecurityError, fields, identifier, fingerprint
from .tool_jobs import safe_name, sha, require

GRAPH="outlook_self"
CAPTURE="trial_self"
FORM="form_trial"
VERSION="personal-trial-v1"
REGISTERED=(GRAPH,CAPTURE,FORM)
LABELS={GRAPH:"Outlook 测试邮件",CAPTURE:"站内邮件演练",FORM:"测试表单"}


def execution_id(account, action_id, connector):
    return fingerprint([VERSION,connector,account,action_id])


def approved_fields(intent):
    marker=intent["marker"]
    name=intent["report_name"]
    if intent["connector"]==FORM:
        return {"subject":f"项目进度核对 · {marker}","body":intent["excerpt"],
                "attachments":[],"purpose":"只向指定测试站点提交下列标题与摘要"}
    return {"subject":f"Personal Agent 邮件联验 · {marker}",
            "body":f"这是一封发给测试邮箱自己的联验邮件。\n核对编号 {marker}\n随信附上《{name}》。",
            "attachments":[{"name":name,"sha256":intent["report_sha"]}],
            "purpose":"仅向已核实的测试邮箱发送一次报告" if intent["connector"]==GRAPH
                      else "只在内测收件端核对，不投递到外部邮箱"}


def validate_intent(intent, account, blob):
    require(intent["connector"] in REGISTERED and intent["policy"]==VERSION
            and account==intent["sender_account"] and intent["task_revision"]==1,403,"操作未获授权")
    require(len(intent["marker"])==12 and intent["marker"].isalnum()
            and safe_name(intent["report_name"],output=True) and 0<len(blob)<=32768
            and len(blob)==intent["report_size"] and sha(blob)==intent["report_sha"],409,"产物版本不匹配")
    if intent["connector"]==FORM:
        require(intent["excerpt"]==blob.decode().replace("\r\n","\n").replace("\r","\n")[:600],409,"表单摘要发生变化")
    require(all(intent.get(k)==v for k,v in approved_fields(intent).items()),409,"需重新核对内容")


def check_ticket(execution, ticket, blob, now, connector):
    fields(ticket,("intent","account","id","digest","proposer","reviewer","expires"))
    intent=ticket["intent"]
    require(execution==execution_id(ticket["account"],ticket["id"],connector)
            and ticket["digest"]==fingerprint(intent) and intent["connector"]==connector
            and identifier(ticket["proposer"]) and identifier(ticket["reviewer"])
            and ticket["proposer"]==intent["device"] and now < ticket["expires"]<=now+600
            and ticket["expires"]<=intent["task_expires_at"],409,"授权无效或已过期")
    validate_intent(intent,ticket["account"],blob)
    return intent


class Deliveries:
    def __init__(self, adapters, check, clock):
        if not set(adapters)<=set(REGISTERED) or not callable(check):
            raise ValueError("explicit detector and registered adapters required")
        self.adapters=adapters
        self.check=check
        self.clock=clock

    def choices(self,account):
        result=[]
        for key,adapter in self.adapters.items():
            try:
                if adapter.public(account).get("can_send") is True:
                    result.append({"id":key,"label":LABELS[key]})
            except (SecurityError,OSError,TimeoutError):
                continue
        return result

    def _live(self, connector, account):
        adapter=self.adapters.get(connector)
        require(adapter,403,"此操作尚未开放")
        status=adapter.public(account)
        require(status.get("linked") and status.get("can_send") and status["ref"] and status["address"],
                409,"测试连接尚未准备好，或本次许可已用完")
        return status

    @staticmethod
    def _file(db, account, file_id):
        r=db.execute("""SELECT f.*,j.child,j.rid,j.device AS owner,j.status FROM tool_files f
              JOIN tool_jobs j ON j.id=f.job AND j.account=f.account WHERE f.account=? AND f.id=?""",
              (account,identifier(file_id))).fetchone()
        require(r and r["status"]=="closed" and r["sha"]==sha(r["data"]),409,"报告尚未就绪或已更改")
        return r

    def _inspect(self, intent, blob):
        text="\n".join((intent["recipient"],intent["subject"],intent["body"],
                        intent["report_name"],blob.decode("utf-8")))
        require(self.check("outbound",text)=="allow",403,"风险检查未通过，已停止外发")

    def make(self, db, account, device, body, expires):
        fields(body,("connector","report_id","operation_id"))
        connector=body["connector"]
        status=self._live(connector,account)
        r=self._file(db,account,body.get("report_id"))
        intent=dict(sender_account=account,connector=connector,task_id=uuid4().hex,task_revision=1,
                    task_expires_at=expires,device=device,policy=VERSION,report_id=r["id"],job=r["job"],
                    request_id=r["rid"],child=r["child"],report_name=r["name"],report_sha=r["sha"],report_size=r["size"],
                    marker=uuid4().hex[:12],credential_ref=status["ref"],recipient=status["address"],
                    sender_address=status.get("sender") or status["address"])
        if connector==FORM:
            intent["excerpt"]=r["data"].decode().replace("\r\n","\n").replace("\r","\n")[:600]
            intent["form_version"]=status["form_version"]
        intent.update(approved_fields(intent))
        validate_intent(intent,account,r["data"])
        self._inspect(intent,r["data"])
        return intent

    def verify(self, db, account, intent):
        status=self._live(intent["connector"],account)
        r=self._file(db,account,intent["report_id"])
        require(status["ref"]==intent["credential_ref"] and status["address"]==intent["recipient"]
                and intent["sender_address"]==(status.get("sender") or status["address"])
                and status.get("form_version")==intent.get("form_version")
                and r["job"]==intent["job"] and r["name"]==intent["report_name"]
                and r["rid"]==intent["request_id"] and r["child"]==intent["child"]
                and intent["task_expires_at"]>self.clock(),409,"目标、产物或授权已变化，请重新确认")
        validate_intent(intent,account,r["data"])
        self._inspect(intent,r["data"])
        return r["data"]


def build_ticket(row,intent):
    return {"id":row["id"],"account":row["account"],"proposer":row["proposer"],
            "reviewer":row["reviewer"],"intent":intent,"digest":row["intent_hash"],
            "expires":row["approval_expires_at"]}
