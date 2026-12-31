"""One independent side per process. No provider traffic in the Docker preflight."""
import asyncio, gzip, hmac, http.server, json, os, secrets, subprocess, sys, threading, time, traceback
from pathlib import Path
import httpx
import data as d
import pairs as p
from observe import Observer
import events
import round_one as plan

URL="https://api.deepseek.com/responses"
SLOT=os.environ["CME_SLOT"]
Q,SIDE=SLOT.split("-")
p.require(Q in plan.ALL and SIDE in plan.SIDES, "Unsupported slot")
ROOT=d.BASE/"private"/SIDE
HOST=os.environ["CME_GATEWAY"]
EP=f"http://{HOST}:8765/v1"
MODE=sys.argv[1]
p.require(MODE in ("fixture","pair"), "Wrong mode")
LIVE=MODE=="pair"
OUT=ROOT/MODE
p.model_config(EP)

def fake():
    resp={"id":"resp_local", "model":p.MODEL,"object":"response","status":"in_progress","output":[]}
    part={"type":"output_text","text":"OK","annotations":[]}
    item={"id":"msg_test","type":"message","role":"assistant","status":"completed","content":[part]}
    for n,(kind,props) in enumerate([
        ("response.created",dict(response=resp)),
        ("response.output_item.added",dict(output_index=0,item={**item,"content":[],"status":"in_progress"})),
        ("response.output_text.delta",dict(output_index=0,item_id="msg_test",content_index=0,delta="OK")),
        ("response.output_item.done",dict(output_index=0,item=item)),
        ("response.completed",dict(response={**resp,"status":"completed","output":[item],"usage":{"input_tokens":1,"output_tokens":1,"total_tokens":2}})),
    ]):
        yield ("event: "+kind+"\ndata: "+json.dumps(dict(type=kind,sequence_number=n,**props))+"\n\n").encode()

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_GET(self):
        self.send_error(404)
    def do_POST(self):
        with self.server.serial:
            if self.server.block:
                self.send_error(403)
                return
            self.exchange()
    def exchange(self):
        active=self.server.active
        if active is None or self.server.observer.stop.is_set() or self.path!="/v1/responses" or not hmac.compare_digest(self.headers.get("Authorization",""),"Bearer "+os.environ[p.KEY]):
            self.send_error(403)
            return
        start=time.monotonic()
        call={"started_s":self.server.observer.delta()}
        active["calls"].append(call)
        self.server.block=True
        sent=False
        try:
            raw=self.rfile.read(int(self.headers["Content-Length"]))
            obj=json.loads(raw)
            call["incoming_body_sha"]=d.sha(raw)
            p.require(obj["model"]==p.MODEL and obj.get("stream") is True,"Model or transport mismatch")
            events.request(call,obj)
            if len(active["calls"])==1:
                p.require(call["effort"]=="high" and ("custom","exec") in call["tool_names"],"Expected Flash Code Mode")
                p.require(not any(t[0]=="web_search" for t in call["tool_names"]), "Unexpected search")
                entries=[x for x in obj["input"] if isinstance(x,dict)]
                user=[t.get("text","") for x in entries if x.get("role")=="user" for t in x.get("content",[]) if isinstance(t,dict)]
                p.require(any(t.strip()==d.prompt(Q,"original").strip() for t in user),"Prompt not found")
                active["wire"]={k:d.sha(json.dumps(v,sort_keys=True).encode()) for k,v in {
                   "model":obj["model"],"instructions":obj.get("instructions"),"tools":obj.get("tools"),
                   "reasoning":obj.get("reasoning"),"user":user,"developer":[x.get("content") for x in entries if x.get("role")=="developer"]}.items()}
            def stream(chunks):
                nonlocal sent
                self.send_response(200)
                self.send_header("Content-Type","text/event-stream")
                self.send_header("Connection","close")
                self.end_headers()
                sent=True
                for line in chunks:
                    if line.startswith(b"data:"):
                        try: event=json.loads(line[5:])
                        except ValueError:
                            call["unparsed_data"]=call.get("unparsed_data",0)+1
                            event={}
                        try:
                            events.observe(call,event)
                        except Exception:
                            call["observer_error"]=True
                        if event.get("type")=="response.completed":
                            r=event["response"]
                            call.update(model=r.get("model"), status=r.get("status"),usage=r.get("usage"))
                        if event.get("type") in ("response.failed","response.incomplete","error"):
                            call["api_error"]=event.get("type")
                    self.wfile.write(line)
                    self.wfile.flush()
            if LIVE:
                p.require(call["started_s"] < p.TIMEOUT, "Trial ended")
                # Forward exactly the body supplied by stock Codex.
                call.update(attempted=True,body_bytes=len(raw))
                with httpx.Client(timeout=900,follow_redirects=False,trust_env=False) as client:
                    headers={"Authorization":"Bearer "+self.server.secret, "Content-Type":"application/json", "Accept":"text/event-stream"}
                    if self.headers.get("User-Agent"):
                        headers["User-Agent"]=self.headers["User-Agent"]
                    call["outgoing_body_sha"]=d.sha(raw)
                    with client.stream("POST",URL,content=raw,headers=headers) as resp:
                        call["http"]=resp.status_code
                        if resp.status_code != 200 or "text/event-stream" not in resp.headers.get("content-type",""):
                            call["response_error"]=resp.read()[:1024].decode(errors="replace")
                            raise ValueError("Upstream HTTP or content type")
                        stream((s+"\n").encode() for s in resp.iter_lines())
                if call.get("status")=="completed" and not call.get("api_error"):
                    self.server.block=False
            else:
                stream(line for frame in fake() for line in frame.splitlines(keepends=True))
        except Exception:
            call["error"]=traceback.format_exc()
            if not sent:
                self.send_error(400,"Local relay could not dispatch or accept the response")
        finally:
            call["elapsed"]=round(time.monotonic()-start,3)

