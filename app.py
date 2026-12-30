#!/usr/bin/env python3
"""Browser interface for the MiniLang compiler.

Run:  python app.py      then use the page that opens. Ctrl+C stops it.

The page is served only to this computer. Each run happens in a separate
process, so an endless loop in a MiniLang program cannot freeze the server.
"""
import io
import json
import os
import subprocess
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import minilang

FOLDER = Path(__file__).resolve().parent
TIME_LIMIT = 5            # seconds a MiniLang program may run
OUTPUT_LIMIT = 200_000    # characters it may print
MAX_REQUEST = 2_000_000   # bytes


class LimitedOutput(io.StringIO):
    def write(self, text):
        if self.tell() + len(text) > OUTPUT_LIMIT:
            raise minilang.MiniRuntimeError("too much output, program stopped")
        return super().write(text)


# ---- worker process: compiles and runs one program ----

def worker():
    request = json.load(sys.stdin)
    source = request["source"].replace("\r\n", "\n")
    result = {"phases": {}, "errors": [], "warnings": [], "output": "", "runtimeError": None}
    real_out, output, lock = sys.stdout, LimitedOutput(), threading.Lock()

    def finish(runtime_error=None):
        lock.acquire()  # never released: only the first caller may answer
        result["output"], result["runtimeError"] = output.getvalue(), runtime_error
        real_out.write(json.dumps(result))
        real_out.flush()
        os._exit(0)

    def show(phase, lines):
        result["phases"][phase] = "\n".join(lines)

    sys.setrecursionlimit(10_000)
    diag = minilang.Diagnostics(source)
    try:
        compiled = minilang.compile_source(source, diag, show, request["optimize"])
    except minilang.CompileError:
        result["errors"] = diag.errors
        finish()
    except RecursionError:
        result["errors"] = ["The program is nested too deeply."]
        finish()
    result["warnings"] = diag.warnings

    timer = threading.Timer(TIME_LIMIT, finish, [
        f"stopped after {TIME_LIMIT} seconds. Check for a loop that never ends"])
    timer.daemon = True
    timer.start()
    sys.stdin, sys.stdout = io.StringIO(request["input"]), output
    try:
        minilang.run(*compiled)
    except minilang.MiniRuntimeError as e:
        finish(str(e))
    except MemoryError:
        finish("out of memory")
    finish()


def compile_and_run(request):
    try:
        done = subprocess.run([sys.executable, str(FOLDER / "app.py"), "--worker"],
                              input=json.dumps(request), capture_output=True, text=True,
                              timeout=TIME_LIMIT + 15)
        return json.loads(done.stdout)
    except (subprocess.TimeoutExpired, json.JSONDecodeError):
        return {"phases": {}, "errors": [], "warnings": [], "output": "",
                "runtimeError": "the program used too much time or memory and was stopped"}


# ---- web server ----

class Handler(BaseHTTPRequestHandler):
    def reply(self, status, body, content_type="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def is_local(self):
        """Refuse requests that another website sends through the browser."""
        port = self.server.server_port
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def do_GET(self):
        if not self.is_local():
            self.reply(403, {"error": "forbidden"})
        elif self.path == "/":
            self.reply(200, (FOLDER / "interface.html").read_bytes(), "text/html")
        elif self.path == "/examples":
            files = sorted((FOLDER / "examples").glob("*.mini"))
            self.reply(200, {f.stem: f.read_text(encoding="utf-8") for f in files})
        else:
            self.reply(404, {"error": "not found"})

    def do_POST(self):
        if (not self.is_local() or self.path != "/run"
                or self.headers.get("Content-Type") != "application/json"):
            return self.reply(403, {"error": "forbidden"})
        try:
            size = int(self.headers.get("Content-Length", 0))
            if size > MAX_REQUEST:
                return self.reply(413, {"error": "The program is too large."})
            data = json.loads(self.rfile.read(size))
            request = {"source": str(data["source"]), "input": str(data["input"]),
                       "optimize": bool(data["optimize"])}
        except (ValueError, KeyError, TypeError):
            return self.reply(400, {"error": "bad request"})
        self.reply(200, compile_and_run(request))

    def log_message(self, *args):
        pass


class Server(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"  # on Windows it would allow sharing a busy port
    daemon_threads = True


def main():
    try:
        server = Server(("127.0.0.1", 8000), Handler)
    except OSError:  # port 8000 is busy: let the system pick another
        server = Server(("127.0.0.1", 0), Handler)
    url = f"http://127.0.0.1:{server.server_port}"
    print(f"MiniLang is running at {url}\nPress Ctrl+C to stop.", flush=True)
    if "--no-browser" not in sys.argv:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    worker() if "--worker" in sys.argv else main()
