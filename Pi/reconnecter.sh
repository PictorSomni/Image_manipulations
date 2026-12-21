#!/bin/bash
# Bouton « Reconnecter » de PictorSomni : coupe la session, même
# figée, la relance avec la conversation en cours et le remote control,
# valide la question de confiance, puis vérifie que le remote est actif.
# Essai à part : S=essai D=/un/dossier REPRISE= bash reconnecter.sh
S=${S:-claude}; D=${D:-$HOME}; REPRISE=${REPRISE---continue}
CLAUDE="$HOME/.local/bin/claude"
# Absent au démarrage (cron), requis par systemd-run.
export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$UID}
ICI=$(dirname "$(readlink -f "$0")")
ecran() { timeout 5 tmux capture-pane -p -t "=$S:" 2>/dev/null; }

pane=$(timeout 5 tmux list-panes -t "=$S" -F '#{pane_pid}' 2>/dev/null)
vieux="$pane $([ -n "$pane" ] && pgrep -P "$(paste -sd, <<< "$pane")")"
timeout 5 tmux kill-session -t "=$S" 2>/dev/null
# tmux lui-même ne répond plus : on arrête son serveur.
[ $? -eq 124 ] && pkill -9 -u "$UID" -x "tmux: server"
sleep 2
for p in $vieux; do kill -9 "$p" 2>/dev/null; done
echo "Ancienne session fermée"

# Scope à part : sinon tmux naît dans le service hub-mobile et meurt
# avec lui (relance de la webapp, MAJ Hub).
systemd-run --user --scope --quiet tmux new-session -d -c "$D" -s "$S" \
    "$CLAUDE $REPRISE --remote-control --chrome; exec bash -l" || exit 1
echo "Claude redémarre…"
S=$S bash "$ICI/claude_trust.sh" >/dev/null 2>&1 &

for i in $(seq 90); do
    sleep 1
    # ponytail: nom de session dans la ligne au-dessus de la saisie =
    # remote actif (comme claude_web._cc), à revoir si Claude Code change.
    if ecran | grep -v '^ *$' | tail -6 | grep -qE '─ [^ ─].* ─' ||
            ecran | grep -qE '^ */remote-control is active'; then
        echo "Remote control actif"
        exit 0
    fi
done
echo "Remote control toujours inactif. Écran de Claude :"
ecran | grep -v '^ *$' | tail -15
exit 1