def seal(record,secret):
    def safe(x):
        if isinstance(x,str): return p.scrub(x.replace(secret,"[redacted]") if secret else x)
        if isinstance(x,list): return [safe(z) for z in list(x)]
        if isinstance(x,dict): return {k:safe(v) for k,v in list(x.items())}
        return x
    clean=json.dumps(safe(record),ensure_ascii=False,allow_nan=False)
    cert=d.BASE/"public.crt"
    tmp=d.BASE/"tmp.cms"
    subprocess.run(["openssl","cms","-encrypt","-binary","-aes256","-outform","DER","-out",str(tmp),str(cert)],
                 input=gzip.compress(clean.encode()),check=True)
    if LIVE:
        (d.BASE/"sealed").mkdir(exist_ok=True)
        tmp.replace(d.BASE/"sealed"/(SLOT+".cms"))
    else:
        tmp.replace(ROOT/"fixture.cms")

def files(path):
    result={}
    for pat in ["agent/codex.txt","interrupted/codex.txt","interrupted/answer.json","trial.log","exception.txt","artifacts/workspace/answer.json","**/exception.txt","verifier/test-*.txt"]:
        for f in path.glob(pat):
            if f.is_symlink() or not f.is_file() or not f.resolve().is_relative_to(path.resolve()): continue
            result[f.relative_to(path).as_posix()]=f.read_text(errors="replace")
    return result

async def run(record,secret):
    OUT.mkdir(parents=True,exist_ok=False)
    os.environ[p.KEY]="local-"+secrets.token_hex(24)
    info=d.read(d.WORK/"manifest.json")[Q]
    p.verify(Q,info)
    record.update(inputs=info,model=p.MODEL,codex=p.PIN,runtime=p.HARBOR,timeout_sec=p.TIMEOUT)
    record["catalog_sha"]=d.hashed(d.BASE/"flash.json")
    p.require(record["catalog_sha"]=="6054eec690b99d1580f9920694435b8b0ad13a665da064173a8dea03f428dba3", "Catalog changed")
    await p.inspect_pair(Q,EP)
    with http.server.ThreadingHTTPServer((HOST,8765),Handler) as srv:
        srv.serial=threading.Lock()
        srv.block=False
        srv.active=None
        srv.secret=secret
        worker=threading.Thread(target=srv.serve_forever,daemon=True)
        worker.start()
        try:
            for side in (SIDE,):
                name=f"{MODE}-{Q}-{side}"
                path=OUT/name
                (OUT/(name+".started")).touch(exist_ok=False)
                row=dict(side=side,calls=[],state="unscored",reward=None)
                record["rows"].append(row)
                obs=srv.observer=Observer(Q,p.TIMEOUT,row)
                obs.install(p.Codex.run)
                srv.active=row
                start=time.monotonic()
                try:
                    exists,value=await getattr(p,side)(Q,OUT,name,EP,obs)
                    row["exists"]=exists
                    row["verifier"]=value
                    row["cli_usage"]=p.completed(path/"agent/codex.txt")
                    p.require(row["calls"] and all(c.get("status")=="completed" and not c.get("api_error") for c in row["calls"]),"Incomplete API exchange")
                    row["reported_model_match"]=all(str(c.get("model")).lower()==p.MODEL for c in row["calls"])
                    row["natural"]=True
                    row.update(p.score(Q,path/"artifacts/workspace/answer.json",exists,value))
                    row.update(state="finished")
                except Exception:
                    row["error"]=traceback.format_exc()
                finally:
                    srv.active=None
                    obs.release()
                    row["elapsed"]=round(time.monotonic()-start,3)
                    row["log"]=files(path)
                    seal(record,secret)
        finally:
            srv.shutdown()
            worker.join()
    p.require(len(record["rows"])==1,"One live slot only")
    if not LIVE:
        p.require(obs.clock.get("elapsed_s",0)>0 and obs.clock.get("returned") and
            any(x["status"]=="missing" for x in obs.clock["samples"]), "Timing or artifact probe failed")
    if LIVE:
        row = record["rows"][0]
        row["cutoffs"] = plan.checkpoints(row)
        verified = plan.certify(record)
        (ROOT/"verified.json").write_text(json.dumps(verified))
    if not LIVE:
        p.require(all(x["state"]=="finished" for x in record["rows"]),"Incomplete fixture")
        p.require(all(len(x["calls"])==1 and not x["exists"] and x["reward"]==0 for x in record["rows"]),"Unexpected fixture result")
        fixture=record["rows"][0]["calls"][0]["events"]
        p.require(fixture["done"]==fixture["output"] and fixture["output"][0]["text"], "Fixture shape mismatch")
        (ROOT/"fixture-ok").write_text(json.dumps(info,sort_keys=True))

def main():
    record=dict(mode=MODE,question=Q,slot=SLOT,rows=[],round=1,
                run=os.environ.get("GITHUB_RUN_ID"),commit=os.environ.get("GITHUB_SHA"))
    secret=None
    try:
        if LIVE:
            plan.invocation(Q,SIDE)
            p.require(json.loads((ROOT/"fixture-ok").read_text())==d.read(d.WORK/"manifest.json")[Q],"No matching fixture")
            (ROOT/"single-attempt").touch(exist_ok=False)
            secret=os.environ.pop("DIAGNOSTIC_KEY").strip()
            p.require(secret and len(secret)>12,"Missing credential")
        asyncio.run(run(record,secret))
        return 0
    except Exception:
        record["error"]=traceback.format_exc()
        return 1
    finally:
        seal(record,secret)

if __name__=="__main__":
    sys.exit(main())
