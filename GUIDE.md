# Настраиваем VPS вручную

Для **чистого Ubuntu 22.04/24.04 или Debian 12**. Иди сверху вниз: открой шаг, выполни команды, проверь результат. При ошибке остановись.

`SERVER_IP` замени на IP сервера, `YOUR_DOMAIN` на свой домен. Первую SSH-сессию не закрывай до проверки нового входа. `setup.sh` и скрипты установки не нужны.

<details>
<summary><b>1. На своём компьютере: создай SSH-ключ</b></summary>

```bash
ssh-keygen -t ed25519 -f ~/.ssh/server_key -C admin@vps
cat ~/.ssh/server_key.pub
ssh root@SERVER_IP
```

Скопируй строку публичного ключа. Если выдан пользователь `ubuntu`/`debian`, войди им и выполни `sudo -i`.

</details>

<details>
<summary><b>2. На сервере под root: создай пользователя admin</b></summary>

```bash
apt-get update
apt-get install -y sudo openssh-server openssh-client nano
adduser --disabled-password --gecos '' admin
usermod -aG sudo admin
printf 'admin ALL=(ALL) NOPASSWD:ALL\n' > /etc/sudoers.d/90-admin
chmod 440 /etc/sudoers.d/90-admin
visudo -cf /etc/sudoers.d/90-admin
install -d -m 700 -o admin -g admin /home/admin/.ssh
nano /home/admin/.ssh/authorized_keys
```

Вставь публичный ключ из шага 1, сохрани `Ctrl+O`, Enter, выйди `Ctrl+X`. Затем:

```bash
ssh-keygen -l -f /home/admin/.ssh/authorized_keys
chmod 600 /home/admin/.ssh/authorized_keys
chown admin:admin /home/admin/.ssh/authorized_keys
```

**В новой вкладке на своём компьютере:**

```bash
ssh -i ~/.ssh/server_key admin@SERVER_IP
sudo -v
```

Обе команды должны сработать. Дальше работай в этой новой сессии.

</details>

<details>
<summary><b>3. Под admin: отключи парольный вход и вход root</b></summary>

```bash
sudo cp -p /etc/ssh/sshd_config /etc/ssh/sshd_config.before-server
sudo nano /etc/ssh/sshd_config
```

Вставь **в самое начало файла, перед Include**:

```text
PermitRootLogin no
PasswordAuthentication no
KbdInteractiveAuthentication no
AuthenticationMethods publickey
PubkeyAuthentication yes
X11Forwarding no
```

Проверь конфигурацию для своего подключения:

```bash
read -r CLIENT_IP CLIENT_PORT SERVER_ADDR SERVER_PORT <<< "$SSH_CONNECTION"
sudo sshd -t && sudo sshd -T -C "user=admin,addr=$CLIENT_IP,host=$CLIENT_IP,laddr=$SERVER_ADDR,lport=$SERVER_PORT" | grep -E '^(permitrootlogin|passwordauthentication|kbdinteractiveauthentication|authenticationmethods|pubkeyauthentication) '
```

Должно быть: `no`, `no`, `no`, `publickey`, `yes` у соответствующих параметров. При других значениях не продолжай: проверь `Include` и `Match` в SSH-конфигурации.

```bash
sudo sshd -t && sudo systemctl reload ssh
```

Ещё раз войди `ssh -i ~/.ssh/server_key admin@SERVER_IP` из новой вкладки. Теперь старую root-сессию можно закрыть.

</details>

<details>
<summary><b>4. Под admin: дай серверу доступ к GitHub и скачай репозиторий</b></summary>

```bash
ssh-keygen -t ed25519 -f ~/.ssh/server -N '' -C server-deploy
nano ~/.ssh/config
```

Добавь:

```text
Host github-server
    HostName github.com
    User git
    IdentityFile ~/.ssh/server
    IdentitiesOnly yes
```

```bash
chmod 600 ~/.ssh/config
cat ~/.ssh/server.pub
```

