# Deploying Whip to EC2

Full walkthrough for a single-instance deployment: launch the box, get the
code and secrets onto it, run the bootstrap script, then turn on HTTPS.

Architecture: nginx is the only thing exposed to the internet, on :80/:443.
It reverse-proxies to the Node web server, which is bound to `127.0.0.1:3000`.
The Python extractor service is bound to `127.0.0.1:8000` and is only ever
called by the Node server — nothing calls it from outside the box. Both run
as systemd services under an unprivileged `whip` user.

```
Internet ──▶ nginx (:80/:443) ──▶ Node server.js (127.0.0.1:3000) ──▶ Python extractor (127.0.0.1:8000)
```

## 1. Launch the EC2 instance

- **AMI:** Ubuntu 22.04 LTS (or newer) — the bootstrap script assumes `apt`.
- **Instance type:** `t3.small` is enough for a demo (Node + FastAPI + nginx idle most of the time).
- **Storage:** default 8–20 GB gp3 is fine.
- **Key pair:** create or reuse one you have the private key for — you'll need it to SSH in.

## 2. Security group

Only open what's actually reachable from the internet:

| Port | Source | Purpose |
| --- | --- | --- |
| 22 | your IP only | SSH |
| 80 | 0.0.0.0/0 | HTTP (nginx; also used for the Let's Encrypt HTTP-01 challenge) |
| 443 | 0.0.0.0/0 | HTTPS (nginx) |

Do **not** open 3000 or 8000 — the Node server and the Python extractor are
never meant to be reached directly. `deploy/setup-ec2.sh` binds them to
`127.0.0.1` regardless, so this is belt-and-suspenders, but keep the security
group tight anyway.

If you have a domain, point an A record at the instance's public IP now —
DNS propagation can take a few minutes, and you'll need it resolving before
the HTTPS step.

## 3. Get the code and secrets onto the box

SSH in:

```bash
ssh -i /path/to/key.pem ubuntu@<instance-public-ip>
```

Clone the repo to the path the bootstrap script expects (`/opt/whip/app` by default):

```bash
sudo mkdir -p /opt/whip
sudo chown "$USER" /opt/whip
git clone <your-repo-url> /opt/whip/app
```

Copy your secrets in. From your local machine (not the instance):

```bash
scp -i /path/to/key.pem .env ubuntu@<instance-public-ip>:/opt/whip/app/.env
scp -i /path/to/key.pem data/best_model.joblib ubuntu@<instance-public-ip>:/opt/whip/app/data/best_model.joblib
```

`.env` needs real values for `CONGRESS_API_KEY` and `ANTHROPIC_API_KEY` (see
`.env.example`). The user profile itself (age, ZIP, race, gender, interests)
never touches the server at all — it lives entirely in each visitor's
browser `localStorage`, so there's nothing to provision or back up for it.

**Set a demo passcode before this instance is reachable from the internet.**
Without it, anyone who finds the URL can trigger `/api/extract`,
`/api/classify`, and `/api/summarize` — all three spend your
`ANTHROPIC_API_KEY`. In `.env`, set:

```bash
DEMO_PASSCODE=pick-something-only-you-share
DEMO_COOKIE_SECRET=$(openssl rand -hex 32)
```

With both set, every route — the app pages and all `/api/*` routes — is
gated behind a passcode page (`gate.html`) until the visitor enters it once;
a signed cookie then remembers them for 30 days. Leaving either blank turns
the gate off (that's the local-dev default — don't leave it off in
production). Also set a spend limit on the Anthropic key itself
(console.anthropic.com → workspace budget) as a backstop.

## 4. Run the bootstrap script

Back on the instance:

```bash
cd /opt/whip/app
sudo ./deploy/setup-ec2.sh
```

This installs Node 20.x, Python 3 + venv, and nginx; creates an unprivileged
`whip` system user and hands it ownership of `/opt/whip`; runs `npm ci` and
builds the Python virtualenv; installs `whip-web.service` and
`whip-extractor.service` into systemd (enabled + started); and installs
`deploy/nginx-whip.conf` as the active nginx site. It's idempotent — re-run
it any time after a `git pull` to pick up new dependencies.

Check it came up clean:

```bash
sudo systemctl status whip-web whip-extractor nginx
curl -s http://localhost/          # through nginx — 302 to /gate.html if DEMO_PASSCODE is set
```

Visit `http://<instance-public-ip>/` in a browser — if you set a passcode
you should land on the "This is a private demo" page; enter it and you
should reach the Whip onboarding page.

Logs, if something's off:

```bash
sudo journalctl -u whip-web -f
sudo journalctl -u whip-extractor -f
```

## 5. Turn on HTTPS

Requires a domain pointed at the instance (step 2). Install certbot and let
it configure nginx for you:

```bash
sudo apt-get install -y certbot python3-certbot-nginx
sudo certbot --nginx -d your-domain.example.com
```

Certbot edits `/etc/nginx/sites-available/whip` in place: it adds a `:443`
server block with the issued certificate and redirects `:80` traffic to
`:443`. It also installs a systemd timer that renews the certificate
automatically — confirm it's there with:

```bash
systemctl list-timers | grep certbot
sudo certbot renew --dry-run
```

That's it — `https://your-domain.example.com/` should now serve the app.

## Redeploying after a code change

```bash
cd /opt/whip/app
git pull
sudo ./deploy/setup-ec2.sh          # re-installs deps if package.json/requirements.txt changed
sudo systemctl restart whip-web whip-extractor
```
