# КодУчёба

Учебная платформа для практики программирования. Преподаватели собирают учебные
модули и задачи, ученики решают их прямо в браузере — код отправляется в
изолированную песочницу, прогоняется на тестах, а прогресс сохраняется.

## Возможности

- **Задачи с автоматической проверкой** — два режима: программа (читает stdin,
  пишет в stdout) и функция (вызывается с аргументами из теста, сравнивается
  возвращаемое значение). Поддерживаемые языки: Python, JavaScript, C#, Java,
  C++ и Rust. Компиляция и запуск выполняются в отдельном Docker-контейнере
  без сети, с ограничениями по памяти, CPU и времени.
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
  подтверждается кодом, о смене пароля приходит письмо.
- **Светлая и тёмная тема** — переключатель в правом нижнем углу, выбор
  запоминается и для гостей.
- **Дедлайны и напоминания** — преподаватель задаёт дедлайн назначенному
  модулю или задаче; за сутки до срока ученикам уходит письмо-напоминание,
  ближайший дедлайн виден на страницах модуля и задачи.
- **Успеваемость группы** — таблица «ученик × задача» со статусами, числом
  попыток, списком застрявших учеников и комментариями-подсказками; комментарий
  ученик видит на странице задачи и получает письмо.
- **Уведомления по почте** — о приглашениях в группы и новых назначениях.
- **Инструменты преподавателя** — дублирование модуля или задачи в один клик,
  перетаскивание задач мышью для изменения порядка, быстрый импорт из JSON.

## Архитектура

| Сервис    | Назначение |
|-----------|------------|
| `web`     | Django + gunicorn: страницы, формы, JSON API для отправки решений; WhiteNoise раздаёт статику (CSS/JS) из `collectstatic`. |
| `worker`  | Celery: забирает решения из очереди и просит runner их выполнить; отправляет информационные письма. |
| `beat`    | Celery beat: раз в 5 минут сбрасывает зависшие проверки и раз в 10 минут запускает напоминания о дедлайнах (планировщик команд, код не выполняет). |
| `runner`  | HTTP-сервис, поднимающий на каждый тест отдельный изолированный контейнер (`code-runner:latest`) без сети, с `cap_drop=ALL`, лимитом памяти 768 МБ и tmpfs в /tmp. |
| `db`      | PostgreSQL. |
| `redis`   | Брокер Celery и общий кэш (rate limiting). |

Структура репозитория:

```
learning/            приложение Django
  views/             представления по областям: auth, tasks, groups,
                     coordinator, dashboard, core (+ __init__ реэкспортирует всё)
  services/          бизнес-логика: runner (клиент исполнителя), content
                     (тесты и бланки задач), imports (JSON), assignments
                     (дедлайны и назначения), students (поиск учеников)
  forms.py           общая форма задачи (TaskForm) для создания и редактирования
  constants.py       справочники (языки, режимы, типы результата) и лимиты контента
  permissions.py     проверка ролей и владения объектами
  selectors.py       видимые модули/задачи, статистика ученика
  models.py, emails.py, tasks.py (Celery), шаблоны, тема оформления
learning_project/    настройки Django, Celery, маршруты
runner/              сервис проверки кода: Dockerfile песочницы, HTTP-сервис,
                     orchestrator execute.py, контракт API (contract.py),
                     языковые адаптеры languages/ (python, javascript, java,
                     csharp, cpp, rust) с шаблонами обвязок languages/templates/
docker-compose.yml   оркестрация всех сервисов
```

Ключевые места при редактировании:

- список языков — `learning/constants.py` (`SUPPORTED_LANGUAGES`, `LANGUAGE_LABELS`)
  и его копия в `runner/execute.py` (`SUPPORTED`, отдельный контейнер-сервис);
  подписи в формах задач и редакторе берутся из констант, а не зашиты в HTML;
- правила валидации задач — `learning/forms.py` (форма) и валидаторы
  `learning/services/content.py`, общие для формы и импорта JSON;
- повторяющиеся элементы интерфейса — partial-шаблоны `_task_form_fields.html`,
  `_task_help.html`, `_dashboard_module_card.html` и общие классы в
  `css/base.css`; inline-стили в шаблонах не используются (только динамические
  значения ширины прогресса и высоты столбцов графика);
- запросы к JSON API из JavaScript — общий помощник `js/core.js`
  (`window.LearningCore.apiFetch`: CSRF, JSON, единая обработка ошибок);
- лимиты проверки — `runner/languages/base.py` (таймауты теста и компиляции,
  размер вывода) и `runner/runner_service.py` (лимиты контейнера);
- добавление языка в runner — новый адаптер в `runner/languages/` и строка
  в реестре `runner/languages/__init__.py`; orchestrator менять не нужно;
