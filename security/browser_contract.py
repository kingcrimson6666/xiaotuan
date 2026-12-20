"""No upstream is contacted for the internal, scripted verification page."""
from hashlib import sha256

TRIAL_URL="https://schedule.pa-trial.invalid/week"
ORIGIN="http://127.0.0.1:48665"
FORM_PAGE=ORIGIN+"/pa-review/"
POST_TARGET=FORM_PAGE+"submit"
FORM_HTML="""<!doctype html><html lang=zh-CN><meta charset=utf-8><title>项目回顾</title><body>
<form method="post" action="%s">
<label>标题<input name="subject" maxlength="160" required></label>
<label>摘要<textarea name="body" maxlength="1000" required></textarea></label>
<button type="submit">提交</button></form></body></html>""" % POST_TARGET
FORM_VERSION=sha256(FORM_HTML.encode()).hexdigest()
TRIAL_DOC="""<!doctype html><html lang=zh-CN><meta charset=utf-8><title>试用项目日程</title><body>
<main>载入中</main><img src="/not-approved.svg" alt="">
<script>
const area=document.querySelector("main");
if(localStorage.getItem("visited")||document.cookie) throw new Error("unexpected shared state");
localStorage.setItem("visited","true");document.cookie="synthetic=seen;Secure;SameSite=Strict";
setTimeout(()=>{area.textContent="本周项目公开演练日程 · 周五 "+(7*2)+":30 交付检查，地点为松林厅。";
area.dataset.ready="yes";},30);
</script></body></html>""".encode()
