# Kit de secours PictorSomni

Tout pour remettre hub-sync, Hub mobile et PictorSomni en route sur un autre
Raspberry Pi (n'importe quel modèle) ou sur un Mac, sans internet.

## Ce que contient ce dossier

- `donnees/` : tâches, agenda, listes, caisse, PictorSomni, fichiers
  partagés, mémoire de Claude, config.
- `anciens/` : les 3 dernières copies datées des données essentielles.
- `secrets.tar.gz.gpg` : clés et mots de passe, chiffrés. Il faut ta phrase
  secrète du kit pour les ouvrir : elle est dans
  l'app Mots de passe d'Apple (iCloud).
- `code/` : le dépôt Image_manipulations complet.
- `reprise.sh` : remet tout en place.

## Nouveau Raspberry Pi

1. Raspberry Pi OS, utilisateur **pictorsomni**, nom **pictorsomni**.
2. Si internet : `sudo apt install tmux gnupg rsync git`, Tailscale, et
   Claude Code.
3. Branche ce disque, puis dans un terminal :

```
sh /media/pictorsomni/<disque>/PictorSecours/reprise.sh
```

## Mac

Branche le disque, puis dans le Terminal :

```
sh /Volumes/<disque>/PictorSecours/reprise.sh
```

Il faut `gnupg` (`brew install gnupg tmux`). Sur Mac, pas de mails ni de
Claude dans Hub : seulement les données.

## Garder les mêmes adresses (icônes iPhone/iPad)

Dans la console Tailscale (login.tailscale.com → Machines) :

1. Supprime l'ancien Pi.
2. Renomme la nouvelle machine en **pictorsomni**.
3. ⋯ → Edit IP → **100.124.227.50**.
4. Relance `reprise.sh` (dernière étape : adresses Tailscale).

## Si rien ne marche

Les données sont lisibles telles quelles dans `donnees/` (JSON) et
`donnees/partage/`.
