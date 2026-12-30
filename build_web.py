#!/usr/bin/env python3
"""Builds index.html: the interface with the compiler inside, for GitHub Pages.

Run:  python build_web.py      after every change to minilang.py or interface.html

The online page has no server. Python itself runs in the browser (Pyodide,
loaded from jsDelivr), in a web worker so an endless loop cannot freeze the page.
"""
import json
import re
from pathlib import Path

FOLDER = Path(__file__).resolve().parent
PYODIDE = "https://cdn.jsdelivr.net/npm/pyodide@314.0.8/"

# Python side of the worker. post(json) sends a message to the page.
RUNNER = '''
import io, json, sys, time
import minilang

class Output(io.StringIO):
    """Sends output to the page as it appears, so it survives a forced stop."""
    sent, count = 0.0, 0
    def write(self, text):
        if self.tell() + len(text) > 200_000:
            raise minilang.MiniRuntimeError("too much output, program stopped")
        super().write(text)
        self.count += 1
        if self.count < 200 or time.time() - self.sent > 0.2:
            self.sent = time.time()
            post(json.dumps({"output": self.getvalue()}))

def handle(text):
    request = json.loads(text)
    phases, diag, output = {}, minilang.Diagnostics(request["source"]), Output()
    def done(errors=(), runtime_error=None):
        post(json.dumps({"done": True, "errors": list(errors), "warnings": diag.warnings,
                         "output": output.getvalue(), "runtimeError": runtime_error}))
    def show(phase, lines):
        phases[phase] = "\\n".join(lines)
    try:
        compiled = minilang.compile_source(request["source"], diag, show, request["optimize"])
    except minilang.CompileError:
        post(json.dumps({"phases": phases}))
        return done(diag.errors)
    except RecursionError:
        post(json.dumps({"phases": phases}))
        return done(["The program is nested too deeply."])
    post(json.dumps({"phases": phases, "warnings": diag.warnings}))
    old = sys.stdin, sys.stdout
    sys.stdin, sys.stdout = io.StringIO(request["input"]), output
    try:
        minilang.run(*compiled)
        error = None
    except minilang.MiniRuntimeError as e:
        error = str(e)
    except MemoryError:
        error = "out of memory"
    finally:
        sys.stdin, sys.stdout = old
    done(runtime_error=error)
'''

WORKER = '''
import { loadPyodide } from "%(url)spyodide.mjs";
const py = await loadPyodide({ indexURL: "%(url)s" });
py.FS.writeFile("minilang.py", %(compiler)s);
py.globals.set("post", text => postMessage(text));
py.runPython("import sys; sys.path.insert(0, '.')");
py.runPython(%(runner)s);
const handle = py.globals.get("handle");
onmessage = e => handle(e.data);
postMessage('{"ready": true}');
'''

BACKEND = '''
const EXAMPLES = %(examples)s;
const WORKER = %(worker)s;
const TIME_LIMIT = 5;   // seconds a MiniLang program may run
const backend = {
  worker: null, ready: null, onMessage: null,
  start() {
    // Blob workers are refused when the page is opened from disk; data: URLs are not.
    const url = location.protocol === "file:"
      ? "data:text/javascript;charset=utf-8," + encodeURIComponent(WORKER)
      : URL.createObjectURL(new Blob([WORKER], { type: "text/javascript" }));
    const worker = this.worker = new Worker(url, { type: "module" });
    this.ready = new Promise((resolve, reject) => {
      const fail = () => { this.stop(); reject(new Error(
        "Could not load the compiler. Check your internet connection and press Run again.")); };
      worker.onerror = fail;
      worker.onmessage = e => {
        const message = JSON.parse(e.data);
        if (message.ready) resolve(); else this.onMessage?.(message);
      };
    });
    this.ready.catch(() => {});
  },
  stop() { this.worker?.terminate(); this.worker = null; },
  examples: async () => EXAMPLES,
  async run(request) {
    if (!this.worker) this.start();
    $("status").textContent = "Loading the compiler";
    await this.ready;
    $("status").textContent = "Running";
    return new Promise(resolve => {
      const result = { phases: {}, errors: [], warnings: [], output: "", runtimeError: null };
      const timer = setTimeout(() => {
        result.runtimeError = `stopped after ${TIME_LIMIT} seconds. Check for a loop that never ends`;
        this.stop(); this.start();   // the only way to interrupt a busy worker
        resolve(result);
      }, TIME_LIMIT * 1000);
      this.worker.onerror = () => {
        clearTimeout(timer); this.stop(); this.start();
        result.runtimeError = "the program was stopped because it used too many resources";
        resolve(result);
      };
      this.onMessage = message => {
        Object.assign(result, message);
        if (message.done) { clearTimeout(timer); resolve(result); }
      };
      this.worker.postMessage(JSON.stringify(request));
    });
  },
};
backend.start();   // load early, so the first run is quick
'''


def js(value):
    return json.dumps(value).replace("</", "<\\/")


def main():
    compiler = (FOLDER / "minilang.py").read_text(encoding="utf-8")
    page = (FOLDER / "interface.html").read_text(encoding="utf-8")
    examples = {f.stem: f.read_text(encoding="utf-8")
                for f in sorted((FOLDER / "examples").glob("*.mini"))}
    worker = WORKER % {"url": PYODIDE, "compiler": js(compiler), "runner": js(RUNNER)}
    backend = BACKEND % {"examples": js(examples), "worker": js(worker)}
    page, found = re.subn(r"/\* backend:start.*?/\* backend:end \*/", lambda m: backend.strip(),
                          page, flags=re.DOTALL)
    assert found == 1, "backend markers not found in interface.html"
    (FOLDER / "index.html").write_text(page, encoding="utf-8")
    print("index.html is ready to upload")


if __name__ == "__main__":
    main()
