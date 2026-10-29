# КодУчёба — Django

## Локальная разработка без Docker

Нужен Python 3.12+ (для production-образа используется Python 3.13).

```
python -m venv .venv  
\# Windows: .venv\\\\Scripts\\\\activate  
\# Linux/macOS: source .venv/bin/activate  
python -m pip install -r requirements.txt  
python manage.py migrate  
python manage.py runserver 5001
```

Без переменных PostgreSQL проект продолжает использовать SQLite, чтобы сохранить удобный локальный режим. Проверка кода при этом требует запущенных Redis, Celery worker и runner service; рекомендуемый способ — Docker Compose ниже.

## Развёртывание на VPS/выделенном сервере с Docker

1. Установите Docker Engine и Compose plugin. Разворачивайте приложение за HTTPS reverse proxy (например, Caddy или Nginx); не публикуйте порты PostgreSQL, Redis и runner в интернет.

2. Скопируйте `.env.example` в `.env` и замените `SECRET\_KEY`, `POSTGRES\_PASSWORD`, `RUNNER\_TOKEN`, `ALLOWED\_HOSTS`, `CSRF\_TRUSTED\_ORIGINS` на собственные значения. `RUNNER\_TOKEN` должен быть длинным случайным секретом. Не добавляйте `.env` в Git.

3. Запустите:

```
docker compose up -d --build  
docker compose ps  
docker compose logs -f web worker runner
```

Сервис `web` применяет миграции и собирает статику перед запуском Gunicorn. Данные PostgreSQL и Redis хранятся в Docker volumes.

4. Создайте администратора:

```
docker compose exec web python manage.py createsuperuser
```

5. Настройте reverse proxy на `127.0.0.1:8000` (при необходимости поменяйте `WEB\_PORT` в `.env`) и включите HTTPS. Для `ALLOWED\_HOSTS` указывайте только реальные домены, а для `CSRF\_TRUSTED\_ORIGINS` — полные origin с `https://`.

6. Убедитесь, что reverse proxy перезаписывает заголовок `X-Forwarded-Proto` (`https` для HTTPS-запросов). При работе через такой доверенный proxy оставьте `SECURE\_SSL\_REDIRECT=True`; при локальной проверке без HTTPS установите `SECURE\_SSL\_REDIRECT=False`.

7. Регулярно делайте резервные копии базы PostgreSQL и тестируйте восстановление. Перед обновлением сделайте backup, затем обновите код и выполните `docker compose up -d --build`.

### Архитектура проверки решений

- Django проверяет права доступа, сохраняет отправку и помещает задачу в очередь Celery/Redis.

- Отдельный Celery worker запрашивает внутренний runner service.

- Runner создаёт отдельный контейнер на каждый тест. Контейнер кода работает без сети, от непривилегированного пользователя, с read-only root filesystem, лимитами CPU/RAM/PID и удаляется после теста.

- Runner service использует `/var/run/docker.sock`, чтобы создавать sandbox-контейнеры. Доступ к нему фактически даёт широкие права на Docker-хост, поэтому runner не публикуется наружу, использует отдельную внутреннюю сеть и токен. Для более высокого уровня защиты вынесите runner на отдельный VPS/хост, а не размещайте его на сервере с важными секретами.

- Не отключайте изоляцию и не запускайте пользовательский код через `exec()` в Django. Пользовательский код исполняется только внутри sandbox-контейнера.

## Тесты и формат задания

Преподаватель может задать:

- режим `program`: программа читает `input` из stdin и вывод сравнивается с `expected`;

- режим `function`: ученик определяет заданную функцию, тест передаёт аргументы из `args`, а результат сравнивается с `expected`;

- разрешённые языки `python` и `javascript`;

- открытые (`visibility: public`) и скрытые (`visibility: hidden`) тесты;

- веса тестов `points` от 1 до 100;

- подробную обратную связь для открытых тестов или только итоговый статус.

Пример JSON для функции:

```
\{  
  "title": "Сумма двух чисел",  
  "description": "Реализуйте функцию add(a, b), возвращающую сумму.",  
  "tasks": \[  
    \{  
      "title": "Сложение",  
      "description": "Определите функцию add(a, b).",  
      "execution\_mode": "function",  
      "function\_name": "add",  
      "function\_parameters": \["a", "b"\],  
      "return\_type": "number",  
      "allowed\_languages": \["python", "javascript"\],  
      "feedback\_mode": "detailed",  
      "test\_cases": \[  
        \{"args": \[2, 3\], "expected": 5, "visibility": "public", "points": 1\},  
        \{"args": \[-1, 1\], "expected": 0, "visibility": "hidden", "points": 2\}  
      \]  
    \}  
  \]  
\}
```

Старые задачи с `test\_cases: \[\{"input": "", "expected": "..."\}\]` сохраняются и конвертируются миграцией в открытые тесты режима `program`. Поле `Task.test\_cases` оставлено для совместимости с импортом/экспортом; структурированные тесты хранятся в отдельной таблице.

## Миграции и сохранность данных

При первом запуске Django применяет миграцию `0004\_code\_runner`: новые поля добавляются с совместимыми значениями по умолчанию, существующие тесты копируются в новую таблицу без удаления исходного JSON. Изменение задания сбрасывает отметки выполнения, но не удаляет сохранённый код и историю отправок. Удаление модуля/задачи продолжает каскадно удалять зависимые прогресс/отправки согласно внешним ключам.

## Проверки перед релизом

```
python -m compileall -q learning learning\_project runner  
python manage.py check  
python manage.py makemigrations --check --dry-run  
python manage.py test
```

В текущей среде разработки Docker и зависимости Django не были доступны для полноценного запуска Compose и тестового набора. Поэтому эти команды нужно выполнить в собранном Docker-окружении до переключения production-трафика.