На GitHub: **Server → Settings → Deploy keys → Add deploy key**. Вставь ключ, `Allow write access` оставь выключенным.

```bash
sudo apt-get install -y git
# First connection asks to verify GitHub's host fingerprint.
git ls-remote git@github-server:cameronclass/Server.git HEAD
sudo mkdir -p /opt/server
sudo chown admin:admin /opt/server
git clone git@github-server:cameronclass/Server.git /opt/server
cd /opt/server
```

Первая команда должна показать хеш коммита. При запросе SSH сверь отпечаток с [GitHub](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints).

**Для следующих шагов открой root-shell:**

```bash
sudo -i
cd /opt/server
```

</details>

<details>
<summary><b>5. Под root: пакеты, Swap, Fail2Ban и firewall</b></summary>

```bash
apt-get update
apt-get install -y curl ca-certificates gnupg openssl age python3 ufw fail2ban python3-systemd unattended-upgrades
timedatectl set-timezone Europe/Moscow
swapon --show
df -h /
```

Если Swap отсутствует, `/swapfile` ещё нет и на диске свободно больше 4 GB:

```bash
test ! -e /swapfile && fallocate -l 4G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
swapon --show
```

Только после успешного включения добавь в `/etc/fstab`: `/swapfile none swap sw 0 0`. Если Swap уже есть, этот шаг пропусти.

```bash
nano /etc/sysctl.d/99-server.conf
```

```ini
net.ipv4.tcp_syncookies = 1
vm.swappiness = 10
```

```bash
sysctl --system
nano /etc/security/limits.d/99-server.conf
```

Вставь:

```text
* soft nofile 65536
* hard nofile 65536
root soft nofile 65536
root hard nofile 65536
```

```bash
sshd -T | grep '^port '
nano /etc/fail2ban/jail.d/99-server.local
```

Вставь блок. Если SSH-порт выше отличается от 22, используй его; несколько портов перечисли через запятую.

```ini
[sshd]
enabled = true
backend = systemd
port = 22
bantime = 3600
findtime = 600
maxretry = 5
```

```bash
fail2ban-client -t && systemctl enable --now fail2ban
systemctl restart fail2ban
fail2ban-client status sshd
```

В первой команде ниже укажи **свой SSH-порт**, для нескольких выполни `ufw allow` для каждого:

```bash
ufw allow 22/tcp
ufw allow 80/tcp
ufw allow 443/tcp
ufw allow 443/udp
ufw allow 25,465,587,993,4190/tcp
ufw default deny incoming
ufw default allow outgoing
ufw enable
ufw status
```

Сразу проверь новый SSH-вход. Затем включи обновления безопасности:

```bash
dpkg-reconfigure -plow unattended-upgrades
systemctl enable --now unattended-upgrades
```

В диалоге выбери **Yes**. UFW не закрывает опубликованные Docker-порты; панель Dokploy ограничим отдельно.

</details>

<details>
<summary><b>6. Под root: установи Docker через apt</b></summary>

Для сервера без Docker и чужих контейнеров. Если Docker уже установлен, проверь `docker ps -a` и не продолжай переустановку вслепую.

```bash
. /etc/os-release
install -m 0755 -d /etc/apt/keyrings
curl -fsSL "https://download.docker.com/linux/$ID/gpg" -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
printf 'deb [arch=%s signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/%s %s stable\n' "$(dpkg --print-architecture)" "$ID" "$VERSION_CODENAME" > /etc/apt/sources.list.d/docker.list
apt-get update
apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
mkdir -p /etc/docker
nano /etc/docker/daemon.json
```

На чистой установке сохрани:

```json
{"log-driver":"json-file","log-opts":{"max-size":"10m","max-file":"3"}}
```

```bash
dockerd --validate --config-file=/etc/docker/daemon.json && systemctl restart docker
docker version
docker compose version
docker ps -a
```

Последняя команда должна показать пустой список контейнеров.

</details>

<details>
<summary><b>7. Под root: запусти Dokploy и Traefik вручную</b></summary>

