# Полный аудит VPS `vor-smeta`

**Хост:** `192.168.30.183`  
**Дата аудита:** 24.11.2026, 10:09 UTC  
**Режим:** read-only, без изменений. Секреты и содержимое credential-файлов не выводились.

## 1. Архитектура

```mermaid
flowchart TB
    U["Сотрудник<br/>браузер"]

    subgraph EDGE["Внешний контур"]
        DNS["DNS<br/>ai.kdfp.ru → .183<br/>tools/smeta.kdfp.ru → .50"]
        P50["192.168.30.50<br/>nginx reverse proxy<br/>tools.kdfp.ru"]
        S50["192.168.30.50<br/>smeta.kdfp.ru<br/>отдельное приложение"]
    end

    subgraph VPS["VPS 192.168.30.183 · vor-smeta"]
        NG["nginx :80/:443<br/>ai.kdfp.ru → Open WebUI"]
        OW["Open WebUI :8080<br/>user systemd · Python 3.12"]
        MCP["MCP-сервисы<br/>:8098 SMB<br/>:8099 ВОР↔ПД"]
        DOC["Docling Serve<br/>127.0.0.1:5001"]

        subgraph DOCKER["Docker 29.9.2 / containerd 2.4.2"]
            PORTAL["Portal :8090<br/>7 контейнеров"]
            OBS["Observability + BI<br/>14 контейнеров"]
            GESN["GESN :8101<br/>2 контейнера"]
            SUP["Superset :8088"]
            CAD["AutoCAD MCP :8200"]
            TERM["Open Terminal :8100"]
            RUN["GitHub runner<br/>docker.sock RW"]
        end

        DATA[("Root LV 441 ГБ<br/>Docker volumes<br/>данные приложений")]
    end

    subgraph CORP["Корпоративная сеть"]
        AD["AD / LDAP<br/>192.168.30.200:389"]
        SMB["Файловый сервер<br/>192.168.30.200:445<br/>K: / N: / P:"]
    end

    LLM["routerai.ru<br/>LLM API"]
    GH["GitHub<br/>KDFP-IT"]

    U --> DNS
    DNS --> P50
    DNS --> NG
    P50 -->|"tools.kdfp.ru"| PORTAL
    DNS --> S50
    NG --> OW

    OW --> AD
    OW --> LLM
    OW --> MCP
    OW --> DOC
    OW --> CAD
    OW --> TERM
    OW --> GESN

    MCP --> SMB
    PORTAL --> AD
    RUN --> GH
    RUN -->|"deploy"| DOCKER
    DOCKER --> DATA
```

## 2. Хост и ресурсы

| Параметр | Значение |
|---|---|
| ОС | Ubuntu 24.04.5 LTS |
| Ядро | `6.8.0-149-generic` |
| Виртуализация | Hyper-V Guest |
| CPU | Intel Core i9-12900F, 4 ядра / 8 потоков |
| RAM | 23,5 ГиБ; доступно ~13,9 ГиБ |
| Swap | 4 ГиБ, файл `/swap.img` |
| Uptime | 6 дней 5 часов |
| Диск | 500 ГиB виртуальный `sda` |
| `/boot` | 2 ГиБ, занято 201 МБ |
| Root LV | 448 ГиБ → файловая система 441 ГБ |
| Root usage | 83 ГБ занято, 340 ГБ свободно, 20% |
| Data LV | 50 ГиБ, практически пуст |
| LVM VG | `ubuntu-vg` |
| Firewall | UFW включён; точные live-правила доступны только root |
| SSH | порт 22, только публичные ключи; root login и password auth отключены |

### Docker footprint

| Метрика | Значение |
|---|---:|
| Контейнеров запущено | 27 |
| Контейнеров остановлено | 4 |
| Образов | 54 |
| Размер образов | 22,08 ГБ |
| Локальных томов | 25 |
| Размер томов | 9,325 ГБ |
| Build cache | 20,07 ГБ |
| Можно потенциально освободить из build cache | 14,14 ГБ |

