#!/usr/bin/env python3
"""deploy_as_stranger.py must refuse a PUBLISHED template.

A test deploy of the published template counts in its public stats, and deleting
the scratch project afterwards drags health down. About half of Agent Switch's
first 12 deploys were our own tests, which is how it sat at health 29. Test from
a throwaway draft instead (TEMPLATE_IDFILE=template-id.healthprobe upsert.py).

Stubs the rw module, so no network. Usage: python3 test/deploy_guard.py [deploy_as_stranger.py]
"""
import os
import pathlib
import subprocess
import sys
import tempfile

SCRIPT = pathlib.Path(sys.argv[1] if len(sys.argv) > 1
                      else pathlib.Path(__file__).resolve().parent.parent / "deploy_as_stranger.py")

STUB_RW = '''
import json, os
def gql(doc, variables=None, internal=False, **k):
    if "templateDeployV2" in doc:
        open(os.environ["DEPLOY_MARKER"], "w").write("deployed")
        return {"templateDeployV2": {"projectId": "p", "workflowId": "w"}}
    return {"template": {"id": "t", "status": os.environ["STUB_STATUS"], "serializedConfig": {"services": {}}}}
'''


def run(status, *args):
    d = tempfile.mkdtemp()
    pathlib.Path(d, "rw.py").write_text(STUB_RW)
    marker = pathlib.Path(d, "marker")
    # deploy_as_stranger.py puts the skill's scripts dir first on sys.path; the stub
    # must win, so run it through a wrapper that pins sys.path after that insert.
    wrapper = pathlib.Path(d, "run.py")
    wrapper.write_text(f"import sys, runpy\nsys.path.insert(0, {d!r})\nimport rw\nsys.modules['rw'] = rw\n"
                       f"sys.argv = [{str(SCRIPT)!r}] + {list(args)!r}\nrunpy.run_path({str(SCRIPT)!r}, run_name='__main__')\n")
    p = subprocess.run([sys.executable, str(wrapper)], capture_output=True, text=True,
                       env={**os.environ, "STUB_STATUS": status, "DEPLOY_MARKER": str(marker)})
    return p.returncode, p.stdout + p.stderr, marker.exists()


failures = []


def check(name, cond, out):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        failures.append(name)
        print("  output:\n    " + out.replace("\n", "\n    "))


code, out, deployed = run("PUBLISHED", "abc", "ws")
check("published template: refused, nothing deployed", code != 0 and not deployed and "PUBLISHED" in out, out)

code, out, deployed = run("UNPUBLISHED", "abc", "ws")
check("draft template: deployed", code == 0 and deployed, out)

code, out, deployed = run("PUBLISHED", "abc", "ws", "--allow-published")
check("published with --allow-published: deployed", code == 0 and deployed, out)

sys.exit(1 if failures else 0)
