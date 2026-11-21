# КодУчёба

Учебная платформа для практики программирования. Преподаватели собирают учебные
модули и задачи, ученики решают их прямо в браузере — код отправляется в
изолированную песочницу, прогоняется на тестах, а прогресс сохраняется.

## Содержание

- [Возможности](#возможности)
- [Архитектура](#архитектура)
- [Запуск](#запуск)
- [HTTPS и домен](#https-и-домен)
- [Эксплуатация](#эксплуатация)
- [Безопасность](#безопасность)
- [Разработка](#разработка)

## Возможности

- **Задачи с автоматической проверкой** — два режима: программа (читает stdin,
  пишет в stdout) и функция (вызывается с аргументами из теста, сравнивается
  возвращаемое значение). Языки: Python, JavaScript, C#, Java, C++ и Rust.
  Компиляция и запуск выполняются в отдельном Docker-контейнере без сети,
  с ограничениями по памяти, CPU и времени.
- **Модули и назначение** — преподаватель создаёт модули и задачи, назначает их
  учебным группам целиком или отдельными задачами.
- **Учебные группы** — состав формируется через приглашения: ученик получает
  уведомление и сам принимает или отклоняет приглашение.
- **Прогресс** — статусы задач (выполнено/в работе), попытки, детальная обратная
  связь по тестам; у ученика на дашборде — статистика: серия дней с решёнными
  задачами и график по неделям.
- **Роли** — ученик, преподаватель, координатор (панель управления
  пользователями) и администратор.
- **Вход по почте** — новый браузер подтверждается одноразовым кодом;
  доверенные устройства запоминаются на 30 дней; смена логина и пароля
  подтверждается кодом, о смене пароля приходит письмо на прежний адрес.
- **Дедлайны и напоминания** — за сутки до срока ученикам уходит
  письмо-напоминание, ближайший дедлайн виден на страницах модуля и задачи.
- **Успеваемость группы** — таблица «ученик × задача» со статусами, числом
  попыток, списком застрявших учеников и комментариями-подсказками.
- **Инструменты преподавателя** — дублирование модуля или задачи в один клик,
  перетаскивание задач мышью, быстрый импорт из JSON.
- **Светлая и тёмная тема** — выбор запоминается и для гостей.

## Архитектура

| Сервис   | Назначение |
|----------|------------|
| `web`    | Django + gunicorn: страницы, формы, JSON API отправки решений; WhiteNoise раздаёт статику из `collectstatic`. |
| `worker` | Celery: забирает решения из очереди и просит runner их выполнить; отправляет информационные письма. |
| `beat`   | Celery beat: раз в 5 минут сбрасывает зависшие проверки, раз в 10 минут — напоминания о дедлайнах. |
| `runner` | HTTP-сервис: на каждый тест поднимает изолированный контейнер (`code-runner:latest`) без сети, с `cap_drop=ALL`, лимитом памяти 768 МБ и tmpfs в `/tmp`. |
| `db`     | PostgreSQL. |
| `redis`  | Брокер Celery и общий кэш (rate limiting). |

Структура репозитория:

```
learning/            приложение Django
  views/             представления по областям: auth, tasks, groups,
                     coordinator, dashboard, core
  services/          бизнес-логика: runner-клиент, контент задач,
                     импорт JSON, назначения и дедлайны, поиск учеников
  ratelimit.py       rate limiting по IP для чувствительных POST-эндпоинтов
  forms.py           общая форма задачи (TaskForm)
  constants.py       справочники (языки, режимы, типы результата) и лимиты
  permissions.py     проверка ролей и владения объектами
  selectors.py       видимые модули/задачи, статистика ученика
learning_project/    настройки Django, Celery, маршруты
runner/              сервис проверки кода: HTTP-сервис, orchestrator,
                     контракт API, языковые адаптеры languages/ (python,
                     javascript, java, csharp, cpp, rust)
docker-compose.yml   оркестрация всех сервисов
```

Ключевые места при редактировании:

- список языков — `learning/constants.py` (`SUPPORTED_LANGUAGES`) и его копия
  в `runner/execute.py` (`SUPPORTED`, отдельный контейнер-сервис);
- правила валидации задач — `learning/forms.py` и валидаторы
  `learning/services/content.py`, общие для формы и импорта JSON;
- повторяющиеся элементы интерфейса — partial-шаблоны (`_task_form_fields.html`,
  `_task_help.html` и др.) и общие классы в `css/base.css`; inline-стили в
  шаблонах не используются;
- запросы к JSON API из JavaScript — общий помощник `js/core.js`
  (`window.LearningCore.apiFetch`: CSRF, JSON, единая обработка ошибок);
- лимиты проверки — `runner/languages/base.py` (таймауты, размер вывода) и
  `runner/runner_service.py` (лимиты контейнера);
- добавление языка в runner — новый адаптер в `runner/languages/` и строка
  в реестре `runner/languages/__init__.py`;
- оформление — статика в `learning/static/learning/` (`css/`, `js/`);
  темы задаются переменными `--*` в `css/base.css`.

## Запуск

Требования: Docker с плагином compose. Все команды — из корня репозитория.

```bash
# 1. Создайте файл окружения из шаблона и заполните значения
cp .env.example .env

# 2. Соберите образы и запустите сервисы
docker compose up -d --build

# 3. Создайте первого администратора
docker compose exec web python manage.py createsuperuser
```

После этого сайт доступен на `http://127.0.0.1:8000` (порт меняется
переменной `WEB_PORT`). При старте `web` автоматически применяет миграции и
собирает статику.

Обязательные переменные `.env`: `SECRET_KEY`, `POSTGRES_PASSWORD`,
`RUNNER_TOKEN` (длинные случайные строки), `ALLOWED_HOSTS` и
`CSRF_TRUSTED_ORIGINS` под ваш домен, параметры SMTP (`EMAIL_*`) — без них
коды входа и подтверждения не будут отправляться.

Полезные команды:

```bash
docker compose logs -f web        # логи
docker compose ps                 # состояние сервисов
docker compose exec web python manage.py test learning   # тесты
docker compose restart web        # после правок шаблонов (gunicorn кэширует их)
docker compose up -d --build      # после обновления кода из репозитория
```

## HTTPS и домен

По умолчанию `web` слушает только `127.0.0.1` — снаружи недоступен. Для
публичного запуска с доменом и автоматическим сертификатом Let's Encrypt
поднимите шлюз Caddy (профиль `https`):

```bash
SITE_ADDRESS=ваш.домен docker compose --profile https up -d caddy
```

Нужны открытые порты 80/443 на сервере и A-запись домена на его адрес.
Caddy сам получает и продлевает сертификат и проксирует запросы в `web`.
В `.env` при этом должны быть: `SECURE_SSL_REDIRECT=True`, `ALLOWED_HOSTS` с
вашим доменом и `CSRF_TRUSTED_ORIGINS=https://ваш.домен`.

## Эксплуатация

### Бэкапы

База данных — единственное состояние, которое нельзя восстановить из кода.
Настройте регулярный бэкап (cron или планировщик Windows), копии храните
вне сервера:

```bash
# Резервная копия базы
docker compose exec db pg_dump -U learning learning | gzip > backup-$(date +%F).sql.gz

# Восстановление из копии
gunzip -c backup-2026-01-01.sql.gz | docker compose exec -T db psql -U learning learning

# Снапшот тома Postgres перед рискованными операциями
docker run --rm -v learning-site_postgres_data:/data -v $(pwd):/backup alpine \
  tar czf /backup/postgres-data.tgz -C /data .
```

### Мониторинг ошибок (Sentry)

Если задать `SENTRY_DSN` в `.env`, ошибки web-процессов и Celery-воркеров
будут уходить в Sentry (sentry.io, бесплатный тариф достаточен для старта).
Без DSN интеграция выключена и на работу не влияет. DSN — не секрет: его
можно хранить в `.env`, но не публикуйте его открыто.

### Частые проблемы

- **Проверки «висят» в очереди** — зависшие отправления сбрасывает beat
  автоматически каждые 5 минут. Если нет: `docker compose ps beat`,
  `docker compose logs beat`.
- **Решения не проверяются совсем** — `docker compose logs worker runner`;
  runner должен быть healthy, `RUNNER_TOKEN` совпадать у всех сервисов.
- **Письма не доходят** — настройки `EMAIL_*` в `.env`; информационные письма
  шлёт `worker`, коды входа — процесс `web` (смотрите его логи).
- **Страницы не меняются после правок шаблонов** — `docker compose restart web`.

### Секреты и их ротация

Плейсхолдеры в `.env` нужно заменить до первого запуска:

```bash
python3 -c "import secrets; print('SECRET_KEY=' + secrets.token_urlsafe(64))"
python3 -c "import secrets; print('RUNNER_TOKEN=' + secrets.token_urlsafe(48))"
```

Периодически меняйте `SECRET_KEY` (завершает все сессии), `RUNNER_TOKEN`
(значение должно совпадать у `web`/`worker` и `runner`), пароль Postgres и
пароль почтового ящика. Файл `.env` содержит секреты — в репозиторий он не
коммитится (перечислен в `.gitignore`) и не должен попадать в архивы
с исходниками.

## Безопасность

- **Песочница**: код учеников выполняется только в контейнере без сети,
  с `cap_drop=ALL`, read-only корнем, непривилегированным пользователем и
  лимитами памяти (768 МБ), CPU и времени. В процессах `web`/`worker`
  чужой код никогда не выполняется.
- **Rate limiting** (`learning/ratelimit.py`, общий Redis-кэш): регистрация —
  5 POST/10 мин с IP; вход и проверка кода — 10/10 мин; действия профиля —
  20/10 мин. Отправка кодов на один адрес — не чаще 3 раз за 10 минут,
  что исключает бомбежку чужой почты через формы с кодами.
- **Перебор адресов**: регистрация не раскрывает, существует ли аккаунт с
  такой почтой — ответ одинаковый, владельцу адреса уходит уведомление.
- **HTTPS**: `SECURE_SSL_REDIRECT`, secure-cookie, HSTS, `X_FRAME_OPTIONS=DENY`,
  `SECURE_CONTENT_TYPE_NOSNIFF`, `SECURE_REFERRER_POLICY=same-origin`.
- **Пароли**: валидаторы Django (длина, распространённые и числовые пароли);
  смена пароля подтверждается кодом на текущую почту, владельцу уходит
  уведомление на прежний адрес.
- **Секреты**: `SECRET_KEY` обязателен вне DEBUG — запуск с ключом-заглушкой
  в проде блокируется.

## Разработка

- Код учеников никогда не выполняется в процессе `web`/`worker — только внутри
  контейнера-песочницы через `runner`. Сохраняйте это инвариант.
- Любые значения из запросов, попадающие в cookie, сессию или письмо,
  проверяются по белым спискам.
- Тесты запускаются в отдельной тестовой базе и не трогают данные `db`.

### Проверки

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt

python manage.py test learning                              # Django-тесты
python -m unittest discover -s runner/tests -v              # тесты runner

PLAYWRIGHT_BROWSERS_PATH=.playwright-browsers python -m playwright install chromium
RUN_BROWSER_TESTS=1 PLAYWRIGHT_BROWSERS_PATH=.playwright-browsers \
  python manage.py test learning.tests.test_browser         # браузерные проверки
```

Без `RUN_BROWSER_TESTS=1` браузерные проверки пропускаются. В CI на каждый
push также гоняются линтеры (Python 3.13):

```bash
pip install ruff==0.17.6 djlint==1.54.0
ruff check .                            # статический анализ Python
ruff format --check .                   # форматирование Python
djlint learning/templates --profile=django --lint
djlint learning/templates --profile=django --check
npx prettier@3 --check "learning/static/learning/**/*.{js,css}"   # JS/CSS
```

Автоисправление: `ruff check . --fix`, `ruff format .`,
`djlint learning/templates --profile=django --reformat`,
`npx prettier@3 --write "learning/static/learning/**/*.{js,css}"`.
Конфигурация — в `pyproject.toml` (ruff, djlint) и `.prettierrc.json`.
Осознанные исключения bandit-проверок (песочница слушает все интерфейсы
внутри контейнера, использует /tmp и exec для кода ученика) зафиксированы
в `pyproject.toml` — не отключайте их глобально.

### Зависимости

Закреплены точными версиями: исходники диапазонов лежат в
`requirements.in` / `requirements-dev.in`, воспроизводимые lock-файлы
генерируются pip-compile:

```bash
pip install pip-tools
pip-compile requirements.in         # пересобирает requirements.txt
pip-compile requirements-dev.in     # пересобирает requirements-dev.txt
```
