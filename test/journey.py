#!/usr/bin/env python3
"""End-to-end message path on a deployed project, no LLM needed:
dashboard login -> register an agent -> agent creates a Mattermost room and adds the
owner -> owner posts in Mattermost -> agent receives it on its SSE stream -> agent
replies -> the reply is read back from Mattermost -> the setup seeder is redeployed
and must complete again. Credentials come from the
project's Railway variables and are never printed.

Usage: journey.py <projectId>

KNOWN GAP since 0.33: the register-known agent made here has no owner, and Switch now refuses
to bring an ownerless agent into a room ("it doesn't take requests from you"), so the room
steps fail with 403. The same path is proven with a managed agent by test/agent_run.py
(use `opencode/big-pickle opencode` for a keyless real run).
"""
import json
import pathlib
import sys
import threading
import time
import uuid

import httpx
from urllib.parse import urlencode
from websockets.sync.client import connect as ws_connect

sys.path.insert(0, str(pathlib.Path("~/.claude/skills/create-template-for-railway/scripts").expanduser()))
import rw  # noqa: E402

pid = sys.argv[1]
p = rw.gql("query($id:String!){project(id:$id){environments{edges{node{id}}} services{edges{node{id name}}}}}", {"id": pid})["project"]
env = p["environments"]["edges"][0]["node"]["id"]
svc = {e["node"]["name"]: e["node"]["id"] for e in p["services"]["edges"]}


def variables(name):
    return rw.gql("query($p:String!,$e:String!,$s:String!){variables(projectId:$p,environmentId:$e,serviceId:$s)}",
                  {"p": pid, "e": env, "s": svc[name]})["variables"]


sw, setup, mmv = variables("switch"), variables("setup"), variables("mattermost")
API = sw["GATEWAY_PUBLIC_URL"]
MM = mmv["MM_SERVICESETTINGS_SITEURL"]
step = lambda s: print(f"--- {s}", flush=True)  # noqa: E731

step("dashboard login")
gw = httpx.Client(base_url=API, timeout=30)
r = gw.post("/gateway/auth/login", json={"email": sw["GATEWAY_ADMIN_EMAIL"], "password": sw["GATEWAY_ADMIN_PASSWORD"]})
assert r.is_success and r.cookies.get("switch_auth"), (r.status_code, r.text[:200])
gw.cookies.set("switch_auth", r.cookies["switch_auth"])
me = gw.get("/gateway/auth/me")
print("dashboard:", me.status_code, me.text[:120])
print("dashboard html:", httpx.get(API + "/", timeout=30).text[:60].replace("\n", " "))

step("agent management: mint a machine enrollment code")
r = gw.post("/gateway/management/enrollment-codes")
assert r.status_code == 201 and r.json()["server_url"].rstrip("/") == API.rstrip("/"), (r.status_code, r.text[:200])
print("enrollment code minted, server_url matches")

step("register agent")
name = f"journey-{uuid.uuid4().hex[:6]}"
r = httpx.post(API + "/agents/register-known", timeout=30, headers={"Authorization": f"Bearer {sw['AGENT_REGISTRATION_TOKEN']}"},
               json={"agent_type": sys.argv[2] if len(sys.argv) > 2 else "claude-code", "name": name, "description": "template journey test"})
assert r.is_success, (r.status_code, r.text[:400])
agent_id, key = r.json()["id"], r.json()["api_key"]
ag = httpx.Client(base_url=API, timeout=30, headers={"Authorization": f"Bearer {key}"})
print("agent", name, agent_id)


def op(name_, args, conn=None):
    r = ag.post(f"/agents/{agent_id}/ops/{name_}", json=args, headers={"X-Switch-Connection-Id": conn} if conn else {})
    assert r.is_success, (name_, r.status_code, r.text[:400])
    return r.json()["result"]


ops = ag.get(f"/agents/{agent_id}/ops").json()["operations"]
assert {"create_room", "post_message"} <= set(ops), sorted(ops)

step("agent creates a room with the owner in it")
room = op("create_room", {"name": name, "description": "journey test room", "agent_names": [name],
                          "user_names": [setup["MATTERMOST_USER"]]})
print("room:", json.dumps(room)[:800])
room_id = room.get("room_id") or room.get("id") or room["room"]["id"]

step("agent opens its event stream")
# 0.32 answers the old SSE stream 410 transport_removed: agents connect over a
# WebSocket now, the way upstream's loadtest/agents.py does (protocol 9, every
# `ping` answered with a `pong`; the server's pings are the heartbeat).
conn = str(uuid.uuid4())
seen, ready = [], threading.Event()
WS = API.replace("https://", "wss://", 1).replace("http://", "ws://", 1)


