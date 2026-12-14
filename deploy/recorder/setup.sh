#!/usr/bin/env bash
# Set up the order-book recorder on a fresh Ubuntu VM. Run as a sudo-capable user, from
# a checkout of the repo:  sudo bash deploy/recorder/setup.sh
# Safe to run again. The recorder reads public market data only: it needs no key.
set -euo pipefail

repo="$(cd "$(dirname "$0")/../.." && pwd)"

id praxis >/dev/null 2>&1 || useradd --system --create-home --shell /usr/sbin/nologin praxis
install -d -o praxis -g praxis -m 755 /var/lib/praxis /var/lib/praxis/crypto
install -d -o praxis -g praxis -m 755 /home/praxis/.cache

# A small VM has little memory: add 2 GB of swap once, as a margin.
if [ ! -f /swapfile ] && [ "$(free -m | awk '/^Mem:/ {print $2}')" -lt 4000 ]; then
    fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null
    swapon /swapfile && echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

if ! command -v uv >/dev/null 2>&1 || [ ! -x /usr/local/bin/uv ]; then
    curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh
fi

# The code the service runs: only praxis/__init__.py and praxis/crypto/ are needed.
install -d -m 755 /srv/praxis/praxis/crypto
rm -f /srv/praxis/praxis/crypto/*.py
install -m 644 "$repo/praxis/__init__.py" /srv/praxis/praxis/__init__.py
install -m 644 "$repo"/praxis/crypto/*.py /srv/praxis/praxis/crypto/

# Fetch Python and websockets once as the service user, so the first start is quick.
sudo -u praxis env HOME=/home/praxis /usr/local/bin/uv run --no-project --python 3.12 \
    --with websockets==17.4 python -c "import websockets"

install -m 644 "$repo/deploy/recorder/praxis-recorder.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable praxis-recorder
systemctl restart praxis-recorder
echo "praxis-recorder started; follow it with: journalctl -u praxis-recorder -f"
echo "check a recording with:"
echo "  sudo -u praxis /usr/local/bin/uv run --no-project --python 3.12 \\"
echo "    --directory /srv/praxis python -m praxis.crypto.check --root /var/lib/praxis/crypto"
