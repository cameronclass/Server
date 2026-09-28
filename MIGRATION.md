# 🚀 План миграции Gamebis_Timeweb на единый стек Server

> **СТОП: этот черновик нельзя выполнять на рабочем сервере.** Он написан до изменений стека и не проверен на `Gamebis_Timeweb`. Текущий `docker-compose.yml` использует PostgreSQL 16 и сеть `data-app`, `create-project-db.sh` принимает только имя БД и необязательное имя пользователя, WhoDB и RustFS Console доступны через SSH-туннель, прокси `1082` удалён, а бэкап запускает системный таймер. Команды ниже противоречат этим настройкам. Перенос баз между PostgreSQL 18 и 16, переключение заказов и откат требуют отдельного проверенного плана и пробного восстановления. Не останавливайте старые базы и не запускайте `pg_restore --clean` по этому черновику.

Краткий пошаговый регламент переноса всех проектов с Nginx Proxy Manager и разрозненных баз данных на единую инфраструктуру без остановки заказов и потери данных.

---

## 📋 Сводка проектов и баз данных на сервере

| Проект / Сервис | Домен | Контейнеры | Текущая СУБД | Новая СУБД (Единая) |
| :--- | :--- | :--- | :--- | :--- |
| **Product B Portal** | `portal.gamebis.ru` | `admin-panel:5482`, `api:3000`, `worker:3000` | PostgreSQL 18.3 (`gamebis_portal`, 714 МБ) | `data-postgres:5432` (`gamebis_portal`) |
| **Product B Partner** | `partner.gamebis.ru` | `partner-gamebis-admin:8500` | Внутреннее API портала (`api:3000`) | Без изменений, обращается к `api:3000` |
| **Laravel Backend** | `api.gamebis.ru` | `laravel-nginx:8100`, `laravel-app`, `scheduler` | PostgreSQL 16.13 (`gambis`, 449 МБ) | `data-postgres:5432` (`gambis`) |
| **Digiseller Chat Bot** | `digiseller.gamebis.ru` | `digiseller-bot:9000`, `worker:9000` | PostgreSQL 16.13 (`digiseller_bot`, 21 МБ) | `data-postgres:5432` (`digiseller_bot`) |
| **Gamebis Frontend** | `gamebis.ru`, `www.gamebis.ru` | `gamebis-ru:8200` | - (Nuxt SSR) | Traefik ➔ `gamebis-ru:8200` |
| **Мониторинг Beszel** | `monitor.gamebis.ru` | `beszel:8090` | SQLite | Traefik ➔ `beszel:8090` |

---

## ⚡ Совместимость PostgreSQL 18 с проектами на 16 версии

**Вопрос**: Если единый контейнер БД будет на PostgreSQL 18, будут ли нормально работать проекты Laravel (`gambis`) и Digiseller Bot, которые разрабатывались под 16 версию?

**Ответ: Да, на 100%. Они будут работать штатно без изменений в коде.**

**Технические причины**:
1. **Сетевой протокол (Wire Protocol 3.0)**: Клиентские драйверы (PDO в PHP, `pg` в Node.js, Drizzle ORM, Prisma) общаются с базой по стандартному сетевому протоколу 3.0. Он абсолютно одинаков для PostgreSQL 14, 16, 17 и 18.
2. **Полная обратная совместимость SQL**: Все типы данных (`jsonb`, `uuid`, даты, числа), индексы, внешние ключи, триггеры, последовательности и синтаксис запросов из PG16 поддерживаются в PG18.
3. **Проверка расширений на боевом сервере**: В базах `gambis` и `digiseller_bot` проверен список расширений (`\dx`) - подключен только стандартный процедурный язык `plpgsql`. Никаких устаревших или специфических C-модулей нет.
4. **Направление миграции (16 ➔ 18)**:
   - Переход вверх (`16 ➔ 18`) всегда безопасен: PG18 с легкостью читает и выполняет дампы 16-й версии.
   - Понижение версии (`18 ➔ 16`) сломает импорт `gamebis_portal` из-за различий в системных каталогах. Поэтому единая СУБД на **PostgreSQL 18** - технически единственно правильное решение.

---

## 🛠️ Пошаговый регламент миграции

### ЭТАП 0. Подготовка и освобождение диска (Днем, без влияния на пользователей)

1. **Освободить 15–20 ГБ диска**:
   Очистить старый накопившийся кэш сборщиков Docker:
   ```bash
   docker builder prune -a -f
   ```

2. **Снять горячие страховочные копии всех 3 баз**:
   ```bash
   mkdir -p /home/cameronclass/pre_migration_backups
   docker exec portalgamebisru-postgres-1 pg_dump -U gamebis_portal -Fc gamebis_portal > /home/cameronclass/pre_migration_backups/gamebis_portal_pre.dump
   docker exec laravel-postgres pg_dump -U gamebis_user -Fc gambis > /home/cameronclass/pre_migration_backups/gambis_pre.dump
   docker exec digiseller-chat-bot-postgres-1 pg_dump -U digiseller_bot_user -Fc digiseller_bot > /home/cameronclass/pre_migration_backups/digiseller_bot_pre.dump
   ```

3. **Развернуть репозиторий Server в `/opt/server`**:
   ```bash
   git clone git@github.com:cameronclass/Server.git /opt/server
   cd /opt/server
   cp .env.example .env
   ```

4. **В `/opt/server/docker-compose.yml` выставить образ**:
   Заменить `postgres:16-alpine` на `postgres:18.3-alpine3.23` (или `postgres:18-alpine`).

---

### ЭТАП 1. Запуск единого стека БД (Параллельный контур)

