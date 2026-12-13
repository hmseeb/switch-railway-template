#!/usr/bin/env python3
"""Deploy the template into a brand-new project, exactly what the button does.
Prompted variables (no default) are answered from same-named env vars.

Usage: deploy_as_stranger.py [templateId] [workspaceId] [--allow-published]

Refuses a PUBLISHED template: test deploys count in its public stats, and deleting
them afterwards drags health down (Agent Switch sat at 29, about half its deploys
ours). Deploy a throwaway draft instead:
  TEMPLATE_IDFILE=template-id.healthprobe python3 upsert.py
test/deploy_guard.py checks this.
"""
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path("~/.claude/skills/create-template-for-railway/scripts").expanduser()))
import rw  # noqa: E402

ALLOW_PUBLISHED = "--allow-published" in sys.argv
args = [a for a in sys.argv[1:] if a != "--allow-published"]
WORKSPACE = args[1] if len(args) > 1 else "fc4796db-2c6c-4354-a564-d4a1d900af53"  # default Auromations
tid = args[0] if args else (pathlib.Path(__file__).parent / "template-id").read_text().strip()
t = rw.gql("query($id: String!) { template(code: $id) { id status serializedConfig } }", {"id": tid})["template"]
if t.get("status") == "PUBLISHED" and not ALLOW_PUBLISHED:
    sys.exit(f"refusing: template {tid} is PUBLISHED, and a test deploy counts in its public stats. "
             "Deploy a throwaway draft (TEMPLATE_IDFILE=template-id.healthprobe upsert.py), or pass --allow-published.")
# answer the deploy form's prompts (variables with no default) from the environment, as a deployer types them
for svc in t["serializedConfig"]["services"].values():
    for k, v in svc.get("variables", {}).items():
        if not v.get("defaultValue") and not v.get("isOptional"):
            v["defaultValue"] = os.environ[k]
r = rw.gql("""mutation($input: TemplateDeployV2Input!) { templateDeployV2(input: $input) { projectId workflowId } }""",
           {"input": {"templateId": t["id"], "workspaceId": WORKSPACE, "serializedConfig": t["serializedConfig"]}},
           internal=True)["templateDeployV2"]
print(json.dumps(r, indent=2))