Проверь, что порты **80, 443, 3000 свободны**, а Swarm имеет состояние `inactive`. Иначе остановись.

```bash
ss -lntup
docker info --format '{{.Swarm.LocalNodeState}}'
```

Вместо `SERVER_IP` используй IP сетевого интерфейса VPS:

```bash
docker swarm init --advertise-addr SERVER_IP
docker network create --driver overlay --attachable dokploy-network
install -d -m 755 /etc/dokploy
openssl rand -hex 32 | docker secret create dokploy_postgres_password -
openssl rand -hex 32 | docker secret create dokploy_auth_secret -
```

База самой панели:

```bash
docker service create --name dokploy-postgres --constraint 'node.role==manager' \
  --network dokploy-network --env POSTGRES_USER=dokploy --env POSTGRES_DB=dokploy \
  --secret source=dokploy_postgres_password,target=/run/secrets/postgres_password \
  --env POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password \
  --mount type=volume,source=dokploy-postgres,target=/var/lib/postgresql/data \
  postgres:16
```

Панель:

```bash
docker service create --name dokploy --replicas 1 --constraint 'node.role==manager' \
  --network dokploy-network \
  --mount type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock \
  --mount type=bind,source=/etc/dokploy,target=/etc/dokploy \
  --mount type=volume,source=dokploy,target=/root/.docker \
  --secret source=dokploy_postgres_password,target=/run/secrets/postgres_password \
  --secret source=dokploy_auth_secret,target=/run/secrets/dokploy_auth_secret \
  --env POSTGRES_PASSWORD_FILE=/run/secrets/postgres_password \
  --env BETTER_AUTH_SECRET_FILE=/run/secrets/dokploy_auth_secret \
  --publish published=3000,target=3000,mode=host dokploy/dokploy:v0.30.8
```

```bash
docker service ls
test -s /etc/dokploy/traefik/traefik.yml && echo READY
```

Дождись `1/1` у сервисов и `READY`. При ошибке смотри `docker service logs dokploy`. После появления файла:

```bash
docker run -d --name dokploy-traefik --restart always --network dokploy-network \
  --mount type=bind,source=/etc/dokploy/traefik/traefik.yml,target=/etc/traefik/traefik.yml \
  --mount type=bind,source=/etc/dokploy/traefik/dynamic,target=/etc/dokploy/traefik/dynamic \
  --mount type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock,readonly \
  -p 80:80 -p 443:443 -p 443:443/udp traefik:v3.6.25
```

В firewall провайдера разреши порт 3000 только со своего IP. **На компьютере** открой туннель:

```bash
ssh -i ~/.ssh/server_key -L 3000:127.0.0.1:3000 admin@SERVER_IP
```

Открой `http://127.0.0.1:3000`, создай администратора, настрой HTTPS-домен панели. Проверив вход по домену, **на сервере под root** убери публикацию 3000:

```bash
docker service update --publish-rm 3000 dokploy
```

</details>

<details>
<summary><b>8. Под root: секреты и запуск баз, S3, почты и прокси</b></summary>

```bash
cd /opt/server
umask 077
test ! -e .env && cp .env.example .env
chmod 600 .env
openssl rand -hex 32
nano .env
```

Укажи `SERVER_DOMAIN=YOUR_DOMAIN`. Для **каждого** значения `CHANGE_*` создай отдельный секрет командой `openssl rand -hex 32`. `POSTGRES18_PASSWORD` оставь пустым: тестовый профиль выключен.

В панели DNS создай A-записи `s3`, `mail`, `webmail` на IP сервера. Для внешней копии заполни `BACKUP_EXTERNAL_S3_*` данными отдельного S3-хранилища. Telegram-поля необязательны.

```bash
install -d -m 700 backups credentials backup/ssh
test ! -e backups/.age-identity && age-keygen -o backups/.age-identity
chmod 600 backups/.age-identity
age-keygen -y backups/.age-identity
nano .env
```