1. **Подключить сеть `private_net` в `/opt/server/docker-compose.yml`**:
   Добавить существующую сеть `private_net` к сервису `postgres`, чтобы текущие проекты могли видеть новый сервер базы.

2. **Запустить сервисы данных**:
   ```bash
   cd /opt/server
   docker compose up -d postgres redis rustfs proxy whodb
   ```
   *Порты 80 и 443 не трогаем, на них продолжает принимать клиентов Nginx Proxy Manager.*

3. **Создать 3 изолированные базы данных и пользователей**:
   ```bash
   ./scripts/create-project-db.sh gamebis_portal gamebis_portal <пароль_из_portal_env>
   ./scripts/create-project-db.sh gambis gamebis_user <пароль_из_laravel_env>
   ./scripts/create-project-db.sh digiseller_bot digiseller_bot_user <пароль_из_bot_env>
   ```

4. **Тестовый импорт дневных дампов**:
   Восстановить дампы в `data-postgres` и проверить через WhoDB (`http://127.0.0.1:8080` через SSH-туннель), что все 90 таблиц портала и таблицы Laravel на месте.

---

### ЭТАП 2. Техническое окно: Переключение БД (Ночью в 04:00, пауза 2-3 минуты)

1. **Остановить обработчики и API для фиксации данных**:
   ```bash
   docker stop portalgamebisru-worker-1 portalgamebisru-api-1 laravel-app laravel-scheduler digiseller-bot digiseller-worker
   ```

2. **Снять чистый 15-секундный финальный дельта-дамп**:
   ```bash
   docker exec portalgamebisru-postgres-1 pg_dump -U gamebis_portal -Fc gamebis_portal > /home/cameronclass/pre_migration_backups/gamebis_portal_final.dump
   docker exec laravel-postgres pg_dump -U gamebis_user -Fc gambis > /home/cameronclass/pre_migration_backups/gambis_final.dump
   docker exec digiseller-chat-bot-postgres-1 pg_dump -U digiseller_bot_user -Fc digiseller_bot > /home/cameronclass/pre_migration_backups/digiseller_bot_final.dump
   ```

3. **Накатить финальные дампы в `data-postgres`**:
   ```bash
   docker exec -i data-postgres pg_restore -U postgres -d gamebis_portal --clean --if-exists < /home/cameronclass/pre_migration_backups/gamebis_portal_final.dump
   docker exec -i data-postgres pg_restore -U postgres -d gambis --clean --if-exists < /home/cameronclass/pre_migration_backups/gambis_final.dump
   docker exec -i data-postgres pg_restore -U postgres -d digiseller_bot --clean --if-exists < /home/cameronclass/pre_migration_backups/digiseller_bot_final.dump
   ```

4. **Обновить строки подключения к БД в `.env` проектов**:
   - В `/home/cameronclass/portal.gamebis.ru/docker-compose.yml` (или `.env`): хост `postgres` заменить на `data-postgres`.
   - В `/home/cameronclass/admin.gamebis.ru/.env`: строку подключения переключить на хост `data-postgres`.
   - В `/home/cameronclass/digiseller-chat-bot/.env`: хост базы переключить на `data-postgres`.

5. **Запустить сервисы проектов**:
   ```bash
   docker start portalgamebisru-api-1 portalgamebisru-worker-1 laravel-app laravel-scheduler digiseller-bot digiseller-worker
   ```

6. **Проверка**:
   - Проверить статус `/api/v1/health/ready` в портале.
   - Проверить авторизацию в админ-панели и тестовый просмотр товаров/заказов.
   - Убедиться, что Laravel и Digiseller Bot без ошибок пишут логи.

7. **Остановить старые контейнеры баз (не удалять)**:
   ```bash
   docker stop portalgamebisru-postgres-1 laravel-postgres digiseller-chat-bot-postgres-1
   ```
   *Контейнеры остаются в системе в выключенном состоянии: в случае любого непредвиденного сбоя возврат на них занимает ровно 15 секунд.*

---

### ЭТАП 3. Переключение роутинга с Nginx Proxy Manager на Traefik (10 минут)

1. Прописать конфигурацию маршрутизации для 7 доменов в Traefik:
   - `gamebis.ru`, `www.gamebis.ru` ➔ `gamebis-ru:8200`
   - `portal.gamebis.ru` ➔ `admin-panel:5482`
   - `partner.gamebis.ru` ➔ `partner-gamebis-admin:8500`
   - `api.gamebis.ru` ➔ `laravel-nginx:8100`
   - `digiseller.gamebis.ru` ➔ `digiseller-bot:9000`
   - `monitor.gamebis.ru` ➔ `beszel:8090`
   - Панели нового стека: `storage.DOMAIN`, `mail.DOMAIN`, `webmail.DOMAIN`, `whodb.DOMAIN`.

2. Остановить Nginx Proxy Manager:
   ```bash
   docker stop nginx-proxy-manager
   ```

3. Запустить Traefik на портах 80 и 443.

4. Проверить открытие каждого сайта по HTTPS.

---

### ЭТАП 4. Завершение и активация автоматических бэкапов

1. **Включить сервис `data-backup`**:
   Он начнет ежесуточно в 03:00 автоматически делать дамп всех трех баз разом, архивировать S3, проверять sha256 и слать отчеты в Telegram.

2. **Переключить исходящий прокси**:
   Остановить старый `private-socks5` и использовать `data-proxy` (GOST v3: порт 1080/1081 снаружи, порт 1082 внутри сети без паролей).

3. **Финальная чистка через 48 часов**:
   После двух суток стабильной работы в боевом режиме удалить старые остановленные контейнеры БД и освободить диск.
