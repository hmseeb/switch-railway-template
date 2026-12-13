"""setup seeder shim for Railway, run as `printenv SETUP_BOOT > /tmp/boot.py && exec python -u /tmp/boot.py`.

Upstream's /setup.py starts every run by creating the Mattermost admin and treats
400/409 as "already exists". This template turns Mattermost open signup off, so
on every rerun Mattermost refuses with 403 `no_open_server` instead and the
seeder crashes. Rewrite exactly that refusal to 409; a wrong admin password
still fails loudly at the login that follows.

MATTERMOST_TEAM_NAME becomes the team's URL name, which Mattermost only accepts as
lowercase letters, digits and hyphens. Deployers type "Acme Inc" in the deploy
form, the team is refused, and the whole bridge setup dies with it (found
2026-10-27). So the name is turned into a valid slug before upstream reads it,
and what was typed is kept as the team's display name.

After seeding, it switches Mattermost Calls on for everyone (the plugin's
DefaultEnabled has no env variable), once: an admin who turns it off later keeps
it off. Config lives on Mattermost's volume (MM_CONFIG), so it survives redeploys.

It never exits: success or failure, it idles afterwards (see main()).
test/setup_idle.py checks that.
"""
import os
import re
import runpy
import signal
import sys
import threading
import time
import traceback

import httpx

_post = httpx.Client.post


def _post_tolerating_closed_signup(self, url, *args, **kwargs):
    resp = _post(self, url, *args, **kwargs)
    if (resp.status_code == 403 and str(url).endswith("/api/v4/users")
            and "no_open_server" in resp.text):
        print("setup-boot: Mattermost signup is closed, so the admin already exists", flush=True)
        resp.status_code = 409
    return resp


httpx.Client.post = _post_tolerating_closed_signup

TEAM_TYPED = os.environ.get("MATTERMOST_TEAM_NAME", "")
TEAM_SLUG = re.sub(r"[^a-z0-9]+", "-", TEAM_TYPED.lower()).strip("-")[:64] or "team"
if len(TEAM_SLUG) < 2:
    TEAM_SLUG = "team"
if TEAM_SLUG != TEAM_TYPED:
    print(f"setup-boot: team name {TEAM_TYPED!r} becomes {TEAM_SLUG!r} in URLs", flush=True)
    os.environ["MATTERMOST_TEAM_NAME"] = TEAM_SLUG
    _post_closed = httpx.Client.post

    def _post_with_typed_team_name(self, url, *args, **kwargs):
        body = kwargs.get("json")
        if str(url).endswith("/api/v4/teams") and isinstance(body, dict) and body.get("name") == TEAM_SLUG:
            kwargs["json"] = {**body, "display_name": TEAM_TYPED.strip() or TEAM_SLUG}
        return _post_closed(self, url, *args, **kwargs)

    httpx.Client.post = _post_with_typed_team_name



def enable_calls_by_default():
    mm = httpx.Client(base_url=os.environ["MATTERMOST_URL"] + "/api/v4", timeout=30)
    r = mm.post("/users/login", json={"login_id": os.environ["MATTERMOST_ADMIN_USER"], "password": os.environ["MATTERMOST_ADMIN_PASSWORD"]})
    r.raise_for_status()
    mm.headers["Authorization"] = "Bearer " + r.headers["Token"]
    cfg = mm.get("/config")
    cfg.raise_for_status()
    cfg = cfg.json()
    calls = cfg["PluginSettings"].setdefault("Plugins", {}).setdefault("com.mattermost.calls", {})
    if "defaultenabled" in calls:
        return print(f"setup-boot: Calls default left as {calls['defaultenabled']}", flush=True)
    calls["defaultenabled"] = True
    mm.put("/config", json=cfg).raise_for_status()
    print("setup-boot: Calls enabled for everyone", flush=True)


def seed():
    """One full seeding pass. Returns True on success, False on failure (logged)."""
    try:
        runpy.run_path(os.environ.get("SETUP_SCRIPT", "/setup.py"), run_name="__main__")
    except SystemExit as e:  # upstream exits 1 on failure; tolerate an explicit exit 0
        if e.code not in (0, None):
            print(f"setup-boot: seeder exited with {e.code}", flush=True)
            return False
    except Exception:
        traceback.print_exc()
        return False
    try:
        enable_calls_by_default()
    except Exception:
        traceback.print_exc()
        return False
    return True


def main():
    """Never exit. Every container exit is a data point against template health, and a
    failing seeder under ON_FAILURE used to exit up to 10 times in a row (Agent Switch
    fell to 29%). Retry in-process, then idle with the result in the logs. Editing any
    setup variable redeploys this service, which reruns the seeder."""
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    attempts = int(os.environ.get("SETUP_ATTEMPTS", "5"))
    wait = float(os.environ.get("SETUP_RETRY_SECONDS", "30"))
    for n in range(1, attempts + 1):
        if seed():
            print("setup-boot: setup complete, idling (nothing else to do; this service stays up on purpose)", flush=True)
            break
        print(f"setup-boot: attempt {n}/{attempts} failed", flush=True)
        if n < attempts:
            time.sleep(wait)
    else:
        print(f"setup-boot: SETUP FAILED after {attempts} attempts; see the errors above. "
              "Fix the setup variables; saving a change reruns setup. Idling.", flush=True)
    threading.Event().wait()


if __name__ == "__main__":
    main()
