#!/bin/sh
# Prepara o volume /data e executa o comando sem privilégios de root.
set -e

mkdir -p /data/entrada /data/saida /data/entrada-stt /data/saida-stt 2>/dev/null || true

if [ "$(id -u)" = "0" ]; then
    # As subpastas podem ter sido criadas pelo root mesmo se /data já pertencer ao app.
    for folder in /data /data/entrada /data/saida /data/entrada-stt /data/saida-stt; do
        if [ -d "$folder" ] && [ "$(stat -c %u "$folder")" != "1000" ]; then
            chown -R 1000:1000 "$folder" 2>/dev/null || echo "aviso: não foi possível ajustar as permissões de $folder"
        fi
    done
    export HOME=/home/app
    # drop privileges without extra packages (gosu/setpriv)
    exec python -c 'import os, sys; os.setgroups([]); os.setgid(1000); os.setuid(1000); os.execvp(sys.argv[1], sys.argv[1:])' "$@"
fi

exec "$@"