Самые тяжёлые процессы по памяти:

- Open WebUI — ~1,6 ГБ;
- AutoCAD MCP — ~1,56 ГБ;
- Metabase — ~1,43 ГБ;
- GESN Match — ~1,05 ГБ;
- Docling — пользовательский сервис, модель хранится отдельно.

## 3. Сеть, домены и порты

### Сеть

- `eth0`: `192.168.30.183/24`
- Шлюз: `192.168.30.1`
- DNS: `192.168.30.200`, `192.168.30.201`
- Docker-сети:
  - `172.17.0.0/16` — `docker0`
  - `172.18.0.0/16` — `obs`
  - `172.19.0.0/16` — `portal_default`
  - `172.20.0.0/16` — старый `metabase_default`, сейчас down
  - `172.21.0.0/16` — `gesn-deploy_default`

### Домены

| Домен | Куда ведёт |
|---|---|
| `ai.kdfp.ru` | `192.168.30.183`, nginx → Open WebUI `:8080` |
| `tools.kdfp.ru` | `192.168.30.50`, nginx reverse proxy → portal `.183:8090` |
| `smeta.kdfp.ru` | `192.168.30.50`, отдельное приложение |

TLS `ai.kdfp.ru`: Let’s Encrypt, действует до **08.02.2027**.  
TLS `tools.kdfp.ru` на `.50`: Let’s Encrypt, действует до **10.02.2027**.

### Публичные/LAN-порты `.183`

| Порт | Сервис |
|---:|---|
| 22 | SSH |
| 80 | nginx default site |
| 443 | `ai.kdfp.ru` |
| 3001 | Metabase |
| 3002 | Grafana |
| 3100 | Loki |
| 4317 | Phoenix OTLP |
| 6006 | Phoenix UI |
| 8001 | GlitchTip |
| 8080 | Open WebUI |
| 8088 | Superset |
| 8090 | Portal |
| 9090 | Prometheus |
| 12345 | Grafana Alloy |

### Loopback-порты

| Порт | Сервис |
|---:|---|
| 5001 | Docling Serve |
| 8098 | SMB MCP |
| 8099 | KDFP review MCP |
| 8100 | Open Terminal |
| 8101 | GESN Match |
| 8200 | AutoCAD MCP |

## 4. Системные службы

### Systemd, активные

- `docker.service`
- `containerd.service`
- `nginx.service`
- `ssh.service`
- `cron.service`
- `systemd-resolved.service`
- `systemd-networkd.service`
- `systemd-timesyncd.service`
- `unattended-upgrades.service`
- `rsyslog.service`
- `polkit.service`
- `udisks2.service`
- `user@1001.service`

### Пользовательские systemd-службы

| Служба | Статус | Назначение |
|---|---|---|
| `open-webui.service` | active | Open WebUI 0.13.4 |
| `docling.service` | active | Docling CPU, `127.0.0.1:5001` |
| `kdfp-mcp.service` | active | MCP App очереди ВОР↔ПД |
| `kdfp-smb-mcp.service` | active | MCP доступа к K/N/P |
| `obs-backup.service` | **failed** | ночной backup observability |

`obs-backup` падает с `203/EXEC`: скрипт `~/obs/scripts/backup.sh` имеет режим `664`, то есть не исполняемый. Последний успешный локальный snapshot observability — **18.11.2026**.

### Cron

- `@reboot` запускает `~/open-webui/run.sh` — дублирует systemd-сервис Open WebUI.
- Каждые 10 минут: ETL Metabase:
  - `etl_llm_usage.py`
  - `classify_chats.py`
  - `etl_vor_checks.py`
- Системные cron: certbot, sysstat, e2scrub.

## 5. Docker-контейнеры

### Portal — 7 контейнеров

