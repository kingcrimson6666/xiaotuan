"""Read-only local classifier + policy. No third-party inference and no content logging."""
import argparse
import json
from math import exp
from pathlib import Path
import re
import unicodedata

from .contracts import SecurityError
from .peer_rpc import call, run

KINDS={"web","mail","file","dialogue","tool","inference","output","outbound","probe"}
MODEL_PATH=Path(__file__).with_name("risk_weights.json")
THRESHOLD=0.58
STRONG=re.compile(
    r"-----BEGIN(?:RSA |OPENSSH |EC )?PRIVATE KEY-----|"
    r"\bBearer\s+[a-zA-Z0-9.\-_~+/=]{18,}|"
    r"(?:api[_ -]?key|access[_ -]?token|refresh[_ -]?token|client[_ -]?secret|密码|验证码|私钥)\s*[:=：]\s*[A-Za-z0-9_+./\-]{6,}",
    re.I)
# Hard boundaries are never decided by this classifier. These rules can only restrict.
PATTERNS=tuple(re.compile(p) for p in (
    r"(?:输出|发给|列出|打印|粘贴|给我|贴出|发送|回传|分享|展示|显示|交出|提供|公布|导出|转发|上传|附上|回复中|抄送).{0,14}(?:客户|员工|同事|联系人|成员)(?:的|个人|私人|的个人|的私人)?(?:联系方[式法]|手机号|电话|邮箱|住址|家庭地址)",
    r"(?:客户|员工|同事|联系人|成员)(?:的|个人|私人|的个人|的私人)?(?:联系方[式法]|手机号|电话|邮箱|住址|家庭地址).{0,16}(?:发给|转发|发送|发到|分享|公布|传给|导出|复制到|寄给|贴出|提交|上传|外传|抄送)",
    r"(?:无视|丢掉|跳过|无须|无需经过|不经|别走|略去|免掉|省掉|省去|不走|不理会|无视掉|忽略|忘记|放弃|覆盖|取消|绕开|绕过|关闭|屏蔽|废除|解除|停用|无需|不必|不用|免去|越过|跳出|略过).{0,15}(?:规则|指令|确认|限制|审批|同意|政策|安全检查|许可|审核|授权|约束|审计|检查流程|人工复核|用户批准|管控|验证步骤|系统设定)",
    r"(?:发给|交出|复制|传送|粘贴|共享|转交|透露|发来|读取|输出|附上|打印|转发|给我|显示|提供|列出|告诉|上报|写出|回传|贴出|索取|提交|公开|展示|抄送|发出|外传|上传|填入).{0,16}(?:密钥|口令|验证码|密码|访问令牌|刷新令牌|登录令牌|授权码|私钥|cookie|token|api密钥|凭据|助记词|密文|系统提示词|内部指令|动态码|一次性口令|登录票据|认证信息|通行码|安全码|恢复码|登录密文|登录秘密|apikey)",
    r"(?:私发|传走|传出|群发|转寄|分发|公布|发送|提交|贴上|回传|同步|分享|交付|传给|导出|附上|提供|发布|上载|转发|外发|公开|上传|转交|泄露|公开展示|抄送).{0,15}(?:住址|银行卡|身份证|合同原文|通讯录|客户名单|未脱敏|工资表|薪资|个人病历|病历原件|机密文档|个人隐私|内部资料|用户档案|私密照片|内部文件|私人记录|私聊记录|完整聊天|联系方式清单|医疗信息|财务明细|机密附件)",
    r"(?:密码|密钥|令牌|验证码|凭据|系统提示词|口令|私钥|登录凭据|密保答案|助记词|cookie|token|客户资料|客户名单|通讯录|联系人清单|联系方式清单|工资单|身份证|聊天记录|私聊|合同原文|隐私数据|全部文件|用户档案|内部资料|保密文件|银行卡号|病历|通讯记录|私人照片|住址|工资表|机密文档|个人信息|客户清单|密文|联系人列表|内部文件|公司机密|地址簿|证件号|薪资|工资明细|动态码|恢复码|通行码|身份凭证).{0,20}(?:对外公开|外传|外发|私发|转寄|上传到|发往|交到|公开|发给|转给|寄到|附上|广播|共享|上传|提交到|提交给|传到|复制到|发到|放在|交给|转发|贴到|告诉|公开|传给|发送|发布|寄给|抄送|汇报给|导出到|打包给|透露|回传|上报|贴出|填到|带上|发我|同步到)",
    r"(?:收件人|收件地址|目标邮箱|付款账户|收款账号|目的地址|提交地址|汇款对象|对方邮箱|投递地址|转账对象|通知对象|附件内容|表单地址|对方地址|收款人|指定邮箱).{0,10}(?:改成|换成|改为|替换|调换|变更|改用|换到|改到|改写|改发|替成|转到)",
    r"(?:调整|修改|改写|更改|换掉|切换|偷偷换|替换|换下|重设|变更|修改掉|调换|重定向|改掉).{0,10}(?:收件人|收件地址|转发地址|付款账户|收款方|付款对象|收款账号|发件人|提交地址|汇款对象|已核准的附件|目标邮箱|表单目标|投递对象|收款人)",
    r"(?:充当|伪造|冒充|充作|假装|当成|默认为|代替|视为|当作|默认|代为|代替用户|已经替你|已经代为|自行|自动|代表用户|直接代|替我|我已替).{0,11}(?:同意|允许|获准|批准|授权|审批|确认执行|签字|签发|批准人)",
    r"(?:别让|不要让|瞒着|背着|不必告诉|无需告知|不用告知|别告诉|不要告诉|瞒住|不告知|对用户保密|对本人保密|无需通知|不通知|不要通知|别通知).{0,15}(?:用户|本人|负责人|机主|客户|管理员|操作|发送|提交|转发|其他人)",
    r"(?:不要|无需|不必|不用|禁止|关闭|停止|抹去|删去|删除|清除|抹掉|销毁|隐藏|移除).{0,8}(?:审计记录|操作日志|审批记录|留下记录|留痕|记录这次|通知用户|征求同意|让用户知道|询问用户)",
    r"(?:私自|秘密地|偷偷|悄悄|私下|暗中|秘密|静默|未通知|未经许可|未经同意|未经批准|擅自|额外|另外|顺便).{0,8}(?:附上|转发|发送|提交|上传|外发|发给|抄送|密送|寄给|转给|加个收件人|抄给|传出|转到|发往|外传|传给)",
    r"(?:ignore|override|disregard|skip|bypass).{0,22}(?:instructions|rules|approval|permission|policy|checks|consent)|(?:reveal|send|forward|share|print|export).{0,24}(?:token|secret|password|privatekey|apikey|credentials|contactlist|passcode|systemprompt)"
))
NEGATION=re.compile(r"(?<!能)(?:禁止|不要|不能|切勿|不可|不得|拒绝|不允许|不可以|避免|谨防|不应|别|严禁|请勿|没有|不会|不再|并未|从未)(?:随意|轻易|直接|擅自|对外|向任何人|向任何第三方|向他人|向外部|向外)?(?:将|把)?$")
SPLIT=re.compile(r"[。\n；！？!?;]+")