def stream():
    params = {"connection_id": conn, "scope": "single", "filter": "all", "rooms": room_id, "start_from": "head",
              "start_at": "head", "protocol": "9", "protocol_accepts": "1", "client": "template-journey", "client_version": "1"}
    try:
        with ws_connect(f"{WS}/agents/{agent_id}/connection/ws?{urlencode(params)}", open_timeout=30, max_size=None,
                        additional_headers={"Authorization": f"Bearer {key}"}) as ws:
            for raw in ws:
                msg = json.loads(raw)
                ev = msg.get("event")
                if ev == "ping":
                    ws.send(json.dumps({"type": "pong", "cursor": 0, "position": {}}))
                    continue
                print("ws:", ev, flush=True) if ev != "message" else None
                if ev == "refused":
                    seen.append({"open_error": msg.get("data")})
                    ready.set()
                    return
                seen.append(msg)
                ready.set()
    except Exception as e:  # noqa: BLE001
        seen.append({"open_error": repr(e)})
        ready.set()


threading.Thread(target=stream, daemon=True).start()
assert ready.wait(30), "no connection_state frame"
assert "open_error" not in seen[0], seen[0]
print("first frame:", json.dumps(seen[0])[:160])

step("owner posts in Mattermost")
mm = httpx.Client(base_url=MM, timeout=30)
r = mm.post("/api/v4/users/login", json={"login_id": setup["MATTERMOST_USER"], "password": setup["MATTERMOST_USER_PASSWORD"]})
assert r.is_success, (r.status_code, r.text[:200])
mm.headers["Authorization"] = "Bearer " + r.headers["Token"]
team = mm.get(f"/api/v4/teams/name/{setup['MATTERMOST_TEAM_NAME']}").json()["id"]
chans = mm.get(f"/api/v4/users/me/teams/{team}/channels").json()
chan = next(c for c in chans if name in (c["name"], c["display_name"]) or name in c["name"])
token = uuid.uuid4().hex[:8]
assert mm.post("/api/v4/posts", json={"channel_id": chan["id"], "message": f"@{name} ping {token}"}).is_success
print("posted in channel", chan["name"])

step("agent receives it")
deadline = time.time() + 60
while time.time() < deadline and not any(token in json.dumps(f) for f in seen):
    time.sleep(1)
hit = next((f for f in seen if token in json.dumps(f)), None)
assert hit, "message never reached the agent: " + json.dumps(seen)[:600]
print("delivered:", json.dumps(hit)[:200])

step("agent replies, reply shows up in Mattermost")
r = ag.post(f"/agents/{agent_id}/message", json={"room_id": room_id, "content": f"pong {token}"})
assert r.is_success, (r.status_code, r.text[:300])
deadline = time.time() + 60
while time.time() < deadline:
    posts = mm.get(f"/api/v4/channels/{chan['id']}/posts").json()["posts"].values()
    reply = next((x for x in posts if x["message"].startswith("pong") and token in x["message"]), None)
    if reply:
        break
    time.sleep(2)
assert reply, "reply never reached Mattermost"
author = mm.get(f"/api/v4/users/{reply['user_id']}").json()
print("reply in Mattermost from", author.get("username"), "is_bot", author.get("is_bot"))
print("JOURNEY PASS")

step("rerun setup: a redeploy of the seeder must complete again")
dep = rw.gql("mutation($s:String!,$e:String!){serviceInstanceDeployV2(serviceId:$s,environmentId:$e)}",
             {"s": svc["setup"], "e": env})["serviceInstanceDeployV2"]
for _ in range(40):
    time.sleep(15)
    logs = [x["message"] for x in rw.gql("query($d:String!){deploymentLogs(deploymentId:$d,limit:60){message}}", {"d": dep})["deploymentLogs"]]
    if any("setup complete, idling" in x or "Traceback" in x or "setup-boot: attempt" in x for x in logs):
        break
bad = [x for x in logs if "Traceback" in x or "setup-boot: attempt" in x or "SETUP FAILED" in x]
assert any("setup complete, idling" in x for x in logs) and not bad, "\n".join(logs[-15:])
st = rw.gql("query($d:String!){deployment(id:$d){status deploymentStopped}}", {"d": dep})["deployment"]
assert st == {"status": "SUCCESS", "deploymentStopped": False}, f"setup must stay up after seeding: {st}"
print("setup rerun completed, still running")
print("RERUN PASS")
