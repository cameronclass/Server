.PHONY: help update-env status doctor backup list-backups backups restore restore-portal restore-web restore-redis

help:
	@echo "Доступные команды управления сервером GameBis:"
	@echo "  make backup          - Создать резервную копию (PostgreSQL 18 + Redis 8 + S3)"
	@echo "  make list-backups    - Список резервных копий (статус хранения, размеры)"
	@echo "  make restore         - Интерактивный откат/восстановление из снимка"
	@echo "  make restore-portal  - Быстрый откат только базы портала (gamebis_portal)"
	@echo "  make restore-web     - Быстрый откат только базы витрины/админки (gamebis_web)"
	@echo "  make restore-redis   - Быстрый откат только кеша Redis"
	@echo "  make update-env      - Применить логины/пароли из .env во всех сервисах"
	@echo "  make status          - Проверить статус основных сервисов"
	@echo "  make doctor          - Запустить диагностику сервера"

backup:
	@bash scripts/backup.sh

list-backups:
	@bash scripts/list-backups.sh

backups: list-backups

restore:
	@bash scripts/restore.sh

restore-portal:
	@DB=gamebis_portal bash scripts/restore.sh

restore-web:
	@DB=gamebis_web bash scripts/restore.sh

restore-redis:
	@DB=redis bash scripts/restore.sh

update-env:
	@bash scripts/apply-env.sh

status:
	@docker ps --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"

doctor:
	@bash scripts/doctor.sh