- оформление и клиентские скрипты — статические файлы в
  `learning/static/learning/` (`css/` и `js/`, один файл на страницу или
  группу страниц); шаблоны подключают их через `{% static %}`, при сборке
  их собирает `collectstatic`. Переменные `--*` в `css/base.css` задают
  светлую и тёмную темы.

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
docker compose exec web python manage.py test learning   # тесты
docker compose restart web        # после правок шаблонов (gunicorn кэширует их)
```

## Эксплуатация

Бэкапы и аварийное восстановление:

```bash
# Резервная копия базы (выполнять по расписанию, хранить вне сервера)
docker compose exec db pg_dump -U learning learning | gzip > backup-$(date +%F).sql.gz

# Восстановление из копии
gunzip -c backup-2026-01-01.sql.gz | docker compose exec -T db psql -U learning learning

# Снять снапшот тома Postgres перед рискованными операциями
docker run --rm -v learning-site_postgres_data:/data -v $(pwd):/backup alpine tar czf /backup/postgres-data.tgz -C /data .
```

Если что-то пошло не так:

- **Проверки «висят» в очереди**: зависшие сабмишены сбрасывает beat автоматически
  каждые 5 минут. Если это не происходит — `docker compose ps beat` и
  `docker compose logs beat`.
- **Решения не проверяются совсем**: смотрите `docker compose logs worker runner`;
  runner должен быть healthy и знать актуальный `RUNNER_TOKEN`.
- **Письма не доходят**: `docker compose logs worker` (информационные письма
  шлются через очередь) и настройки `EMAIL_*` в `.env`; коды входа шлёт
  процесс `web`, поэтому их ошибки видны в `docker compose logs web`.
- **После правок шаблонов** страницы не меняются: `docker compose restart web`.

Секреты и их ротация. Плейсхолдеры в `.env` (созданном из `.env.example`)
нужно заменить до первого запуска; удобно генерировать значения так:

```bash
python3 -c "import secrets; print('SECRET_KEY=' + secrets.token_urlsafe(64))"
python3 -c "import secrets; print('RUNNER_TOKEN=' + secrets.token_urlsafe(48))"
```

Периодически меняйте `SECRET_KEY` (завершает все сессии), `RUNNER_TOKEN`
(значение должно совпадать у `web`/`worker` и `runner`), пароль Postgres и
пароль почтового ящика. Файлы `.env` и `smtp.env` в репозиторий не
коммитятся — они перечислены в `.gitignore`.

## Разработка

- Код учеников никогда не выполняется в процессе `web`/`worker` — только внутри
  контейнера-песочницы через `runner`. Сохраняйте это инвариант.
- Любые значения из запросов, попадающие в cookie, сессию или письмо,
  проверяются по белым спискам (см. `learning/theme.py`, `set_theme`,
  валидацию языков в `views.py`).
- Тесты запускаются в отдельной тестовой базе и не трогают данные `db`.

### Проверки

Django-тесты в контейнерном окружении:

```bash
docker compose exec web python manage.py test learning
```

Runner-тесты и браузерные проверки используют зависимости для разработки:

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt
python -m unittest discover -s runner/tests -v

PLAYWRIGHT_BROWSERS_PATH=.playwright-browsers python -m playwright install chromium
RUN_BROWSER_TESTS=1 PLAYWRIGHT_BROWSERS_PATH=.playwright-browsers python manage.py test learning.tests.test_browser
```

Без `RUN_BROWSER_TESTS=1` браузерные проверки пропускаются. В CI обычные тесты,
тесты runner и браузерная проверка раскладки редактора запускаются на Python 3.13.

Линтинг и форматирование (запускаются в CI на каждый push):

```bash
pip install ruff djlint          # из requirements-dev.txt они не ставятся
ruff check .                     # статический анализ Python
ruff format --check .            # форматирование Python
djlint learning/templates --profile=django --lint      # анализ шаблонов
djlint learning/templates --profile=django --check     # формат шаблонов
npx prettier --check "learning/static/learning/**/*.{js,css}"  # JS/CSS
```

Автоисправление: `ruff check . --fix`, `ruff format .`,
`djlint learning/templates --profile=django --reformat`,
`npx prettier --write "learning/static/learning/**/*.{js,css}"`.
Конфигурация — в `pyproject.toml` (ruff, djlint) и `.prettierrc.json`.
Осознанные исключения bandit-проверок (песочница слушает все интерфейсы
внутри контейнера, использует /tmp и exec для кода ученика) зафиксированы
в `pyproject.toml` — не отключайте их глобально.

Зависимости закреплены точными версиями: исходники диапазонов лежат в
`requirements.in` / `requirements-dev.in`, воспроизводимые.lock-файлы
генерируются pip-compile:

```bash
pip install pip-tools
pip-compile requirements.in         # пересобирает requirements.txt
pip-compile requirements-dev.in     # пересобирает requirements-dev.txt
```

