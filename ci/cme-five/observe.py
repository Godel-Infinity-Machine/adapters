"""Host-side stopwatch and read-only Docker snapshots. Nothing is sent to the agent."""
import hashlib
import inspect
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import threading
import time
import data as d

def main_id():
    result = subprocess.check_output(["docker", "ps", "-q", "--filter", "label=com.docker.compose.service=main"], timeout=4).strip().decode()
    if not re.fullmatch("[a-f0-9]{12,64}", result):
        raise RuntimeError("Expected exactly one isolated task container")
    return result

def sample(cid, q):
    # Stream the single requested path. Never extract untrusted archive names.
    proc = subprocess.Popen(["docker","cp",cid+":/workspace/answer.json","-"],stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    try:
        buf=proc.stdout.read(96*1024)
        if len(buf)>=96*1024:
            return {"status":"oversize"}
        err=proc.stderr.read(8192)
        if proc.wait(timeout=4):
            if b"Could not find the file" in err or b"no such file" in err.lower():
                return {"status":"missing"}
            return {"status":"unavailable"}
        with tarfile.open(fileobj=io.BytesIO(buf),mode="r:") as archive:
            member=archive.next()
            if not member or not member.isfile() or member.size>65536:
                return {"status":"invalid"}
            raw=archive.extractfile(member).read(65537)
            value=d.parse(raw,q)
            return {"status":"valid" if value is not None else "invalid", "size":len(raw),
                "sha256":hashlib.sha256(raw).hexdigest(), "mtime":member.mtime}
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        proc.stdout.close()
        proc.stderr.close()

class Observer:
    def __init__(self,q,limit,row):
        self.q=q
        self.limit=limit
        self.stop=threading.Event()
        self.begin=None
        self.last=None
        self.clock=row["clock"]={"samples":[],"limit_s":limit,"period_s":3}
        self.thread=None

    def delta(self):
        return round(time.monotonic()-self.begin,4) if self.begin is not None else None

    def add_sample(self,datum,kind):
        t=self.delta()
        if t is None: return
        self.clock["samples"].append({"s":t,"kind":kind,**datum})

    def sample_loop(self):
        due=0
        cid=None
        while not self.stop.is_set():
            try:
                if cid is None: cid=main_id()
                value=sample(cid,self.q)
                self.add_sample(value,"poll")
            except Exception as exc:
                self.add_sample({"status":"unavailable","error":type(exc).__name__},"poll")
            if due in (900,1200,1500):
                self.clock.setdefault("markers",{})[str(due)]=dict(self.clock["samples"][-1])
            due+=3
            while due<self.delta(): due+=3
            if due>=self.limit: return
            self.stop.wait(max(0,due-self.delta()))

    def start(self,*args):
        if self.begin is not None: return
        self.begin=time.monotonic()
        self.clock["start_unix"]=time.time()
        self.thread=threading.Thread(target=self.sample_loop,daemon=True)
        self.thread.start()

    def finish(self,*args):
        if self.begin is not None and not self.stop.is_set():
            self.clock["elapsed_s"]=self.delta()
            self.clock["returned"]=bool(args)
            self.stop.set()

    def install(self,func):
        # CPython instrumentation watches method boundaries on the host only.
        m=sys.monitoring
        self.code=inspect.unwrap(func).__code__
        self.tool=next(t for t in (3,4,5,2) if not m.get_tool(t))
        m.use_tool_id(self.tool,"cme-host-clock")
        m.register_callback(self.tool,m.events.PY_START,self.start)
        m.register_callback(self.tool,m.events.PY_RETURN,self.finish)
        m.set_local_events(self.tool,self.code,m.events.PY_START|m.events.PY_RETURN)

    def at_exit(self):
        self.finish()
        if self.thread is not None: self.thread.join(timeout=2)
        try:
            self.add_sample(sample(main_id(),self.q),"post-run")
        except Exception as exc:
            self.add_sample({"status":"unavailable","error":type(exc).__name__},"post-run")

    def release(self):
        self.finish()
        m=sys.monitoring
        m.set_local_events(self.tool,self.code,0)
        for e in [m.events.PY_START,m.events.PY_RETURN]:
            m.register_callback(self.tool,e,None)
        m.free_tool_id(self.tool)

