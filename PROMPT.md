# Промт: работа с GitHub и хостингом bothost

> Универсальная шпаргалка. Не привязана к конкретному проекту — подходит для
> любого репозитория и любого бота. Скопируй файл в новый чат или скажи агенту:
> «прочитай `D:\ds\PROMPT.md` и работай по нему».
> Обновлено: 2026-12-08.

---

## Окружение на этой машине

| Что | Где |
|---|---|
| ОС / оболочка | Windows, PowerShell (пользователь `jesus`) |
| Git (портативный) | `D:\tools\PortableGit\cmd\git.exe` |
| GitHub CLI | `C:\Users\jesus\AppData\Local\Microsoft\WinGet\Packages\GitHub.cli_Microsoft.Winget.Source_8wekyb3d8bbwe\bin\gh.exe` |
| GitHub-аккаунт | `tttsss228007-ctrl` (залогинен в `gh` и в браузере) |
| bothost | <https://bothost.ru>, аккаунт `ia_Dayn`, тариф **Basic** (залогинен в браузере) |
| winget | есть (v1.29), но GUI-установщики требуют UAC — ставить без админа |

В новой сессии PowerShell портативный git может не быть в PATH — подставляй
полный путь или добавляй в начало команды:

```powershell
$env:Path = "D:\tools\PortableGit\cmd;" + $env:Path
```

Проверка готовности:

```powershell
git --version
gh auth status        # должно быть: Logged in to github.com account tttsss228007-ctrl
```

### Правила общения

- Отвечай по-русски, кратко и по делу, с конкретными командами.
- Секреты (токены, пароли, ключи) **никогда** не печатай в ответах и не коммить.
- Не вводи за пользователя пароли, 2FA, капчи и подтверждения платежей — это
  делает он сам (браузерная автоматизация должна остановиться и попросить).
- После каждого шага в панели/браузере проверяй результат (снимок страницы,
  лог, `gh api`), а не просто «нажал и пошёл дальше».

---

## GitHub

### Пуш в существующий репозиторий

```powershell
$env:Path = "D:\tools\PortableGit\cmd;" + $env:Path
cd <папка-проекта>
git add -A
git commit -m "что изменил"
git push
```

`gh auth setup-git` уже выполнен — credential helper берёт токен из keyring,
пароль не спрашивается. Если git внезапно просит логин:

```powershell
& "C:\Users\jesus\AppData\Local\Microsoft\WinGet\Packages\GitHub.cli_Microsoft.Winget.Source_8wekyb3d8bbwe\bin\gh.exe" auth setup-git
```

### Создать репозиторий и запушить

```powershell
cd <папка-проекта>
git init -b main
git add -A
git commit -m "initial commit"
gh repo create <имя> --private --source . --remote origin --push
```

Публичный: `--public`. Позже видимость меняется так:

```powershell
gh repo edit <owner>/<repo> --visibility public --accept-visibility-change-consequences
```

### Полезные команды

| Задача | Команда |
|---|---|
| Список репозиториев | `gh repo list` |
| Информация о репо | `gh api repos/<owner>/<repo>` |
| Файлы в корне | `gh api repos/<owner>/<repo>/contents --jq ".[].name"` |
| Добавить deploy key | `gh repo deploy-key add <pub-файл> -R <owner>/<repo> --title "..."` |
| Список deploy keys | `gh repo deploy-key list -R <owner>/<repo>` |
| Удалить deploy key | `gh repo deploy-key delete <id> -R <owner>/<repo>` |
| Выйти из аккаунта | `gh auth logout` |

### Git-грабли (проверено на этой машине)

1. **Путь в credential helper с обратными слэшами ломается** — git запускает
   helper через bash. Помогает `gh auth setup-git` (он ставит путь в кавычках)
   или путь с прямыми слэшами.
2. Файлы `.bat` держим в `CRLF` через `.gitattributes`:
   ```
   * text=auto
   *.bat text eol=crlf
   *.py text eol=lf
   ```
3. `.gitignore` обязателен: `.env`, `*.log`, `venv/`, `__pycache__/`, `data/`.
4. Токен GitHub нельзя создать через API (fine-grained PAT — только через веб).
   Для деплоя на сторонний хостинг лучше **deploy key** (read-only на один репо):
   ```powershell
   ssh-keygen -t ed25519 -N '""' -C "deploy" -f C:\Users\jesus\.ssh\<имя>
   gh repo deploy-key add C:\Users\jesus\.ssh\<имя>.pub -R <owner>/<repo> --title "deploy"
   ```
5. Не печатать токены: если нужно передать токен в файл —
   `gh auth token | Set-Content <файл> -NoNewline` (в консоль не выводится).

---

## Хостинг bothost.ru

### Как устроено

- Каждый бот — отдельный **Docker-контейнер**. Код собирается из репозитория
  (Git по HTTPS) или из zip-архива.
- Python: зависимости ставятся из `requirements.txt` в корне репозитория,
  точка входа — `main.py` (или `bot.py`, или поле «Главный файл»).
- Рабочая папка контейнера — `/app`; `DATA_DIR=/app/data` **переживает**
  пересборку (в отличие от остального диска).
