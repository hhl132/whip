#!/usr/bin/env bash
# Whip — one-shot EC2 bootstrap.
#
# Installs Node, Python, and nginx; creates an unprivileged service user;
# builds the Python venv; installs the systemd units and nginx config from
# this deploy/ folder; enables and starts everything.
#
# Prerequisites (see deploy/DEPLOY.md for the full walkthrough):
#   - Ubuntu 22.04+ EC2 instance
#   - The repo already cloned to APP_DIR (default /opt/whip/app)
#   - APP_DIR/.env already in place with CONGRESS_API_KEY + ANTHROPIC_API_KEY
#   - APP_DIR/data/best_model.joblib already in place (vote-prediction model)
#
# Usage:
#   sudo ./deploy/setup-ec2.sh
#   sudo APP_DIR=/opt/whip/app SERVICE_USER=whip ./deploy/setup-ec2.sh
#
# Safe to re-run — every step is idempotent.
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "✗ Run this as root: sudo ./deploy/setup-ec2.sh" >&2
  exit 1
fi

APP_DIR="${APP_DIR:-/opt/whip/app}"
SERVICE_USER="${SERVICE_USER:-whip}"
NODE_MAJOR="${NODE_MAJOR:-20}"
DEPLOY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ ! -f "$APP_DIR/server.js" ]]; then
  echo "✗ No server.js found at $APP_DIR — clone the repo there first (see deploy/DEPLOY.md)." >&2
  exit 1
fi
if [[ ! -f "$APP_DIR/.env" ]]; then
  echo "✗ No $APP_DIR/.env found — copy .env.example there and fill in your keys first." >&2
  exit 1
fi

echo "▶ Installing system packages (nginx, python3, git)…"
apt-get update -qq
apt-get install -y -qq ca-certificates curl gnupg git nginx python3 python3-venv python3-pip

if ! command -v node >/dev/null 2>&1 || [[ "$(node -v)" != v${NODE_MAJOR}.* ]]; then
  echo "▶ Installing Node.js ${NODE_MAJOR}.x…"
  curl -fsSL "https://deb.nodesource.com/setup_${NODE_MAJOR}.x" | bash -
  apt-get install -y -qq nodejs
else
  echo "▶ Node.js ${NODE_MAJOR}.x already installed, skipping."
fi

echo "▶ Creating unprivileged service user '${SERVICE_USER}'…"
if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
  useradd --system --home-dir "$(dirname "$APP_DIR")" --shell /usr/sbin/nologin "$SERVICE_USER"
fi
chown -R "$SERVICE_USER:$SERVICE_USER" "$(dirname "$APP_DIR")"

echo "▶ Installing Node dependencies…"
sudo -u "$SERVICE_USER" bash -c "cd '$APP_DIR' && npm ci --omit=dev"

echo "▶ Building Python virtualenv…"
sudo -u "$SERVICE_USER" bash -c "
  cd '$APP_DIR' &&
  python3 -m venv .venv &&
  .venv/bin/pip install --quiet --upgrade pip &&
  .venv/bin/pip install --quiet -r extractor_service/requirements.txt
"

echo "▶ Installing systemd units…"
sed "s#{{APP_DIR}}#$APP_DIR#g; s#{{SERVICE_USER}}#$SERVICE_USER#g" \
  "$DEPLOY_DIR/whip-extractor.service" > /etc/systemd/system/whip-extractor.service
sed "s#{{APP_DIR}}#$APP_DIR#g; s#{{SERVICE_USER}}#$SERVICE_USER#g" \
  "$DEPLOY_DIR/whip-web.service" > /etc/systemd/system/whip-web.service
systemctl daemon-reload
systemctl enable --now whip-extractor.service
systemctl enable --now whip-web.service

echo "▶ Installing nginx config…"
cp "$DEPLOY_DIR/nginx-whip.conf" /etc/nginx/sites-available/whip
ln -sf /etc/nginx/sites-available/whip /etc/nginx/sites-enabled/whip
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl reload nginx || systemctl restart nginx

echo ""
echo "✔ Done."
echo "  whip-extractor: $(systemctl is-active whip-extractor.service)"
echo "  whip-web:       $(systemctl is-active whip-web.service)"
echo "  nginx:          $(systemctl is-active nginx)"
echo ""
echo "  Visit http://<this-instance-public-ip-or-domain>/"
echo "  For HTTPS, see the 'Turn on HTTPS' section of deploy/DEPLOY.md."
