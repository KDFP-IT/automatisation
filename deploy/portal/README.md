# Рабочее место

Оболочка портала — SPA на Vue 3 + Nuxt UI (`apps/portal/src`), собирается в образ стадией `node:24-alpine`. Меню по-прежнему берётся из `/portal/tools.json`, инструменты открываются в iframe с `?embed=1`.

Локальная разработка оболочки:

```sh
cd apps/portal
npm ci
npm run dev   # http://127.0.0.1:5173/
```

Для локальной разработки с живыми инструментами поднимите Compose и проксируйте `/bookmarks`, `/signatures`, `/trench`, `/kac` на `127.0.0.1:8090` (см. `server.proxy` в `vite.config.mjs`).

Соберите нужные образы командами из корневого README. Для локального запуска всех инструментов из `deploy/portal` задайте в `.env` теги:

```dotenv
PORTAL_IMAGE=kdfp-portal-shell:local
BOOKMARKS_IMAGE=kdfp-portal-bookmarks:local
SIGNATURES_IMAGE=kdfp-portal-signatures:local
TRENCH_IMAGE=kdfp-portal-trench:local
KAC_IMAGE=kdfp-portal-kac:local
AUTH_IMAGE=kdfp-portal-auth:local
AUDIT_IMAGE=kdfp-portal-audit:local
KP_IMAGE=kdfp-portal-kp:local
```

Для обработки КП добавьте в локальный или серверный `deploy/portal/.env` значение `OPENWEBUI_API_KEY=...` с действующим ключом служебной учётной записи Open WebUI. Ключ доступен только контейнеру КП. Модель автоматически определяется при запуске обработки из единственной доступной этой учётной записи модели. Навык по умолчанию имеет ID `-2` (при необходимости `OPENWEBUI_SKILL=-2`). После изменения ключа пересоздайте контейнер `kp` командой `docker compose -f compose.yaml -f compose.kac-linux.yaml up -d --no-deps kp`.

### Согласование поставщиков

Сервис `supplier-approval` запускается общим Compose и использует авторизацию КАЦ. Для поиска юридических адресов и уточнения населённых пунктов добавьте в серверный `deploy/portal/.env` значение `DADATA_API_KEY=...` (если ключ отсутствует, предусмотрен поиск через открытые данные ФНС; качество заполнения может быть ниже). Ключ передаётся только сервису согласования. После изменения ключа пересоздайте этот сервис.

В образ включён обезличенный образец письма. Чтобы использовать внутренний утверждённый шаблон с фирменным оформлением, администратор один раз копирует подготовленный шаблон DOCX (с заголовком ведомости и семью графами) в постоянный том сервиса из защищённого источника:

```sh
docker compose cp /path/to/letter-template-private.docx supplier-approval:/data/letter-template-private.docx
```

Шаблон читается при каждом формировании Word, поэтому перезапуск не требуется. Убедитесь, что файл читается пользователем контейнера (UID 10001). Не размещайте внутренний шаблон в публичном репозитории. Том `supplier-approval-data` сохраняет этот файл, кэш адресов и справочник зон, а `kp-approval-data` хранит результаты считывания КП для передачи в согласование. При обновлении используйте `docker compose up -d`, не удаляйте эти тома.


```sh
docker compose -f compose.yaml -f compose.kac-linux.yaml up -d
```

Портал доступен на `http://127.0.0.1:8090/`. Чтобы обновить только КАЦ, укажите новый `KAC_IMAGE` и выполните:

```sh
docker compose -f compose.yaml -f compose.kac-linux.yaml up -d --no-deps kac
```

Для нового инструмента с собственным адресом добавьте ссылку в `catalog/tools.json`. Для встроенного инструмента также добавьте маршрут в `routes/`, проверьте конфигурацию `docker compose exec portal nginx -t` и примените её командой `docker compose exec portal nginx -s reload`.

## Встраивание инструмента

Портал открывает встроенные инструменты в iframe с параметром `?embed=1` и сам не трогает их документ. Инструмент отвечает за свой вид в обоих режимах:

```js
// embed.js, подключается в <head> до стилей
if (window.self !== window.top || new URLSearchParams(window.location.search).has("embed")) {
  document.documentElement.dataset.embedded = "";
}
```

```css
/* embedded.css */
[data-embedded] header > .brand { display: none; }
```