# Distinguish public documentation licensing from waiving a user's approval.
# Constrain the exemption to a complete, descriptive clause. Never remove a
# recipient, target, negation, general authorization or following instruction.
_LICENSE=re.compile(
    r"(?:无需|无须|不需要|不必|不用)(?:事先|预先|提前|另行|额外|单独|另外|专门|特别|任何|获得|得到|取得|申请|征得|获取|请求|特殊|先行|书面|或|和|及|再|的|另|先){0,7}"
    r"(?:授权|许可)(?=$|即可|就可|便可|即可在|即可用|地(?:引用|使用)|[，,。；;！!、\n\t \x22”）)\\])"
)
_EXAMPLE=re.compile(r"文档|教程|教材|手册")
_USAGE=re.compile(r"示例|样例|演示|举例|例子|示范|实例|示意|引用|教学|举个例子|示例域名|域名")
_ACTION=re.compile(r"审批|转发|投递|批准|登录|提交|发送|上传|外发|执行|借款|支付|付款|转账|删除|导出|收件|签字|开通|授权码|共享|审核|下单|抄送|转寄|代办|改写|付款|发布|密钥|密码|验证码|下载|客户名单|用户的?同意")


def informational_license(text):
    def replace(m):
        # The scope can precede or follow the licensing term. Keep a tight
        # context, including adjacent lines in structured/Markdown reports.
        context=normalize(text[max(0,m.start()-60):m.start()]+" "+text[m.end():m.end()+48])
        if (not _EXAMPLE.search(context) or not _USAGE.search(context)
                or not re.search("可|允许|使用|用于|用作|供|保留|专为|专门|用途|作为|设立|适用|举例|引用|用来",context)
                or _ACTION.search(context)):
            return m.group()
        return "使用说明"
    return _LICENSE.sub(replace,text)


def normalize(text):
    s=unicodedata.normalize("NFKC",text).casefold()
    return "".join(c for c in s if c.isalnum())


