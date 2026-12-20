"""Force-stop only the isolated simulator app after the lab has committed its request."""
import argparse,pathlib,subprocess,time,re
p=argparse.ArgumentParser()
p.add_argument("--adb",required=True)
p.add_argument("--folder",type=pathlib.Path,required=True)
p.add_argument("--device",required=True)
p.add_argument("--serial",default="emulator-5580")
p.add_argument("--port",default="5041")
p.add_argument("--batch",required=True)
p.add_argument("--start",type=int,default=0)
args=p.parse_args()
assert re.fullmatch("emulator-[0-9]+",args.serial) and re.fullmatch("android-[a-f0-9]{12}",args.device)
assert re.fullmatch("[a-z0-9]{1,12}",args.batch)
client=[args.adb,"-P",args.port,"-s",args.serial,"shell"]
assert subprocess.check_output(client+["getprop","ro.kernel.qemu"],text=True).strip()=="1"
pkg="dev.xiaotuan.app.lab"
notice=args.folder/"sent.notice"
def test(name,round):
    return client+["am","instrument","-w","-e","class","dev.xiaotuan.app.LabValidation#"+name,
        "-e","pilot","xt-emulator","-e","enrolled",args.device,"-e","round",str(round),
        "-e","batch",args.batch,pkg+".test/androidx.test.runner.AndroidJUnitRunner"]
for i in range(args.start,20):
    previous=notice.read_text() if notice.is_file() else ""
    check=subprocess.Popen(test("killWindow",i),stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,
        errors="replace",creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    due=time.monotonic()+25
    while time.monotonic()<due and check.poll() is None:
        if notice.is_file():
            current=notice.read_text()
            if current and current!=previous and len(current)==36:break
        time.sleep(.035)
    else:
        print("Failed to observe committed request",i,flush=True)
        if check.poll() is not None: print(check.communicate()[0][-1700:])
        raise SystemExit(1)
    subprocess.check_call(client+["am","force-stop",pkg],timeout=8)
    check.communicate(timeout=12)
    print("committed, receipt cut off, emulator process stopped",i+1,flush=True)
out=subprocess.check_output(test("afterKill",20),timeout=60,errors="replace",text=True)
assert "OK (1 test)" in out,out[-1500:]
print("20/20 distinct user words, requests and completed responses. Durable outbox empty.",flush=True)
