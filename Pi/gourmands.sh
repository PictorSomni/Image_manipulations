#!/bin/bash
# Note dans le journal les applis gourmandes, seulement quand le Pi force.
# Lecture : journalctl -t gourmands
# Au repos : deux lectures de /proc toutes les 15 s, sans lancer de programme
# (à part sleep). En charge : un seul relevé par minute.
MEM_MIN=${MEM_MIN:-35}      # % de mémoire disponible
CHARGE1=${CHARGE1:-300}     # charge sur 1 min x100 (4 coeurs = 400)
CHARGE5=${CHARGE5:-90}      # charge sur 5 min x100 : une appli qui boucle
while :; do
    while read -r cle val _; do
        case $cle in
            MemTotal:) total=$val ;;
            MemAvailable:) dispo=$val; break ;;
        esac
    done < /proc/meminfo
    read -r c1 c5 _ < /proc/loadavg
    mem=$((dispo * 100 / total))
    if ((mem < MEM_MIN || 10#${c1/./} >= CHARGE1 || 10#${c5/./} >= CHARGE5))
    then
        echo "== mémoire dispo $mem %, charge $c1 (1 min) $c5 (5 min)"
        # 2e passe de top : consommation du moment, pas la moyenne
        COLUMNS=150 timeout 20 top -bcn2 -d1 -w 150 | awk '
            $1 == "PID" { n++; l = 0; next }
            n == 2 && l++ < 4 {
                c = $12; for (i = 13; i <= NF; i++) c = c " " $i
                print "CPU " $9 " % | " substr(c, 1, 100) }'
        timeout 20 ps -eo rss=,args= --sort=-rss | awk 'NR < 5 {
            r = $1; $1 = ""; print "MEM " int(r / 1024) " Mo |" substr($0, 1, 100) }'
        sleep 45
    fi
    sleep 15
done
