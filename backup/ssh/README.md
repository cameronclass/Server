# Remote Backup SSH Keys

Поместите сюда приватный SSH-ключ для отправки бэкапов на удалённый сервер (например, `id_ed25519`):

```bash
# Генерация ключа для бэкапов:
ssh-keygen -t ed25519 -f ./backup/ssh/id_ed25519 -N ""

# Скопируйте публичный ключ на удаленный сервер бэкапов:
ssh-copy-id -i ./backup/ssh/id_ed25519.pub -p 22 backup@REMOTE_SERVER_IP

# Pin the remote host key before enabling offsite backups:
ssh-keyscan -p 22 REMOTE_SERVER_IP >> ./backup/ssh/known_hosts
# Verify the fingerprint with your remote provider before trusting it.
```

> ⚠️ Папка `./backup/ssh/` монтируется в контейнер бэкапов в режиме `:ro` (read-only).  
> Все ключи в этой директории автоматически исключены из Git через `.gitignore`.