- Тарифы: Free (1 бот, 256 MB — на этом аккаунте **отключён**), Basic (5 ботов),
  Pro (20 ботов). Аккаунт `ia_Dayn` на Basic.

### Ключевые страницы

| Страница | URL |
|---|---|
| Дашборд | <https://bothost.ru/dashboard> |
| Создать бота (из Git) | <https://bothost.ru/create-bot.php> |
| Подключение приватного репозитория | <https://bothost.ru/admin-repos.php> |
| Тарифы | <https://bothost.ru/pricing.php> |
| Профиль (тумблеры интерфейса) | <https://bothost.ru/profile.php> |
| Управление ботом | `https://bothost.ru/bot-manage.php?bot=<bot_id>` |

Документация: <https://bothost.ru/docs/>; машинный индекс —
<https://bothost.ru/llms.txt> (статьи доступны как `.md`: например
<https://bothost.ru/docs/environment-variables.md>).

### Создание бота из Git (форма)

Поля: название → платформа (Telegram/Discord/Max/VK) → язык (Python/Node/Go) →
версия Python → **Bot Token** → регион → переменные окружения (пары ключ/значение
или кнопка «Загрузить из файла .env») → **Git URL репозитория** → ветка →
описание. В «Дополнительные настройки» можно задать главный файл.

- Git URL — **HTTPS** (`https://github.com/<owner>/<repo>.git`), SSH-адреса
  форма не принимает.
- Публичный репозиторий клонируется сразу, токен не нужен.
- Приватный: сначала подключить на `/admin-repos.php`, иначе сборка упадёт с
  `fatal: could not read Username for 'https://github.com'`.

### Приватный репозиторий в bothost

Панель сама генерирует пару ключей и **показывает свой публичный ключ**
(`ssh-ed25519 ... bothost-repo-<id>`). Его нужно добавить в GitHub:
Settings → Deploy keys → read-only. Затем «Проверить доступ».

- Метод **SSH** работает только с URL `git@github.com:<owner>/<repo>.git`.
  Если вписать HTTPS-URL и выбрать SSH — проверка упадёт (панель не
  переписывает URL). Для HTTPS-URL нужен метод **HTTPS + токен**
  (`Username: x-access-token`, `Token: PAT`).
- Сгенерированный ключ панели **read-only и на один репозиторий** — это
  безопаснее, чем личный PAT.

### Переменные окружения

Вкладка **«Переменные»** в карточке бота. Платформа сама добавляет
`DISCORD_BOT_TOKEN`, `DATA_DIR`, `PIP_*` — их не трогать. Пользовательские
добавляются кнопкой «Добавить»; есть импорт `.env`.

Важно: **изменение переменных пересоздаёт контейнер, но не пересобирает образ**.
Новый код так не подхватится.

### Деплой и обновление

1. Запушить код в GitHub.
2. Карточка бота → вкладка **«Репозиторий»** → **«Сохранить и пересобрать»**.
3. Подождать ~1.5–2 минуты, смотреть вкладку **«Работа»** (логи запуска) или
   **«Сборка»** (`==> Cloning ...`, `pip install`).

Вкладки карточки: `Токен`, `Переменные`, `Домен`, `Запуск`, `Репозиторий`,
`Файлы`, `Консоль`, `Бэкапы`, «Локально beta».

### Деплой из архива (альтернатива Git)

Работает на Basic/Pro и только на тестовой ноде. Включается тумблером в
профиле, после чего на дашборде появляется «Загрузить из архива». В zip:
`main.py` + `requirements.txt` (без `venv`, `.git`, `__pycache__`), до 100 МБ.
Нельзя перезалить zip в бота, созданного из Git, и наоборот.

### Типичные ошибки

| Симптом | Причина |
|---|---|
| `could not read Username for 'https://github.com'` | приватный репо без токена/ключа |
| `4004` / `4014` в логах | неверный токен платформы (Discord/Telegram) |
| `ModuleNotFoundError` после сборки | пакета нет в `requirements.txt` |
| `Cannot find module '/app/index.js'` | неверный главный файл, укажи в настройках |
| Бот «Stopped» после пересборки | смотри «Работа»/«Сборка», чаще ошибка в коде при старте |

### Браузерная автоматизация панели

Браузер пользователя уже залогинен в bothost и GitHub — можно работать через
MCP `browse`. Пользователь иногда закрывает вкладки: просто открой новую
(`navigate`), не логинься заново. Пароли, 2FA и оплату не вводить.

---

## Быстрый чек-лист деплоя любого Python-бота

1. В репозитории: `main.py`, `requirements.txt`, `.gitignore`, `.gitattributes`.
2. Секреты — только в env (панель) или в локальном `.env` (в `.gitignore`).
3. `git push`.
4. bothost → создать бота (платформа, язык, Python 3.11, Git URL HTTPS, ветка).
5. Добавить env-переменные, нажать «Сохранить».
6. Проверить логи: успешный вход, отсутствие исключений.
7. После правок кода — снова push и «Сохранить и пересобрать».
8. Убедиться, что **не запущена вторая копия** бота на другом хосте/ПК.
