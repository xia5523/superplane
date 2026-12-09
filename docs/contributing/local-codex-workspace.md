# Local Codex workspace

Use ordinary SuperPlane canvases on a trusted LAN. The SuperPlane container sends
prompts over a private Unix socket. The host process runs Codex in one Git
checkout with the host user's existing Codex session.

## Host setup

Run these commands in Bash in the SuperPlane checkout. Use the same OS account
that runs Codex. Set the LAN address, the email of an existing SuperPlane
account, and the Git checkout that Codex may edit.

```bash
export SUPERPLANE_DEV_WEB_BIND=192.168.1.10
export SUPERPLANE_DEV_AUX_BIND=127.0.0.1
export BASE_URL=http://192.168.1.10:8000
export JWT_SECRET="$(openssl rand -hex 32)"
export SESSION_SECRET="$(openssl rand -hex 32)"
export SUPERPLANE_LOCAL_WORKSPACE_EMAIL='owner@example.com'
socket_directory="$(mktemp -d /tmp/superplane-codex.XXXXXXXX)"
export SUPERPLANE_LOCAL_CODEX_SOCKET="$socket_directory/codex.sock"
repository='/absolute/path/to/git-checkout'

codex login status
python3 scripts/local-codex-bridge.py \
  --socket "$SUPERPLANE_LOCAL_CODEX_SOCKET" \
  --repository "$repository" &
```

Run `make dev.up`, `make dev.setup`, and `make dev.server` in the same shell.
For a persistent setup, store these settings in the checkout's untracked
`.env` file and restrict its permissions to the host account. Keep both
session secrets stable across restarts.

## Open SuperPlane

Open the LAN address and use your existing SuperPlane session or credentials.
The host operator can create a one-use sign-in link for the configured account.

```bash
bash scripts/local-workspace-link.sh
```

Open the link in a browser on the LAN within 30 minutes. The link signs you in
and opens SuperPlane. Return to the LAN address while the session is active.

## Run Codex

Add **Run Local Codex** after **Manual Run** or another trigger. Enter a prompt.
Each execution has a four-minute limit. The host process handles one execution
at a time in the configured Git checkout.
