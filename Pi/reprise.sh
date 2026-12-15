#!/bin/sh
# Remet hub-sync, Hub mobile et Pictor Somni en route sur cette machine
# (Raspberry Pi OS / Linux, ou Mac) depuis le disque de secours, sans
# internet. À lancer depuis le disque :  sh /chemin/PictorSecours/reprise.sh
#
# Ne remplace rien d'existant parmi les clés (~/.ssh, ~/.gnupg…) ; les
# données remplacées sont gardées en « .avant-reprise ».
set -e
K="$(cd "$(dirname "$0")" && pwd)"
REPO="$HOME/Documents/GitHub/Image_manipulations"
OS=$(uname)
[ "$OS" = Darwin ] && export PATH="/opt/homebrew/bin:/usr/local/bin:\
/Applications/Tailscale.app/Contents/MacOS:$PATH"

echo "== 1/5 Clés (ta phrase secrète va être demandée)"
if [ -f "$K/secrets.tar.gz.gpg" ] && command -v gpg >/dev/null; then
    G=$(mktemp -d); S=$(mktemp -d); chmod 700 "$G"
    GNUPGHOME="$G" gpg --batch --quiet --import "$K/.kit-secours.asc"
    GNUPGHOME="$G" gpg --quiet -d "$K/secrets.tar.gz.gpg" | tar xz -C "$S"
    rsync -a --ignore-existing "$S/" "$HOME/"
    rm -rf "$G" "$S"
else
    echo "   (pas de clés ou pas de gpg : à remettre à la main)"
fi

echo "== 2/5 Données"
rsync -rt --backup --suffix=.avant-reprise "$K/donnees/" "$HOME/"

echo "== 3/5 Code"
if [ ! -d "$REPO/.git" ]; then
    mkdir -p "$(dirname "$REPO")"
    git clone -q "$K/code/Image_manipulations.bundle" "$REPO"
    git -C "$REPO" remote set-url origin \
        git@github.com:PictorSomni/Image_manipulations.git
fi
for f in server.py tasks.py check_pi.py; do
    ln -sf "$REPO/Pi/$f" "$HOME/hub_sync/$f"
done

echo "== 4/5 Python"
V="$HOME/.hub_mobile_venv"
[ -x "$V/bin/python" ] || python3 -m venv --system-site-packages "$V"
"$V/bin/python" -c "import cryptography, keyring, PIL" 2>/dev/null ||
    "$V/bin/pip" install -q cryptography keyring pillow ||
    echo "   (paquets Python manquants : internet nécessaire)"

echo "== 5/5 Lancement"
if [ "$OS" = Linux ] && command -v systemctl >/dev/null; then
    sudo cp "$HOME/hub-sync.service" /etc/systemd/system/
    sudo systemctl daemon-reload
    sudo systemctl enable --now hub-sync
    sudo loginctl enable-linger "$(id -un)"
    systemctl --user daemon-reload
    systemctl --user enable --now hub-mobile
    systemctl --user enable --now quiz 2>/dev/null || true
    crontab "$HOME/crontab.txt"
    TS="sudo tailscale"
else
    L="$HOME/pi-reprise-logs"; mkdir -p "$L"
    (cd "$HOME/hub_sync" && HUB_SYNC_SECOURS=1 nohup python3 server.py \
        > "$L/hub-sync.log" 2>&1 &)
    (cd "$REPO/Mobile" && nohup "$V/bin/python" mobile.py \
        > "$L/hub-mobile.log" 2>&1 &)
    echo "   Journaux : $L (arrêt : redémarrer le Mac)"
    TS="tailscale"
fi
if command -v tmux >/dev/null && command -v claude >/dev/null; then
    tmux has-session -t claude 2>/dev/null ||
        tmux new -d -s claude -c "$HOME" claude
fi

# Mêmes adresses que le Pi si cette machine porte son nom/IP Tailscale
# (voir LISEZMOI_secours.md).
if command -v ${TS##* } >/dev/null; then
    IP=$(${TS##* } ip -4 | head -1)
    $TS serve --bg --https=10000 "http://$IP:8551" || true
    $TS funnel --bg 8550 || true
    $TS funnel --bg --https=8443 --set-path=/hub 8095 || true
    echo "== Prêt : Pictor Somni https://$($TS status --json |
        python3 -c 'import json,sys;print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))'):10000"
else
    echo "== Prêt (Tailscale absent : adresses locales seulement)"
fi
