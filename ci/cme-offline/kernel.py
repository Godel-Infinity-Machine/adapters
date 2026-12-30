"""Container-only Qwen tool. The client never receives model credentials."""

import base64
import json
import os
import socket
import subprocess
import sys
import time
import uuid
import traceback
from pathlib import Path

ADDRESS = "/tmp/cme-qwen.sock"


def new_interpreter(directory):
    from jupyter_client import KernelManager
    from qwen_agent.tools.base import BaseToolWithFileAccess
    from qwen_agent.tools.code_interpreter import ALIB_FONT_FILE, CodeInterpreter

    class Bound(CodeInterpreter):
        def __init__(self):
            BaseToolWithFileAccess.__init__(self, {"work_dir": str(directory)})
            self.instance_id = str(uuid.uuid4())
            self.container_work_dir = str(Path(ALIB_FONT_FILE).parent)

        def _start_kernel(self, kernel_id):
            # Docker is already the sandbox. Keep Qwen's setup code, timer and result formatting.
            self.km = KernelManager(kernel_name="python3")
            self.km.start_kernel(cwd=str(directory))
            kc = self.km.blocking_client()
            kc.start_channels()
            kc.wait_for_ready(timeout=30)
            return kc, ""

    return Bound()


def serve(directory):
    from qwen_agent.tools.code_interpreter import _DOCKER_CONTAINERS

    tool = new_interpreter(directory)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(ADDRESS)
        server.listen()
        while True:
            c, _ = server.accept()
            with c:
                c.settimeout(80)
                params = c.makefile("rb").read(60001).decode()
                try:
                    if not params or len(params) > 60000:
                        raise ValueError
                    result = tool.call(params=params, timeout=30)
                    full = result
                    if len(result) > 4096:
                        result = (
                            result[:2048]
                            + "\n[tool output truncated]\n"
                            + result[-2048:]
                        )
                    response = {"out": result, "full_out": full}
                except Exception as e:
                    response = {
                        "error": type(e).__name__,
                        "traceback": traceback.format_exc(),
                    }
                finally:
                    _DOCKER_CONTAINERS.clear()
                c.sendall(json.dumps(response).encode())


def query(payload):
    if not Path(ADDRESS).exists():
        proc = subprocess.Popen(
            [sys.executable, "-I", __file__, "--serve"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
        for _ in range(500):
            if Path(ADDRESS).exists():
                break
            if proc.poll() is not None:
                raise RuntimeError("Qwen daemon startup failed")
            time.sleep(0.1)
    with socket.socket(socket.AF_UNIX) as c:
        c.settimeout(95)
        c.connect(ADDRESS)
        c.sendall(payload)
        c.shutdown(socket.SHUT_WR)
        print(c.makefile("rb").read().decode())


if __name__ == "__main__":
    if (
        os.geteuid() != 10001
        or Path(__file__).resolve() != Path("/opt/cme/kernel.py")
        or Path.cwd() != Path("/workspace")
        or not Path("/.dockerenv").exists()
        or [name for _, name in socket.if_nameindex()] != ["lo"]
        or Path("/var/run/docker.sock").exists()
    ):
        raise RuntimeError("Expected dedicated non-root Docker sandbox")
    if sys.argv[1] == "--serve":
        serve(Path.cwd())
    else:
        query(base64.b64decode(sys.argv[1], validate=True))