Последнюю строку `age1...` вставь в `BACKUP_AGE_RECIPIENT`. Сохрани приватный файл `.age-identity` в своём менеджере секретов вне VPS; публичный `age1...` его не заменяет.

Проверка placeholders должна ничего не вывести:

```bash
grep -n 'CHANGE_\|^SERVER_DOMAIN=example.com$' .env
```

```bash
docker compose config -q && docker compose up -d --build --wait --wait-timeout 300
docker compose ps
```

Не запускай `docker compose config` без `-q`: он выводит секреты. Если изменишь секрет уже созданной БД, одного редактирования `.env` недостаточно для смены её пароля.

</details>

<details>
<summary><b>9. В браузере: проверь панели и настрой почту</b></summary>

**На компьютере:**

```bash
ssh -i ~/.ssh/server_key -L 8080:127.0.0.1:8080 -L 9001:127.0.0.1:9001 admin@SERVER_IP
```

| Открой | Что сделать |
|---|---|
| `http://127.0.0.1:8080` | WhoDB: подключись к PostgreSQL |
| `http://127.0.0.1:9001/rustfs/console/` | RustFS: создай бакет и отдельный IAM-ключ проекта |
| `https://mail.YOUR_DOMAIN` | Stalwart: закончи настройку, создай домен и ящик |
| `https://webmail.YOUR_DOMAIN` | Bulwark: проверь вход в ящик |

В Stalwart включи **Settings → Network → HTTP → Security → Permissive CORS policy**, затем Reload Settings. Для SMTP/IMAP настрой собственный сертификат через **ACME DNS-01**; сертификат Traefik их не обслуживает.

У регистратора добавь MX на `mail.YOUR_DOMAIN`, SPF/DKIM/DMARC из настроек Stalwart. У хостинга задай PTR `mail.YOUR_DOMAIN` и проверь открытие исходящего порта 25. Отправь письмо между своими тестовыми ящиками и проверь получение.

</details>

<details>
<summary><b>10. Под root: включи ночной бэкап</b></summary>

Расписание создаём вручную. Оно запускает существующую задачу бэкапа, которая на время снимка останавливает почту.

```bash
nano /etc/systemd/system/data-backup.service
```

```ini
[Unit]
Description=Server backup
Requires=docker.service
After=docker.service
OnFailure=data-backup-failure.service

[Service]
Type=oneshot
WorkingDirectory=/opt/server
ExecStart=/opt/server/scripts/run-backup.sh
TimeoutStartSec=6h
```

```bash
nano /etc/systemd/system/data-backup-failure.service
```

```ini
[Service]
Type=oneshot
WorkingDirectory=/opt/server
ExecStart=/opt/server/scripts/backup-failure.py
```

```bash
nano /etc/systemd/system/data-backup.timer
```

```ini
[Unit]
Description=Daily Server backup

[Timer]
OnCalendar=*-*-* 03:00:00
Persistent=true
Unit=data-backup.service

[Install]
WantedBy=timers.target
```

```bash
systemctl daemon-reload
systemctl enable --now data-backup.timer
systemctl start data-backup.service
systemctl status data-backup.service --no-pager
journalctl -u data-backup.service -n 30 --no-pager
```

Нужен результат `Backup OK` и полный набор во внешнем хранилище. Без внешнего назначения будет `DEGRADED`. Пропущенный запуск выполнится после включения VPS.

В Dokploy отдельно настрой **Web Server → Backups**. Для важных данных пройди [пробное восстановление](OPERATIONS.md#восстановление). Настройка сервера на этом закончена; перенос рабочих проектов выполняется отдельно.

</details>

Обслуживание, подключение проектов и восстановление: [OPERATIONS.md](OPERATIONS.md).

Источники команд: [Docker Ubuntu](https://docs.docker.com/engine/install/ubuntu/), [Docker Debian](https://docs.docker.com/engine/install/debian/), [Dokploy](https://docs.dokploy.com/docs/core/manual-installation).