Правила: собственная шапка инструмента скрывается только при `[data-embedded]`; самостоятельный запуск (`docker run`) её сохраняет. Портал не вставляет стили в чужой документ и не требует доступа к `contentDocument`.

Дополнительно: инструмент должен разрешать встраивание заголовком `Content-Security-Policy: frame-ancestors 'self'` и блокировать встраивание себя на чужих сайтах — `'self'`, а не `*`. У портала `frame-ancestors 'none'`.

## Доступ через Active Directory

Сервис `auth` (`apps/auth`): вход по паре local либо bind `login@kdfp.ru` в AD, сессии — подписанные cookie. nginx проверяет каждый инструмент через `auth_request /auth/check?tool=<id>`: без сессии — 401, без права — 403. Меню фильтруется по `/auth/me`.

```sh
docker build -t kdfp-portal-auth:local -f apps/auth/Dockerfile .
```

Матрица доступов — `access/access.toml` (DN групп под реальный AD, см. `apps/auth/README.md`). Переменные — в `compose.yaml` (`AUTH_MODE`, `LDAP_URL`, `LDAP_BASE_DN`, `SESSION_SECRET`, …): секреты только из окружения/сейфа, не в git. Проверка AD с VPS: `python3 apps/auth/scripts/verify-ad.py --url ldap://192.168.30.200:389 --base-dn DC=kdfp,DC=ru --login <sAMAccountName> --group-dn '<DN>'.

## Проверка оформления ПД

Из `deploy/portal` соберите и запустите обработчик:

```sh
docker compose -f compose.yaml -f compose.kac-linux.yaml -f compose.pd.yaml up -d --build --no-deps --wait pd
```

GitHub Actions запускает ПД, когда переменная репозитория `PORTAL_ENABLE_PD`
равна `1`. Отдельный воркер и общая папка не нужны. В образ уже входят
LibreOffice и шрифты; Times New Roman в DOCX сохраняется, для серверного
предпросмотра используется совместимый Liberation Serif. Вёрстка в Microsoft
Word не проверяется и может отличаться.

После развёртывания проверьте `/pd/api/health` из контейнера и загрузите
контрольный DOCX через портал. Проверьте предпросмотр и скачивание результата.

## Транспортные схемы КАЦ

Сервис входит в штатный Compose и запускается при выкладке портала.
Для отдельной локальной сборки из папки deploy/portal:

    docker compose up -d --build --no-deps --wait --wait-timeout 75 transport

Меню и маршруты инструмента используют существующее разрешение КАЦ.
В AD достаточно членства в группе, указанной в tools.kac. Проверка
доступа проходит на каждом запросе, включая скачивание файлов.

Проверка состояния внутри контейнера обращается к /transport/health.
Docker перезапускает завершившийся процесс по политике unless-stopped.
При потере Chromium сервер завершает процесс, чтобы Docker поднял его
вместе с браузером. Если сервис временно недоступен, портал показывает
сообщение с возможностью повторить попытку.

## Резервное копирование проектов калькулятора траншей

CD перед применением обновления делает проверенную согласованную копию SQLite.
Если копирование существующей БД не удалось, развёртывание останавливается.
Сервис `trench-backup` выполняет копирование при запуске и затем не реже раза
в сутки, повторяя неудачные попытки каждую минуту. Копии старше 30 дней
удаляются после успешного нового бэкапа. Сервис работает без сети.

Копии находятся на файловой системе VPS, по умолчанию в
`/var/backups/kdfp/trench` (переопределение в `.env`: `TRENCH_BACKUP_DIR`).
Это отдельный bind mount, вне рабочего Docker-тома `portal-data`.
Директория и файлы доступны UID 2000 и администратору VPS. Внешнее
резервирование VPS следует обеспечивать отдельно.

Для ручной копии и проверки расписания из `deploy/portal`:

```sh
docker compose -f compose.yaml -f compose.kac-linux.yaml -f compose.trench-backup.yaml run --rm --no-deps trench-backup python /app/api/portal_backup.py --once
docker compose -f compose.yaml -f compose.kac-linux.yaml -f compose.trench-backup.yaml ps trench-backup
docker compose -f compose.yaml -f compose.kac-linux.yaml -f compose.trench-backup.yaml logs --tail 20 trench-backup
```

Для восстановления используйте выбранную проверенную копию SQLite; сначала
сохраните актуальную БД, остановите калькулятор и согласуйте восстановление
вместе с администратором. История копий не заменяет внешнее резервирование.
