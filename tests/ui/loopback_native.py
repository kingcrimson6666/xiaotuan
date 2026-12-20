"""Ephemeral, synthetic-only Windows helper. Native Hermes runs without a model key."""
import argparse
import http.client
import json
import os
from pathlib import Path
import sys
import time


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--config",required=True,type=Path)
    p.add_argument("--device",choices=["desk-a","web-a"],required=True)
    p.add_argument("--expected-account",choices=["synthetic-a"],required=True)
    p.add_argument("--probe",action="store_true")
    args=p.parse_args()
    home=Path(os.environ["HERMES_HOME"]).resolve(strict=True)
    if home!=args.config.parent.resolve()/"native" or not home.joinpath(".isolated-ui").is_file():
        raise SystemExit(2)
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
    from deploy.native_desktop_session import discover
    from hermes_cli.gateway_client import _session_ticket
    config=json.loads(args.config.read_text())
    port=int(config["fixture_port"])
    def cookie():
        channel=http.client.HTTPConnection("127.0.0.1",port,timeout=5)
        try:
            channel.request("POST","/v1/login",json.dumps({"token":config["logins"][args.device]}),
                            {"Content-Type":"application/json"})
            response=channel.getresponse()
            if response.status!=200:
                raise SystemExit(3)
            return response.getheader("Set-Cookie").split(";")[0].split("=",1)[1]
        finally:
            channel.close()
    if args.probe:
        for _ in range(110):
            try:
                endpoint,actual=discover(home)
            except RuntimeError:
                time.sleep(.45)
            else:
                if not 1024<=actual<=65535 or actual==port:
                    return 5
                (home/"actual-port").write_text(str(actual))
                return 0
        return 4
    endpoint,native=discover(home)
    if config["native_port"]!=native:
        raise SystemExit(5)
    info={"profile_id":endpoint.profile_id,"instance_id":endpoint.instance_id,
          "runtime_protocol":1,"capabilities":sorted(endpoint.capabilities),
          "authority_epoch":endpoint.authority_epoch,"gatewayPort":native,
          "productPort":port,"cookie":cookie()}
    print(json.dumps(info),flush=True)
    for raw in sys.stdin:
        req=json.loads(raw)
        purpose=req.get("purpose")
        if purpose=="cookie":
            value=cookie()
        elif purpose in ("native-http","interactive") and req["profile"]=="default":
            value=_session_ticket(home,endpoint,purpose=purpose,scope="host" if purpose=="interactive" else None)
        else:
            return 6
        print(json.dumps({"id":req["id"],"value":value}),flush=True)


if __name__=="__main__":
    if sys.argv[1:]==["--gateway"]:
        import asyncio
        temp=Path.cwd()
        if Path(os.environ["HERMES_HOME"])!=temp/"native" or not (temp/"native/.isolated-ui").is_file():
            raise SystemExit(8)
        from gateway.run import start_gateway
        sys.exit(0 if asyncio.run(start_gateway()) else 1)
    sys.exit(main())