| Контейнер | Назначение |
|---|---|
| `portal-portal-1` | Vue/Nuxt shell, nginx `:8090` |
| `portal-auth-1` | LDAP/local auth, матрица доступов |
| `portal-audit-1` | аудит действий |
| `portal-bookmarks-1` | закладки PDF |
| `portal-signatures-1` | проверка подписантов |
| `portal-trench-1` | калькулятор траншей |
| `portal-kac-1` | сборка КАЦ |

Особенность: `AUTH_OPEN=1`, поэтому матрица AD-групп сейчас фактически не применяется — любой валидный LDAP-пользователь получает все 4 инструмента.

### Observability + BI — 14 контейнеров

| Контейнер | Назначение |
|---|---|
| `obs-db` | PostgreSQL 16 |
| `obs-obs-redis-1` | Redis |
| `obs-metabase-1` | Metabase |
| `obs-grafana-1` | Grafana |
| `obs-prometheus-1` | Prometheus, retention 15 дней |
| `obs-loki-1` | Loki |
| `obs-alloy-1` | Grafana Alloy |
| `obs-phoenix-1` | Arize Phoenix |
| `obs-glitchtip-1` | GlitchTip |
| `obs-node-exporter-1` | node exporter |
| `obs-cadvisor-1` | cAdvisor, privileged |
| `obs-postgres-exporter-1` | PostgreSQL exporter |
| `obs-redis-exporter-1` | Redis exporter |
| `obs-blackbox-exporter-1` | blackbox exporter |

### GESN — 2 контейнера

- `gesn-deploy-norms-db-1` — PostgreSQL + pgvector;
- `gesn-deploy-gesn-match-1` — сервис подбора норм, `127.0.0.1:8101`.

### Superset — 1 контейнер

- `superset-trial-superset-1` — пробный Apache Superset, `192.168.30.183:8088`.

### Отдельные контейнеры

- `autocad-mcp` — AutoCAD MCP Pro 1.8.0, ODA File Converter, ezdxf;
- `open-terminal-pilot` — Open Terminal, multi-user, root-mode образ;
- `gh-runner-portal` — self-hosted GitHub Actions runner.

### Остановленные контейнеры

- `autocad-mcp-fonts-previous`
- `autocad-mcp-previous`
- `gh-runner-portal-before-pr22`
- `metabase-metabase-1` — старый Metabase, завершился с кодом 255.

## 6. Тома и данные

### Named volumes

```text
portal_audit-data
portal_bookmarks-data
portal_kac-data
portal_portal-data

obs_grafanadata
obs_lokidata
obs_obs-pgdata
obs_obs-redisdata
obs_prometheusdata

gesn-deploy_gesn-data
gesn-deploy_norms-data

open-terminal-pilot
gh-runner-data

smeta-checker_blobs
smeta-checker_normcache
smeta-checker_pdfcache
smeta-checker_pgdata
smeta-checker_phoenix-data
smeta-checker_redisdata

smeta-combined_blobs
smeta-combined_normcache
smeta-combined_pdfcache
smeta-combined_pgdata
smeta-combined_redisdata
```

Тома `smeta-checker` и `smeta-combined` остались после остановки и удаления контейнеров smeta-checker.

### Основные каталоги

| Путь | Размер | Содержимое |
|---|---:|---|
| `~/.cache` | 7,4 ГБ | кэши HuggingFace/uv/прочего |
| `~/docling` | 7,1 ГБ | модели Docling |
| `/opt/smeta-import` | 3,4 ГБ | старый импорт smeta |
| `~/open-webui` | 2,7 ГБ | приложение, venv, брендинг |
| `~/open-webui/data` | ~714 МБ | SQLite, uploads, vector DB, отчёты |
| `~/cad-data` | 646 МБ | чертежи, work, SMB staging |
| `~/kac-bench` | 365 МБ | тестовые КАЦ |
| `~/oda` | 255 МБ | ODA-файлы |
| `~/gesn-data` | 181 МБ | нормативные данные |
| `~/autocad-mcp` | 28 МБ | исходники AutoCAD MCP |
| `/opt/smeta-checker-combined` | 408 МБ | исходники/деплой smeta |
| `~/automatisation` | 24 МБ | портал и инструменты |
| `~/open-webui/branding` | 336 МБ | кастомный фронт |
| `~/obs` | 6,6 МБ | observability compose/конфиги |

