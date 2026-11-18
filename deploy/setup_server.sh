#!/usr/bin/env bash
# One-time setup of the demo server (Ubuntu 24.04). Run from the project folder:  bash deploy/setup_server.sh
set -euo pipefail
cd "$(dirname "$0")/.."

echo "== 1/5 Docker + automatic security updates"
if ! command -v docker >/dev/null; then
  sudo apt-get update -y
  sudo apt-get install -y ca-certificates curl unattended-upgrades
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker "$USER"
fi
sudo dpkg-reconfigure -f noninteractive unattended-upgrades || true

echo "== 2/5 Public hostname"
IP=$(curl -fsS https://api.ipify.org || curl -fsS https://ifconfig.me)
SITE="${SITE:-$(echo "$IP" | tr . -).sslip.io}"
echo "public IP $IP -> https://$SITE"

echo "== 3/5 .env (created once; existing values are kept)"
if [ ! -f .env ]; then
  cp .env.example .env
  TOKEN=$(openssl rand -hex 24); S3KEY=$(openssl rand -hex 12); S3SECRET=$(openssl rand -hex 24); CB=$(openssl rand -hex 24)
  sed -i "s#^API_TOKEN=.*#API_TOKEN=$TOKEN#; s#^PUBLIC_BASE_URL=.*#PUBLIC_BASE_URL=https://$SITE#; \
          s#^S3_PUBLIC_ENDPOINT_URL=.*#S3_PUBLIC_ENDPOINT_URL=https://$SITE#; s#^S3_ACCESS_KEY=.*#S3_ACCESS_KEY=$S3KEY#; \
          s#^S3_SECRET_KEY=.*#S3_SECRET_KEY=$S3SECRET#; s#^CALLBACK_SECRET=.*#CALLBACK_SECRET=$CB#; \
          s#^ALLOW_FAULT_INJECTION=.*#ALLOW_FAULT_INJECTION=true#; s#^WORKERS=.*#WORKERS=2#" .env
  echo "SITE=$SITE" >> .env
fi
grep -q '^SITE=' .env || echo "SITE=$SITE" >> .env

echo "== 4/5 Build and start"
sudo docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build

echo "== 5/5 Wait for readiness"
for i in $(seq 1 60); do
  if curl -fsS "http://localhost/ready" -H "Host: $SITE" >/dev/null 2>&1 || curl -fsSk "https://$SITE/ready" >/dev/null 2>&1; then
    break; fi; sleep 5; done
curl -fsSk "https://$SITE/health" && echo
echo
echo "Demo URL:   https://$SITE/docs"
echo "API token:  stored in .env as API_TOKEN (send it as 'Authorization: Bearer <token>')"
