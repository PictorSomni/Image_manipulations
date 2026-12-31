#!/bin/sh
# Kit de secours sur le disque externe branché au Mac de la maison
# (cron horaire). Tout ce qu'il faut pour remettre le Pi en route ailleurs,
# sans internet : données, code, clés chiffrées, script de reprise.
#
# Le disque est reconnu à son dossier PictorSecours/ (à la racine).
# Copie si la dernière date de plus de 7 jours (ou `kit_secours.sh maintenant`)
# et rappel dans PictorSomni après 14 jours sans copie.
#
# Sur le disque, PictorSecours/ :
#   donnees/          miroir (seuls les changements sont copiés)
#   anciens/          3 dernières copies des données essentielles
#   secrets.tar.gz.gpg clés + pass + GnuPG, pour la clé « Kit secours »
#   kit-secours.asc   cette clé, protégée par la phrase secrète de Charles
#   code/             dépôt Image_manipulations (git bundle)
#   reprise.sh, LISEZMOI.md
set -e
MAC="${KIT_MAC:-charless-mac-mini}"
LAST="$HOME/.kit_secours_last"
REPO="$HOME/Documents/GitHub/Image_manipulations"
KEY="Kit secours Pictor"
SSH="ssh -o BatchMode=yes -o ConnectTimeout=8"

notify() {
    (cd "$REPO/Mobile" && python3 -c \
        "import sys, push; push.send(sys.argv[1], sys.argv[2])" "$1" "$2") \
        >/dev/null 2>&1 || true
}

age_days() {
    [ -f "$LAST" ] || { echo 999; return; }
    echo $(( ($(date +%s) - $(stat -c %Y "$LAST")) / 86400 ))
}

AGE=$(age_days)
VOL=$($SSH "$MAC" 'for v in /Volumes/*; do
    [ -d "$v/PictorSecours" ] && echo "$v" && break; done' 2>/dev/null || true)
if [ -z "$VOL" ]; then
    # Rappel une fois par jour, le matin, au-delà de 14 jours.
    if [ "$AGE" -ge 14 ] && [ "$(date +%H)" = "09" ]; then
        notify "Kit de secours" \
            "Dernière copie il y a $AGE jours : branche le disque au Mac."
    fi
    exit 0
fi
if [ "$1" != "maintenant" ] && [ "$AGE" -lt 7 ]; then
    exit 0
fi

DEST="$VOL/PictorSecours"
RS="rsync -rt --modify-window=2 -e \"$SSH\""
D=$(date +%F)
cd "$HOME"
echo "$(date) copie vers $MAC:$DEST"

# 1. Données (sans secret), en miroir.
eval $RS --delete --relative --exclude=__pycache__ --exclude=claude_cwd \
    .pictor_perso.json .pictor_shares.json hub_sync notion_backup \
    task_files partage .claude/projects/-home-pictorsomni/memory \
    .claude/CLAUDE.md .claude/settings.json \
    .config/systemd/user/hub-mobile.service \
    .config/systemd/user/quiz.service bin briefing.md briefing_mails.json \
    .briefing_prompt.txt gmail_important.md .quiz_path \
    .hub_mobile_lastcat.json .claude_web_push.json \
    "\"$MAC:$DEST/donnees/\"" 2>&1 | grep -v "No such file" || true
T=$(mktemp -d)
crontab -l > "$T/crontab.txt"
cp /etc/systemd/system/hub-sync.service "$T/"
eval $RS "$T/crontab.txt" "$T/hub-sync.service" "\"$MAC:$DEST/donnees/\""

# 2. Données essentielles datées, 3 gardées.
tar czf "$T/$D.tar.gz" --exclude=__pycache__ --exclude=claude_cwd \
    .pictor_perso.json .pictor_shares.json hub_sync notion_backup
$SSH "$MAC" "mkdir -p '$DEST/anciens' '$DEST/code'"
eval $RS "$T/$D.tar.gz" "\"$MAC:$DEST/anciens/\""
$SSH "$MAC" "cd '$DEST/anciens' && ls -1 *.tar.gz | sort -r | tail -n +4 |
    while read f; do rm -f \"\$f\"; done"

# 3. Secrets, chiffrés pour la clé du kit (phrase secrète de Charles).
if gpg --list-keys "$KEY" >/dev/null 2>&1; then
    tar cz --ignore-failed-read .hub_sync_key .hub_mobile_pass .notion \
        .claude_web_pi_key .claude_web_pin .claude_web_vapid.pem \
        .config/ImageManipulations/secrets.json .password-store .gnupg \
        .ssh 2>/dev/null |
        gpg --batch --yes --trust-model always -r "$KEY" -e \
            -o "$T/secrets.tar.gz.gpg"
    # Clé privée exportée une fois par Charles (protégée par sa phrase).
    eval $RS "$T/secrets.tar.gz.gpg" "$HOME/.kit-secours.asc" \
        "\"$MAC:$DEST/\""
    SECRETS=""
else
    SECRETS=" (sans les clés : clé « $KEY » pas encore créée)"
fi

# 4. Code (seulement s'il a changé) + script de reprise.
HEAD=$(git -C "$REPO" rev-parse HEAD)
if [ "$(cat "$HOME/.kit_secours_head" 2>/dev/null)" != "$HEAD" ]; then
    git -C "$REPO" bundle create "$T/Image_manipulations.bundle" --all \
        2>/dev/null
    eval $RS "$T/Image_manipulations.bundle" "\"$MAC:$DEST/code/\""
    echo "$HEAD" > "$HOME/.kit_secours_head"
fi
eval $RS "$REPO/Pi/reprise.sh" "$REPO/Pi/LISEZMOI_secours.md" \
    "\"$MAC:$DEST/\""
rm -rf "$T"

touch "$LAST"
echo "$(date) OK$SECRETS"
notify "Kit de secours à jour" "Tu peux débrancher le disque.$SECRETS"