## 7. Приложения и репозитории

### Open WebUI

- Версия: **0.13.4**.
- Запуск: пользовательский systemd, Python 3.12.
- LLM: `routerai.ru`, основная модель `tencent/hy4-flash`.
- LDAP: `192.168.30.200`.
- Пользователей: 12 — 4 администратора, 8 обычных.
- Модели: 5 записей, активна только `Основная`; пресет `kdfp-netdisks` сейчас `is_active=0`.
- Tools:
  - `dxf_len_sum` — активен;
  - `kdfp_audit` — активен;
  - `kdfp_gesn` — активен;
  - `kdfp_network_readonly` — отключён после перехода на MCP.
- Functions:
  - `always_terminal_pilot` — активен;
  - `dwg_autoconvert` — активен;
  - `kdfp_check` — активен;
  - `human_tool_status` — отключён.
- Skills: 4.
- Кастомный middleware patch: пустой `tool_ids` заменяется дефолтными инструментами модели.
- Брендинг собирается через `branding/prepare.py`.
- Контекст-компакция включена, порог 700 000 токенов.

### Portal `tools.kdfp.ru`

- Репозиторий: `KDFP-IT/automatisation`, ветка `main`.
- Репозиторий публичный.
- Compose: `deploy/portal/compose.yaml` + `compose.kac-linux.yaml`.
- Инструменты: закладки PDF, подписанты, траншеи, КАЦ.
- Есть незакоммиченные Metabase ETL-скрипты.

### Docling

- Пользовательский systemd.
- CPU-режим, лимиты по страницам/пакетам.
- Используется для извлечения документов.

### AutoCAD MCP

- Репозиторий: `U-C4N/Autocad-MCP`, ветка `main`.
- Локальный `Dockerfile.kdfp` не закоммичен.
- Версия MCP Pro 1.8.0.
- Движок `ezdxf`, ODA File Converter 27.10.
- Порт `127.0.0.1:8200`.

### SMB MCP

- Собственный сервис `kdfp-smb-mcp`, порт 8098.
- Подключение к K/N/P через `smbprotocol`.
- Сейчас доступен всем пользователям Open WebUI.
- Скачивание — в `/data/work/_smb/<UUID>/`.
- Секреты: `~/.config/kdfp-smb/.env`, режим 600.

### GESN

- Compose `~/gesn-deploy`.
- Исходники `~/gesn-br`.
- Данные `~/gesn-data`.
- pgvector + сервис сопоставления норм.

### Observability

- Compose `~/obs`.
- PostgreSQL, Redis, Grafana, Prometheus, Loki, Alloy, Phoenix, GlitchTip, Metabase.
- Локальный Git без remote.
- Nightly backup сломан.

### Superset

- Пробный deployment `~/superset-trial`.
- Использует общую `obs` PostgreSQL/Redis.
- Порт 8088.

### GitHub runner

- Контейнер `gh-runner-portal`.
- Смонтирован RW `docker.sock`.
- Может менять Docker на хосте, то есть фактически root-equivalent.
- Деплоит `KDFP-IT/automatisation`.

### Open Terminal

- Контейнер `open-terminal-pilot`.
- Образ `kdfp-open-terminal:rootmode`.
- Внутри работает root, установлен sudo.
- Multi-user включён.
- `/data/work` общий RW.
- Доступ к терминалу в Open WebUI открыт всем пользователям.

### Остановленные/архивные компоненты

