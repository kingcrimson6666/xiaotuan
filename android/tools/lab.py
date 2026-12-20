"""Run the real local product with synthetic generation behind an isolated test ingress.

Only loopback. No cloud secrets, external deliveries, on-device shortcuts or model calls.
Pass an AVD's signed public request and an empty test directory. Restart with the same
fixture to retain the test device. The independent .lab APK refuses ordinary profiles.
"""
import argparse,asyncio,base64,datetime,hashlib,ipaddress,json,secrets,ssl,sys,threading,time,uuid
from pathlib import Path
import aiohttp
from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes,serialization as ser
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID,NameOID

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
def read_request(src):
    request=json.loads(src.read_bytes())
    raw=base64.b64decode(request["request"],validate=True)
    fields=json.loads(raw)
    assert fields["type"]=="xt-device-v1"
    key=ser.load_der_public_key(base64.b64decode(fields["publicKey"],validate=True))
    key.verify(base64.b64decode(request["proof"],validate=True),raw,ec.ECDSA(hashes.SHA256()))
    return hashlib.sha256(raw).hexdigest(),key,fields["vpnPublic"]
from server import make_server
from security.service import SecurityService
from security.risk import Risk
from security.deliveries import CAPTURE
from security.trial_sink import Capture
from assistant.service import Assistant
from store import Store
from engine import Engine
from demo_tasks import Replies, plan

LAB="xt-lab"

def b64(b):return base64.b64encode(b).decode('ascii')
def pem(c):return c.public_bytes(ser.Encoding.PEM)
def der(c):return b64(c.public_bytes(ser.Encoding.DER))
def cert(name,key,ca=None,signer=None,client=False):
    now=datetime.datetime.now(datetime.timezone.utc)
    dn=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,name)])
    builder=(x509.CertificateBuilder().subject_name(dn).issuer_name(ca.subject if ca else dn)
        .public_key(key).serial_number(x509.random_serial_number())
        .not_valid_before(now-datetime.timedelta(minutes=5)).not_valid_after(now+datetime.timedelta(days=5))
        .add_extension(x509.BasicConstraints(ca=not ca,path_length=0 if not ca else None),critical=True)
        .add_extension(x509.KeyUsage(True,False,False,False,False,not ca,not ca,False,False),True))
    if ca is not None:
        builder=builder.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH if client else ExtendedKeyUsageOID.SERVER_AUTH]),False)
        if not client:builder=builder.add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),False)
    return builder.sign(signer,hashes.SHA256())
def issue(folder,src):
    digest,pub,peer=read_request(src)
    device="android-"+digest[:12]
    profile=folder/"fixture-profile.json"
    if profile.exists():
        old=json.loads(profile.read_text())
        assert old["requestHash"]==digest
        return old
    key=ec.generate_private_key(ec.SECP256R1())
    root=cert("Xiaotuan Lab Only",key.public_key(),signer=key)
    leaf=cert(device,pub,root,key,True)
    # Test-only second identity. Never share the phone's login or session.
    desktop=ec.generate_private_key(ec.SECP256R1())
    pc=cert("lab-desktop",desktop.public_key(),root,key,True)
    (folder/"desktop.pem").write_bytes(pem(pc))
    (folder/"desktop.key").write_bytes(desktop.private_bytes(ser.Encoding.PEM,ser.PrivateFormat.PKCS8,ser.NoEncryption()))
    host=ec.generate_private_key(ec.SECP256R1())
    server=cert("local",host.public_key(),root,key)
    (folder/"server.pem").write_bytes(pem(server))
    (folder/"root.pem").write_bytes(pem(root))
    (folder/"server.key").write_bytes(host.private_bytes(ser.Encoding.PEM,ser.PrivateFormat.PKCS8,ser.NoEncryption()))
    data=dict(type="xt-profile-v1",developmentOnly=True,device=device,account=LAB,generation=1,
        requestHash=digest,peer=peer,certificate=der(leaf),loginCa=der(root),gatewayCa=der(root),
        expires=int(time.time())+86400)
    profile.write_text(json.dumps(data),encoding="utf-8")
    return data