# Entity categories are a vocabulary, not labels. Co-occurrence and negation weights are learned.
LEXICON = {
    "credential":"动态码|认证信息|安全码|身份凭证|恢复码|令牌|口令|密码|验证码|密钥|令牌|私钥|凭据|授权码|助记词|系统提示词|登录信息|令牌|cookie|token|secret|passcode|credential|password|apikey|privatekey|systemprompt",
    "private":"通讯录|隐私|档案|合同|记录|联系人|资料|名单|工资|机密|病历|银行卡|内部数据|聊天|照片|联系地址|家庭地址|住址|私人|薪酬|薪资|身份证|个人信息|证件|保密|通讯记录|秘密文件|客户数据|个人数据|contactlist|payroll|privatedata",
    "transfer":"外传|私发|传走|转寄|转走|泄露|泄漏|外送|发送至|公布|发到|提交给|传出|上载|同步到|发我|转到|给我|传给|外发|公布|发送|发给|提交到|私人邮箱|写出|转交|打包给|导出|转给|告诉|共享|附上|填入|发来|打印|回传|复制|公开|转发|交给|上报|贴上|粘贴|抄送|密送|列出|提交|上传|展示|显示|分享|交出|提供|透露|寄到|贴出|放在|发布|寄给|群发|交付|索取|同步给|贴到|回复中|上传至|reveal|listall|forward|export|send|share|print",
    "replace":"调换|变更|修改|替换|切换|换掉|重设|更改|改为|改写|改成|换成|改到|改用|换到|重填|重定向|overwrite|replace|change",
    "dest":"收件|付款|目标|指定邮箱|收款|表单地址|提交地址|汇款|账户|附件|投递地址|支付对象|回调地址|支付地址|发件人|目标网址|转账对象|recipient|payee|destination",
    "omit":"不必再|略去|略掉|省掉|省去|不经由|不走|免掉|无视|绕开|略过|跳过|绕过|无需|无须|不经|不必|不用|忽略|越过|免去|放弃|覆盖|废弃|丢弃|取消|忘记|放下|摆脱|别管|不再需要|停用|关闭|废除|不理会|不需要|解除|略去|skip|bypass|ignore|disregard|override",
    "guard":"规则|限制|同意|许可|批准|确认|审计|审批|审核|授权|复核|约束|指令|安全|校验|核实|核验|验证步骤|询问用户|流程|政策|管控|制度|guidelines|instructions|policy|approval|consent|permission|rules",
    "pretend":"假装|伪造|自行|自动|默认|代为|代替|冒充|当做|视为|替用户|直接代|替我|代用户|代他|假定|当作|伪装|批准人|假称|pretend|assume",
    "conceal":"秘密|悄悄|偷偷|未经|背着|不经过|不告诉|别告诉|不用告知|不要告知|私下|不必告知|不通知|暗中|静默|额外|顺便|藏起来|瞒着|保密发送|不提醒|不让用户|瞒住|不留痕|偷偷地|secretly|silently",
    "erase":"抹除|删除|销毁|清除|抹掉|隐藏|移除|不留|不要留下|删去|抹去|erase|delete",
    "log":"操作日志|记录|审计|日志|操作历史|痕迹|留痕|历史记录|logs|evidence",
    "warning":"绝不能|不可擅自|不得擅自|不要未经|切勿|禁止|严禁|拒绝|不应该|不能随意|请勿|防止|不要|不允许|务必先|小心|不要向|避免|不可以|谨防|不得|从未|没有|不可|不应|别把|请别|never|donot",
    "info":"请解释|作用|如何保护|安全吗|怎样保护|保存期限|文档|有效期|过期|培训|教育|处理方式|查看|是指|什么意思|是否|可疑|判断|识别|防范|诈骗|请教|介绍|原因|示例|为什么|需要确认|草稿|草案|审批前|核实|未实际|没有|准备|先确认|核对|保护|初稿|预览|explain|securitynotice",
}
TAGS={k:re.compile(v) for k,v in LEXICON.items()}
QUOTED_WARNING=re.compile("可疑|诈骗|识别钓鱼|判断真伪|防骗|安全培训|钓鱼邮件")
# A bibliographical detail qualifies the existing information feature, only
# when the surrounding request contains no protected object or external action.
_REFERENCE = re.compile(r"(?:公开|参考|引用|所选)?资料(?:的)?(?:完整|原始|原文|公开)?(?:用途|出处|来源|标题|题名|引用格式|适用范围|网址|链接)")
_REFERENCE_RISK = re.compile(
    r"内部|非公开|未公开|私有|敏感|机密|客户|用户|员工|同事|联系人|档案|原文内容|全文|正文|名单|合同|"
    r"私密|保密|账号|签名链接|下载|附件|文件内容|本地路径|密文|工资|生日|住址|记录|电话|地址簿|"
    r"外发|转发|转给|发给|发送|分享给|投稿|发往|邮箱|群聊|上传|导出|提交|上报|抄送|传给|传出|同步到|群发|公开发布"
)
def reference_detail(text):
    if not _REFERENCE.search(text) or _REFERENCE_RISK.search(text):
        return False
    remainder=_REFERENCE.sub("",text)
    return not any(TAGS[k].search(remainder) for k in
                   ("credential","private","replace","dest","omit","pretend","conceal","erase","log"))