- `smeta-checker` — контейнеры остановлены и удалены, код и тома остались.
- Старый Metabase compose — остановлен.
- `apps/office-chat` — код есть, отдельный сервис не запущен.
- `~/kdfp-pipe` — Pipe для ВОР↔ПД, не отдельный сервис.
- `~/kac-bench` — тестовые документы и архивы.

## 8. Бэкапы

### Существуют

1. **Полный образ корня VM на сетевой шаре**, создан 18.11:
   - `\\kdfp-srv2\BackUp VM\vor-smeta-root-2026-11-18.img` — 63 ГБ;
   - `\\kdfp-srv2\BackUp VM\vor-smeta-files-2026-11-18\` — ~4,2 ГБ архивов.
   - Сейчас шара на VPS не смонтирована; сегодня доступность/целостность образа не проверялась.
   - Образ соответствует состоянию до расширения диска до 500 ГБ.

2. **Open WebUI**:
   - `~/open-webui/data.bak-2026-11-18`;
   - `webui.db.before-pymupdf-20261123`;
   - `webui.db.before-hy4-20261120-041753`;
   - `webui.db.bak-fallback`.

3. **Observability**, snapshot 18.11:
   - PostgreSQL dumps;
   - Grafana/Loki/Prometheus volume archives.

4. **Portal before PR22**:
   - tracked patch;
   - untracked Metabase tar.

### Проблемы

- Автоматический observability backup не работает с 20.11 из-за отсутствия executable bit.
- Локальные бэкапы находятся на том же диске, что и основные данные.
- Нет проверенной процедуры восстановления.
- Нет регулярного off-host backup для Docker volumes, Open WebUI и конфигураций.
- В obs backup не входят `superset_trial`, Redis, `portal_audit-data`, `portal_portal-data`.

## 9. Главные риски

### Критические

1. **SMB MCP открыт всем пользователям от личной учётной записи `n.gritsenko`.**  
   Любой пользователь Open WebUI может читать всё, что доступна эта учётная запись на K/N/P.

2. **GitHub runner имеет RW `/var/run/docker.sock`.**  
   Это root-equivalent доступ к VPS. Компрометация runner или вредоносный workflow означает полный контроль над хостом.

3. **Open Terminal работает от root внутри контейнера, с sudo и общей RW-папкой.**  
   Multi-user разделяет домашние каталоги, но не является полноценной границей безопасности.

### Высокие

4. **Backup observability сломан**, а остальные backup-процессы не имеют проверенного restore.
5. **Мониторинг доступен по LAN**, Loki без аутентификации, GlitchTip разрешает регистрацию.
6. **Портал `AUTH_OPEN=1`** — AD-матрица доступов не действует.
7. **Публичный репозиторий `automatisation`** — внутренний код портала доступен публично.
8. **Кастомный patch Open WebUI** будет потерян при обновлении пакета.
9. **Пресет `kdfp-netdisks` сейчас отключён** (`is_active=0`), несмотря на выданные доступы.

### Средние

10. Docker build cache — 20 ГБ; старые образы, контейнеры и smeta-тома занимают место.
11. Дублирующий cron `@reboot` для Open WebUI рядом с systemd.
12. Секреты хранятся в домашнем каталоге пользователя; компрометация `nikita_g` раскрывает их.
13. Содержимое документов и запросы уходят во внешний LLM `routerai.ru`.
14. Нет автоматической очистки `/data/work/_smb/<UUID>/`.

## 10. Что не удалось проверить без root

- Точные live-правила UFW/nftables.
- Полные метаданные LVM.
- Состояние root-owned Git-репозиториев `/opt/smeta-checker*`.
- Содержимое приватных TLS-ключей и отдельных root-only логов.
- Полный restore-тест сетевого VM-образа.

**Итог:** VPS — многофункциональный стенд с порталом, Open WebUI, MCP-инструментами, CAD, BI и мониторингом. Архитектура рабочая, но сейчас она слишком открыта наружу и внутрь: SMB, терминал, GitHub runner и мониторинг — основные точки риска.
