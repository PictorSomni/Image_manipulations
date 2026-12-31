#!/bin/sh
# Sauvegarde de nuit sur la microSD du Pi (cron 3 h).
# - data-AAAA-MM-JJ.tar.gz : données perso + Hub + config, 14 nuits gardées.
# - cles-AAAA-MM-JJ.tar.gz.gpg : clés en clair, chiffrées pour la clé GPG
#   de pass (la clé privée est dans ~/.gnupg de l'archive data).
# - partage/ : miroir de ~/partage (trop lourd pour 14 copies) ; fichiers
#   modifiés ou supprimés gardés dans partage-anciens/AAAA-MM-JJ/.
# Restauration : tar xzf data-….tar.gz -C ~ ; gpg -d cles-….gpg | tar x -C ~
set -e
SD="${SAUVEGARDE_SD:-/media/pictorsomni/EFCA-7BF9}"
D=$(date +%F)
if ! mountpoint -q "$SD"; then
    echo "$(date) microSD absente : pas de sauvegarde" >&2
    exit 1
fi
mkdir -p "$SD/pi"
cd "$HOME"
tar czf "$SD/pi/data-$D.tar.gz.tmp" --ignore-failed-read \
    --exclude=__pycache__ --exclude=claude_cwd \
    .pictor_perso.json .pictor_shares.json hub_sync notion_backup \
    task_files .claude/projects/-home-pictorsomni/memory \
    .claude/CLAUDE.md .claude/settings.json .password-store .gnupg \
    .config/systemd/user/hub-mobile.service .config/systemd/user/quiz.service \
    bin briefing.md briefing_mails.json .briefing_prompt.txt gmail_important.md .quiz_path \
    .hub_mobile_lastcat.json .claude_web_push.json
crontab -l > "$SD/pi/crontab-$D.txt"
mv "$SD/pi/data-$D.tar.gz.tmp" "$SD/pi/data-$D.tar.gz"
tar cz --ignore-failed-read .hub_sync_key .hub_mobile_pass .notion \
    .claude_web_pi_key .claude_web_pin .claude_web_vapid.pem \
    .config/ImageManipulations/secrets.json 2>/dev/null |
    gpg --batch --yes --trust-model always \
        -r "$(cat .password-store/.gpg-id)" -e -o "$SD/pi/cles-$D.tar.gz.gpg"
rsync -rt --delete --modify-window=2 --backup \
    --backup-dir="$SD/pi/partage-anciens/$D" partage/ "$SD/pi/partage/"
# 14 nuits gardées (et 30 jours pour les anciens fichiers de partage).
find "$SD/pi" -maxdepth 1 -type f -mtime +13 \
    \( -name 'data-*' -o -name 'cles-*' -o -name 'crontab-*' \) -delete
find "$SD/pi/partage-anciens" -mindepth 1 -maxdepth 1 -type d -mtime +30 \
    -exec rm -rf {} + 2>/dev/null || true
echo "$(date) OK $(du -sh "$SD/pi" | cut -f1)"