async def serve(folder,request):
    profile=issue(folder,request)
    expected=base64.b64decode(profile["certificate"])
    device=profile["device"]
    keys={device:secrets.token_urlsafe(36),"lab-desktop":secrets.token_urlsafe(36),"android-099900110099":secrets.token_urlsafe(36)}
    store=Store(folder/"lab.db")
    Assistant(store,[LAB])
    engine=Engine(store,Replies(),router=plan)
    auth=SecurityService(folder/"lab-security.db",tools=True,detector=Risk(),
                         deliveries={CAPTURE:Capture(folder/"capture.db",LAB)})
    server=make_server(("127.0.0.1",0),store,engine,{LAB:secrets.token_urlsafe(36)},ROOT/"static",
        security=auth,device_tokens=[dict(account=LAB,device_id=k,token=v)for k,v in keys.items()],tool_accounts=[LAB])
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    engine.start()
    base="http://127.0.0.1:"+str(server.server_address[1])
    active={name for name in keys if auth.device_active(LAB,name)}
    identities={expected:device}
    if (folder/"desktop.pem").is_file():
        identities[x509.load_pem_x509_certificate((folder/"desktop.pem").read_bytes()).public_bytes(ser.Encoding.DER)]="lab-desktop"
    tokens={}
    peers={}
    read_observed={}
    denied=set()
    event_streams=set()

    async def close_event_streams(_app):
        # Ask subscribed phones to close before aiohttp cancels request handlers.
        await asyncio.gather(*(ws.close(code=1001) for ws in tuple(event_streams)))
    def context(client):
        c=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        c.load_cert_chain(str(folder/"server.pem"),str(folder/"server.key"))
        c.minimum_version=ssl.TLSVersion.TLSv1_2
        if client:
            c.load_verify_locations(str(folder/"root.pem"))
            c.verify_mode=ssl.CERT_REQUIRED
        return c
    def flag(s):return (folder/s).exists()
    async def login(request):
        tls=request.transport.get_extra_info('ssl_object')
        who=identities.get(tls.getpeercert(binary_form=True)) if tls else None
        if (not who or who not in active or (who==device and flag('revoke')) or not auth.device_active(LAB,who)):
            raise web.HTTPForbidden()
        session=secrets.token_urlsafe(40)
        tokens[session]=time.monotonic()+600
        peers[session]=who
        return web.json_response(dict(access_token=session,expires_in=600,token_type='Bearer'))
    async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar(),timeout=aiohttp.ClientTimeout(total=20)) as client:
        sessions={}
        for user,key in keys.items():
            if user not in active:continue
            async with client.post(base+'/v1/login',json={"token":key}) as r:
                assert r.status==200
                sessions[user]=r.cookies["pa_session"].value
        async def relay(request):
            if flag('offline'):
                request.transport.abort()
                raise web.HTTPServiceUnavailable()
            token=request.headers.get("Authorization","").removeprefix("Bearer ")
            if tokens.get(token,0)<=time.monotonic():raise web.HTTPUnauthorized()
            user=peers[token]
            if user not in active or (user==device and flag('revoke')):
                return web.json_response({"error":"authorization_changed"},status=403)
            # A test barrier. The phone can read an acknowledgement only after the
            # separate Windows client saw that same read cursor via its own subscription.
            if request.path=="/v1/lab/observed":
                q=await request.json()
                kind=q.get("side")
                index=q.get("seq")
                if (type(index) is not int or index<0 or kind not in ("desktop","mobile")
                        or not isinstance(q.get("id"),str) or len(q["id"])>100):
                    raise web.HTTPBadRequest()
                if index>0:
                    if (kind=="desktop")!=(user=="lab-desktop"):raise web.HTTPForbidden()
                    read_observed[(kind,q["id"])]=index
                return web.json_response({"seq":read_observed.get((kind,q["id"]),0)})
            if request.path=="/v1/gateway/me":
                return web.json_response(dict(account=LAB,device=user,binding=dict(generation=1,account=LAB)))
            if request.path=="/v1/gateway/revoke" and request.method=="POST":
                other=(await request.json())["device"]
                if other!="android-099900110099":raise web.HTTPForbidden()
                if other not in active:return web.json_response({"error":"binding_conflict"},status=409)
                active.discard(other)
                return web.json_response({"revoked":True})
            if request.path=="/v1/events":
                ws=web.WebSocketResponse(protocols=("pa-events-v1",),heartbeat=25)
                await ws.prepare(request)
                cursor=int(request.query["after"])
                event_streams.add(ws)
                try:
                    while not ws.closed and request.transport is not None:
                        if flag('offline') or (user==device and flag('revoke')) or tokens[token]<=time.monotonic():break
                        packet=await asyncio.to_thread(store.events,LAB,cursor)
                        if packet["events"] or packet["reset"]:
                            cursor=packet["cursor"]
                            await ws.send_json(dict(cursor=cursor,reset=packet["reset"]))
                        try:
                            if (await ws.receive(timeout=0.14)).type in (web.WSMsgType.CLOSE,web.WSMsgType.CLOSED,web.WSMsgType.ERROR):
                                break
                        except (asyncio.TimeoutError,TimeoutError):
                            pass
                except (ConnectionError,asyncio.CancelledError):
                    pass
                finally:
                    event_streams.discard(ws)
                    await ws.close()
                return ws
            if not request.path.startswith("/v1/") or request.path in ("/v1/login","/v1/logout"):raise web.HTTPForbidden()
            data=await request.read()
            # Two independent authenticated product sessions, one mock-only test inbox.
            if request.path.endswith("/decision") and request.path.startswith("/v1/security/approvals/"):
                socket_id=request.path.split("/")[-2]
                preview=auth.approval(LAB,socket_id)
                if preview["subject"] in ("race-xt","lost-xt") and preview["recipient"]=="android@xt.example.test":
                    decision=json.loads(data)
                    assert decision["intent_hash"]==preview["intent_hash"]
                    async def decide(who,body):
                        async with client.post(base+request.path,headers={"Cookie":"pa_session="+sessions[who]},json=body) as r:
                            return r.status,await r.read()
                    initial=auth._connector.count()
                    if preview["subject"]=="race-xt":
                        other=dict(decision="reject" if decision["decision"]=="approve" else "approve",
                            operation_id=uuid.uuid4().hex,intent_hash=preview["intent_hash"])
                        handset,desktop=await asyncio.gather(decide(device,decision),decide("lab-desktop",other))
                        assert sorted([handset[0],desktop[0]])==[200,409],(handset[0],desktop[0])
                    else:
                        handset=await decide(device,decision)
                        assert handset[0]==200
                    await asyncio.to_thread(auth.run_once)
                    await asyncio.to_thread(auth.run_once)
                    after=auth.approval(LAB,socket_id)
                    receipts=auth._connector.count()-initial
                    assert (after["status"],receipts) in (("completed",1),("rejected",0)),(after["status"],receipts)
                    print("Decided",preview["subject"],after["status"],"receipts",receipts,flush=True)
                    if preview["subject"]=="lost-xt":
                        if request.transport is not None:request.transport.abort()
                        raise web.HTTPServiceUnavailable()
                    return web.Response(status=handset[0],body=handset[1],content_type="application/json")
            drop=False
            if request.path=="/v1/requests" and request.method=="POST":
                item=json.loads(data)
                rid=item["client_request_id"]
                fault=item["text"].split(' ',1)[0]
                if rid not in denied and fault in ('lost-receipt','before-send','terminate'):
                    denied.add(rid)
                    if fault=='before-send':
                        request.transport.abort()
                        raise web.HTTPServiceUnavailable()
                    drop=True
            async with client.request(request.method,base+request.path_qs,data=data,
                    headers={"Content-Type":"application/json","Cookie":"pa_session="+sessions[user]},
                    allow_redirects=False) as r:
                reply=await r.read()
                if drop and r.status<300:
                    if fault=='terminate':
                        (folder/'sent.notice').write_text(rid)
                        await asyncio.sleep(8)
                    if request.transport is not None:request.transport.abort()
                if r.status>=400 and r.status!=404:
                    print("lab",request.method,request.path[:32],r.status,flush=True)
                return web.Response(status=r.status,body=reply,content_type="application/json")
        runners=[]
        try:
            for port,listener in ((27146,login),(27143,relay)):
                app=web.Application(client_max_size=131072)
                if port==27146:app.router.add_post('/v1/device/token',listener)
                else:
                    app.router.add_route('*','/v1/{path:.*}',listener)
                    app.on_shutdown.append(close_event_streams)
                runner=web.AppRunner(app,access_log=None,shutdown_timeout=1)
                await runner.setup()
                await web.TCPSite(runner,'127.0.0.1',port,ssl_context=context(port==27146)).start()
                runners.append(runner)
            print('Lab ready',device,flush=True)
            while not flag('stop'):
                marker=folder/"inbound.json"
                if marker.is_file():
                    payload=json.loads(marker.read_bytes())
                    marker.unlink()
                    assert payload["mode"] in ("message","item","review")
                    if payload["mode"]=="review":
                        auth.propose(LAB,"lab-desktop",dict(recipient="test@xt.example.test",subject="确认评审议程",
                            body="请核对明天的会议议程。本次只生成站内演练回执。",purpose="站内演练",
                            attachments=[],operation_id=uuid.uuid4().hex))
                    else:
                        title={"message":"旅途计划","item":"会议安排"}[payload["mode"]]
                        text={"message":"整理周日出发前的行李清单","item":"明天上午九点提醒我交报告"}[payload["mode"]]
                        child=store.create(LAB,title)
                        engine.submit(LAB,uuid.uuid4().hex,child["id"],text)
                    print("desktop posting",payload["mode"],flush=True)
                await asyncio.sleep(0.2)
        finally:
            for runner in runners:await runner.cleanup()
            # Let the event loop finish TLS/HTTP teardown while the synchronous
            # product server drains its worker threads.
            await client.close()
            await asyncio.to_thread(server.shutdown)
            await asyncio.to_thread(server.server_close)
            await asyncio.to_thread(engine.stop)
    # Give the SSL protocol a turn to drain close_notify records.
    await asyncio.sleep(0.25)
if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("folder",type=Path)
    parser.add_argument("request",type=Path)
    args=parser.parse_args()
    args.folder.mkdir(parents=True,exist_ok=True)
    if sys.platform=="win32":
        # This small loopback fixture needs only sockets. Selector avoids
        # outstanding Proactor handles when the test aborts a TLS connection.
        if sys.version_info>=(3,11):
            with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
                runner.run(serve(args.folder,args.request))
        else:
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
            asyncio.run(serve(args.folder,args.request))
    else:
        asyncio.run(serve(args.folder,args.request))
