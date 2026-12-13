#!/usr/bin/env python3
"""setup must never exit, whether seeding succeeds or fails.

Every container exit on Railway is a data point against template health, and a
failing seeder under ON_FAILURE used to exit up to 10 times in a row (Agent
Switch fell to 29%). So setup_boot.py retries in-process, then idles with the
result in its logs instead of exiting.

Runs the shim against a fake upstream seeder and a stub httpx (no Mattermost,
no Docker). Usage: python3 test/setup_idle.py [path/to/setup_boot.py]
"""
import os
import pathlib
import subprocess
import sys
import tempfile
import time

SHIM = pathlib.Path(sys.argv[1] if len(sys.argv) > 1
                    else pathlib.Path(__file__).resolve().parent.parent / "setup_boot.py")

STUB_HTTPX = '''
class _Resp:
    status_code = 200
    text = ""
    headers = {"Token": "t"}
    def raise_for_status(self): pass
    def json(self): return {"PluginSettings": {}}
class Client:
    def __init__(self, *a, **k): self.headers = {}
    def post(self, url, *a, **k): return _Resp()
    def get(self, url, *a, **k): return _Resp()
    def put(self, url, *a, **k): return _Resp()
'''


def run(seeder, env=None, seconds=4):
    d = tempfile.mkdtemp()
    pathlib.Path(d, "httpx.py").write_text(STUB_HTTPX)
    pathlib.Path(d, "fake_seeder.py").write_text(seeder)
    p = subprocess.Popen(
        [sys.executable, "-u", str(SHIM)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        env={**os.environ, "PYTHONPATH": d, "SETUP_SCRIPT": f"{d}/fake_seeder.py", "MATTERMOST_URL": "http://mm",
             "MATTERMOST_ADMIN_USER": "admin", "MATTERMOST_ADMIN_PASSWORD": "pw", "MATTERMOST_TEAM_NAME": "team",
             "SETUP_RETRY_SECONDS": "0", **(env or {})})
    time.sleep(seconds)
    alive = p.poll() is None
    p.kill()
    return alive, p.communicate()[0]


failures = []


def check(name, cond, out):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        failures.append(name)
        print("  output:\n    " + out.replace("\n", "\n    "))


alive, out = run('print("seeded")')
check("success: still running after seeding", alive and "seeded" in out and "idling" in out, out)

alive, out = run('import sys; print("seeded"); sys.exit(0)')
check("success with sys.exit(0): still running", alive and "seeded" in out and "idling" in out, out)

alive, out = run('import sys; print("boom"); sys.exit(1)', {"SETUP_ATTEMPTS": "2"})
check("seeder exit 1: retried twice in-process, then idles",
      alive and out.count("boom") == 2 and "SETUP FAILED" in out, out)

alive, out = run('raise RuntimeError("kaput")', {"SETUP_ATTEMPTS": "1"})
check("seeder exception: traceback logged, then idles", alive and "kaput" in out and "SETUP FAILED" in out, out)

sys.exit(1 if failures else 0)
