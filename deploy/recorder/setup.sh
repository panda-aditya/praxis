#!/usr/bin/env bash
# Set up the order-book recorder on a fresh Ubuntu VM. Run as a sudo-capable user, from
# a checkout of the repo:  sudo bash deploy/recorder/setup.sh
# Safe to run again. It does not touch /etc/praxis/recorder.env once that exists.
set -euo pipefail

repo="$(cd "$(dirname "$0")/../.." && pwd)"

id praxis >/dev/null 2>&1 || useradd --system --create-home --shell /usr/sbin/nologin praxis
install -d -o praxis -g praxis -m 755 /var/lib/praxis /var/lib/praxis/crypto
install -d -o praxis -g praxis -m 755 /home/praxis/.cache

if ! command -v uv >/dev/null 2>&1 || [ ! -x /usr/local/bin/uv ]; then
    curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh
fi

# The code the service runs: only praxis/__init__.py and praxis/crypto/ are needed.
install -d -m 755 /srv/praxis/praxis/crypto
install -m 644 "$repo/praxis/__init__.py" /srv/praxis/praxis/__init__.py
install -m 644 "$repo"/praxis/crypto/*.py /srv/praxis/praxis/crypto/

install -d -m 700 /etc/praxis
if [ ! -f /etc/praxis/recorder.env ]; then
    install -m 600 /dev/null /etc/praxis/recorder.env
    printf 'KRAKEN_API_KEY=\nKRAKEN_API_SECRET=\n' > /etc/praxis/recorder.env
    echo "Fill in /etc/praxis/recorder.env (sudo nano /etc/praxis/recorder.env), then:"
    echo "  sudo systemctl restart praxis-recorder"
fi

# Fetch Python and websockets once as the service user, so the first start is quick.
sudo -u praxis env HOME=/home/praxis /usr/local/bin/uv run --no-project --python 3.12 \
    --with websockets==17.4 python -c "import websockets"

install -m 644 "$repo/deploy/recorder/praxis-recorder.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable praxis-recorder
if grep -q '^KRAKEN_API_KEY=.\+' /etc/praxis/recorder.env; then
    systemctl restart praxis-recorder
    echo "praxis-recorder restarted; follow it with: journalctl -u praxis-recorder -f"
fi
