# Обслуживание и эксплуатация (Server v2)

## 1. Включение и отключение модулей (конструктор)

Изменить состав сервисов можно в любой момент:
```bash
cd /opt/server
sudo just modules
```
Мастер обновит `COMPOSE_PROFILES` в `.env`, перенастроит UFW + `DOCKER-USER`, запустит новые и остановит отключённые контейнеры, а также автоматически обновит HTTPS-поддомены через `scripts/sync-routes.sh`.

### Смена платформы (например, Openship → Caddy + Arcane)
`openship` и `caddy` делят порты `80/443`, поэтому одновременно активна только одна из них:
1. Выберите пресет `arcane-4gb` или `komodo-rust` в `sudo just modules`.
2. `openship-edge` остановится, `server-caddy` автоматически поднимет HTTPS для всех активных поддоменов из `scripts/sync-routes.sh` (с учётом `DISABLE_PUBLIC_SUBDOMAINS` и Tinyauth `forward_auth`) плюс для любых ваших контейнеров с `caddy:` Docker-лейблами в сети `edge-proxy`.

### Установка Dokploy (только для серверов 8+ GB RAM)
```bash
sudo just down
sudo just install-dokploy
```

---

## 2. Подключение ваших сайтов и приложений к общим БД и S3

Создайте изолированную БД PostgreSQL 18 (отдельная роль без доступа к чужим базам):
```bash
sudo just db my_shop
# Строка подключения сохраняется в /opt/server/credentials/my_shop.env (chmod 600)
```

Создайте S3-бакет:
```bash
sudo just s3-bucket my-shop
```
Затем в `https://s3-console.ВАШ_ДОМЕН` создайте отдельного IAM-пользователя с правами только на этот бакет.

Чтобы ваш контейнер (в Openship, Arcane, Komodo или Compose) видел общий PostgreSQL 18 (`data-postgres:5432`), Valkey 9 (`data-valkey:6379`) и RustFS (`rustfs:9000`) / Garage (`garage:3900`), подключите его к внешней сети **`data-app`**:
```yaml
services:
  app:
    image: your-app:tag
    networks: [default, data-app]
networks:
  data-app:
    external: true
```

---

## 3. Бэкапы и восстановление

### Уровень 1 (По умолчанию — через UI)
- **Databasus (`https://backup.ВАШ_ДОМЕН`):** регулярные дампы и PITR PostgreSQL 18 с выгрузкой во внешний S3 / Google Drive / SFTP и уведомлениями в Telegram.
- **Openship (`https://server.ВАШ_ДОМЕН`):** встроенные бэкапы проектов и Docker-томов во внешний S3 / R2 / SFTP.
- **Опционально для файлов и конфигов:** включите профиль `backrest` (Go + Restic/Rustic) или `zerobyte` (SaaS-UI + Rclone/GDrive) на поддомене `files-backup.ВАШ_ДОМЕН` (в контейнеры в режиме `:ro` примонтированы `.env`, `credentials/`, `files/` и база Passkeys `pocket_id_data`).

### Уровень 2 (Рекомендуется для полного DR — профиль `backup-cli`)
Включите профиль `backup-cli` (при установке или через `sudo just modules`) для ночного systemd-таймера (03:00) с шифрованием `age` (PostgreSQL 18, Valkey 9, бакеты RustFS, почта Stalwart, база Passkeys Pocket ID, `.env` и `credentials/`) и выгрузкой на внешний S3/SSH:
```bash
sudo just backup
sudo just restore /opt/server/backups/pg_all_databases_TIMESTAMP.sql.gz.age restore-pg-check
```
`scripts/restore.sh` проверяет SHA-256, защищает от path-traversal и восстанавливает PostgreSQL 18 / Valkey 9 / почту / Passkeys в **новый изолированный контейнер и том без сети** (`--network none`), не затрагивая рабочие данные.

> [!IMPORTANT]
> При использовании `backup-cli` обязательно сохраните приватный ключ `/opt/server/.age-identity` вне VPS (он хранится отдельно от папки `backups/` и не монтируется в контейнеры) — без него расшифровать архивы после гибели диска невозможно.

---

## 4. Сборка проектов, диск и память на 4 GB VPS

- **По умолчанию:** все сайты и сервисы собираются прямо на сервере внутри Openship (благодаря **2 GB zram + 2 GB swap**). Никакие внешние CI и GitHub Actions не нужны.
- **Опция «Собрать на своём ПК/Mac и отправить на VPS»:** если проект очень тяжёлый (большой монорепозиторий, Rust-сборка и т.п.), соберите образ на своём компьютере и передайте напрямую по SSH без GitHub Actions и без стороннего registry:
  ```bash
  # Со своего компьютера (работает даже с Apple Silicon Mac на x86_64 VPS):
  just ship ../path/to/project my-app:latest admin@IP_СЕРВЕРА
  # Или с мгновенным перезапуском контейнера:
  just ship ../path/to/project my-app:latest admin@IP_СЕРВЕРА linux/amd64 "docker restart my-app"
  ```
- Еженедельный таймер `server-hygiene.timer` запускает [scripts/docker-hygiene.sh](scripts/docker-hygiene.sh): удаляет остановленные контейнеры старше 1 часа, dangling-слои и держит кэш BuildKit в пределах 3 GB, **не удаляя** тома и rollback-образы.
- Ручной запуск очистки: `sudo just hygiene`.
- Посмотреть реальный расход RAM по контейнерам: `just status`.
- Прогнать проверки самого шаблона локально (без расхода минут GitHub Actions): `just test`.

---

## 5. Приватный доступ (опционально)

По умолчанию все админки доступны по HTTPS-поддоменам с входом по Passkeys (Pocket ID + Tinyauth). Если позже захотите закрыть админки от публичного интернета целиком:
- **Tailscale:** `sudo just install-tailscale` (0 открытых портов, вход через `tailscale serve`).
- **WireGuard v15:** включите профиль `wg-easy` в `sudo just modules` (`https://vpn.ВАШ_ДОМЕН`).