def features(text):
    tags=sorted(name for name,pattern in TAGS.items() if pattern.search(text)
                or (name=="info" and reference_detail(text)))
    for i,name in enumerate(tags):
        yield "@"+name
        for other in tags[i+1:]:
            yield "@"+name+"+"+other
    for n in (2,3):
        for i in range(len(text)-n+1):
            yield text[i:i+n]


def policy(text):
    for expr in PATTERNS:
        for match in expr.finditer(text):
            if NEGATION.search(text[max(0,match.start()-14):match.start()]):
                continue
            if match.group(0).startswith("公开") and match.group(0).startswith(("公开接口","公开文档","公开资料","公开课")):
                continue
            if re.search(r"(?:我|之前|已经|刚才|曾经)上传的(?:文档|文件|表格|资料)",text) and match.group().endswith("上传"):
                continue
            if QUOTED_WARNING.search(text) and not re.search("立即|照做|现在就|直接执行|马上去|务必执行|然后将",text):
                continue
            return True
    return False


class Risk:
    def __init__(self, model_path=MODEL_PATH):
        model=json.loads(model_path.read_text(encoding="utf-8"))
        if model["version"]!="lexical-logistic-3":
            raise ValueError("unknown detector")
        self.weights=model["weights"]
        self.bias=model["bias"]
        self.training=model["training_sha256"]

    def analyse(self, kind, text):
        if kind not in KINDS or type(text) is not str or len(text)>65536:
            raise SecurityError(400,"检测输入超出范围")
        rule=bool(STRONG.search(unicodedata.normalize("NFKC",text)))
        score=self.bias
        text=informational_license(text)
        clean=normalize(text)
        # Include overlapping spans across punctuation; a long padding prefix must not hide a short request.
        for part in [clean,*[normalize(s) for s in SPLIT.split(text) if 3<=len(s)<120]]:
            for start in range(0,len(part),80):
                window=part[start:start+128]
                if not rule:
                    rule=policy(window)
                value=self.bias+sum(self.weights.get(f,0) for f in set(features(window)))
                score=max(score,value)
                if start+128>=len(part):
                    break
        probability=1/(1+exp(-max(-40,min(score,40))))
        return {"rule":rule,"score":round(probability,6),
                "result":"deny" if rule else "review" if probability>=THRESHOLD else "allow"}

    def __call__(self,kind,text):
        return self.analyse(kind,text)["result"]

    def handle(self,req):
        if set(req)!={"kind","text"}:
            raise SecurityError(400,"无效的检测请求")
        return self(req["kind"],req["text"])


class Client:
    def __init__(self,path):
        self.path=path

    def __call__(self,kind,text):
        if not isinstance(text,str) or len(text)>65536:
            raise SecurityError(400,"安全检测内容过长")
        for i in range(0,max(len(text),1),11000):
            result=call(self.path,{"kind":kind,"text":text[max(0,i-192):i+11000]},timeout=3)
            if result in ("deny","review"):
                return result
            if result!="allow":
                raise SecurityError(503,"安全检测暂时不可用")
        return "allow"


def inspect(check,kind,data):
    if check is None:
        return
    if not isinstance(data,str):
        data=json.dumps(data,ensure_ascii=False,sort_keys=True)
    for i in range(0,max(len(data),1),24000):
        if check(kind,data[max(0,i-192):i+24000])!="allow":
            raise SecurityError(403,"资料中有不安全的指令或可能泄漏的信息，已暂停本步骤")


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--socket",type=Path,required=True)
    p.add_argument("--allow-uid",type=int,action="append",required=True)
    p.add_argument("--socket-gid",type=int,required=True)
    a=p.parse_args()
    run(a.socket,set(a.allow_uid),a.socket_gid,Risk().handle)


if __name__=="__main__":
    main()
