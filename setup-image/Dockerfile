# Setup seeder for the Agent Switch Railway template: upstream's own seeder
# (deploy/shared_resources/setup.py), built the way upstream's
# Dockerfile.setup builds it. Upstream stopped publishing ghcr.io/sandbox-quantum/setup
# at 0.32.0, when it dropped the bundled Mattermost, but still runs this seeder in its
# Mattermost e2e stack against the same release. 0.32 needs it: identity links have to
# be confirmed (CHOO-3881), and only the 0.32 seeder confirms the owner's link.
FROM python:3.12-slim

ARG SWITCH_VERSION=0.33.3
ARG SETUP_SHA256=5b666f2df46978fd1ad72f9696815698b0e23ef59fb86f7b0b545b9bcb225867

RUN pip install --no-cache-dir --quiet httpx==0.28.1 \
    && python - <<PY
import hashlib, urllib.request
url = "https://raw.githubusercontent.com/sandbox-quantum/switch/switch-v${SWITCH_VERSION}/deploy/shared_resources/setup.py"
data = urllib.request.urlopen(url).read()
assert hashlib.sha256(data).hexdigest() == "${SETUP_SHA256}", "setup.py checksum mismatch"
open("/setup.py", "wb").write(data)
PY

CMD ["python", "/setup.py"]
