# gamewatch

Telegram-бот, который **раз в день** проверяет:

- 💰 **скидки в Steam** — пишет, только если цена опустилась до заданного порога или ниже;
- 🧩 **новости о нативных портах** (Android / PC / Nintendo Switch, ремастеры, фанатские порты) — через Google News RSS (RU + EN);
- ⚙️ помечает новости, где упоминается MediaTek / Dimensity / Mali / Helio (важно для Dimensity 8300 Ultra).

Игры добавляются и удаляются **командами прямо в боте**. Состояние (что уже отправлено) хранится в `data/*.json` и автоматически коммитится в репозиторий — сервер не нужен, работает на бесплатном GitHub Actions.

---

## Что уже отслеживается

**Цены (порог в рублях):**

Цена берётся напрямую из магазина — Steam Store API, регион из `config.json` (`ru`). Это фактическая цена со страницы игры, а не новость. Статьи и посты о скидках, распродажах и «подешевела» в ленту **не попадают**: у порт-новостей есть отдельный фильтр `price_news_patterns`.

| Игра | Порог |
|---|---|
| Routine | ≤ 400 ₽ |
| Cleared Hot | ≤ 300 ₽ |
| Species: Unknown | ≤ 200 ₽ |
| Eriksholm: The Stolen Dream | ≤ 500 ₽ |
| The Alters | ≤ 400 ₽ |
| HUNTDOWN | ≤ 200 ₽ |
| JDM: Japanese Drift Master | ≤ 250 ₽ |
| BeamNG.drive | ≤ 350 ₽ |
| HUNTDOWN: OVERTIME | ≤ 200 ₽ |
| My Friend Pedro | ≤ 150 ₽ |
| Hail to the Rainbow | ≤ 250 ₽ |
| 7th Sector | ≤ 100 ₽ |
| The Last Caretaker | ≤ 250 ₽ |

**Порты (без Steam-цены):** Colin McRae Rally 2005, Battlefield: Bad Company, Battlefield: Bad Company 2, Colin McRae: DiRT, DiRT 2/3/4, Richard Burns Rally, Wreckfest, Kane & Lynch: Dead Men, Kane & Lynch 2: Dog Days, DiRT Rally, DiRT Rally 2.0, V-Rally 4, Gravel, Firewatch, Mafia II, Need for Speed: The Run.

---

## Команды бота

| Команда | Что делает |
|---|---|
| `/find <название>` | поиск игры в Steam (узнать appid) |
| `/add <appid> [макс. цена]` | добавить игру и следить за ценой |
| `/addport <название>` | следить за новостями о порте (без Steam) |
| `/price <appid> <сумма\|off>` | порог цены |
| `/remove <appid или ключ>` | удалить игру (ключ виден в `/list`) |
| `/list` | цены и порты отдельными списками |
| `/check` | проверить прямо сейчас |
| `/id` | chat id |

Повторно одно и то же не присылается: дедупликация по id новости и по цене.

### Хештеги

Каждая строка уведомления помечается типом, чтобы потом искать по нему в Telegram:

| Хештег | Что это |
|---|---|
| `#скидка` | цена опустилась до порога |
| `#порт` | новость или новая тема о порте |

Например, в поиске чата `#скидка` покажет все ценовые уведомления, `#порт` — все новости о портах. Если по одной игре пришло и то и другое, теги будут на своих строках.

---

## Как ищутся порты

Для каждой игры задаются `patterns` (регэкспы) и/или `aliases`. Это защищает от путаницы:

- «DiRT 2» не ловится заголовком про «DiRT 3»;
- «Kane & Lynch» не ловится новостью про «Kane & Lynch 2»;
- «Wreckfest» не ловится про «Wreckfest 2»;
- «Mafia II» не ловится про «Mafia III».

Запрос в Google News: `"<игра>" (android OR apk OR порт OR native OR port OR remaster ...)`, отдельно RU и EN. Свежесть проверяется по дате публикации (по умолчанию 7 дней) — старые статьи не присылаются, даже если Google вернул их в выдаче.

Дополнительно бот смотрит:

- **Telegram-канал @Mobsik** (`t.me/s/Mobsik`) — там публикуют Android-порты и «нативные версии с эмулятором». Дубли вида «Скачай игру по ссылке ниже!» и вечерние дайджесты отфильтровываются.
- **4PDA, раздел «Неофициальные порты»** (`showforum=1273`) — только **новые темы**. Новая тема определяется по возрастающему id: у 4PDA он всегда больше предыдущих. Старая тема, которую подняли новым сообщением, имеет меньший id и **не** считается новинкой. При первом запуске все текущие темы запоминаются как база, чтобы не прислать 30 старых портов сразу.

Все три источника проходят через одни и те же `patterns`/`aliases`, поэтому «DiRT 2» не сработает на теме «DiRT 3».

Добавить свою игру с точной настройкой можно вручную в `data/games.json`:

```json
{
  "appid": null,
  "title": "Need for Speed: The Run",
  "patterns": ["\\b(?:need\\s+for\\s+speed|nfs)\\s*:?\\s*the\\s+run\\b"],
  "aliases": ["NFS The Run"],
  "watch_ports": true,
  "enabled": true
}
```

---

## Быстрый старт

### 1. Создать бота

[@BotFather](https://t.me/BotFather) → `/newbot` → получить **токен** `123456:AA...`. Написать боту `/start`.

### 2. Залить проект на GitHub

```powershell
cd K:\opencode\gamewatch
git init
git add .
git commit -m "init"
git branch -M main
git remote add origin https://github.com/<ваш_логин>/gamewatch.git
git push -u origin main
```

Публичный репозиторий удобнее: Actions для публичных репо бесплатны без лимита минут, секретов в коде нет.

### 3. Секреты

**Settings → Secrets and variables → Actions → New repository secret**

| Имя | Значение |
|---|---|
| `TELEGRAM_TOKEN` | токен от BotFather |
| `TELEGRAM_CHAT_ID` | *(необязательно)* ваш chat id (`/id` или @userinfobot) |

Без `TELEGRAM_CHAT_ID` бот привяжется к тому, кто первым напишет команду.

### 4. Включить Actions

Вкладка **Actions** → включить workflow `gamewatch`. Первый запуск можно сделать вручную: **Run workflow**.

### 5. Проверить

```
/list
/check
```

Первый `/check` пришлёт свежие (до 7 дней) новости о портах, дальше — только новые.

---

## Настройки (`config.json`)

```json
{
  "region": "ru",
  "language": "russian",
  "daily_time": "09:00",
  "utc_offset": 3,
  "news_window_days": 7,
  "max_items_per_game": 5,
  "request_delay": 2.0,
  "port_keywords": ["port", "android", "apk", "nintendo switch", "native", "порт*", "натив*", "..."],
  "compat_keywords": ["mediatek", "dimensity", "mali", "helio"],
  "price_news_patterns": ["скидк", "распродаж", "подешев", "price drop", "on sale", "discount"],
  "telegram_channels": ["Mobsik"],
  "fourpda_forums": [1273]
}
```

- `*` в конце ключевого слова = префикс (`порт*` → порт, порта, порты, портом).
- `request_delay` — пауза между запросами к Google News, чтобы не ловить 429.
- `price_news_patterns` — регэкспы: новости с такими словами не присылаются как порт-новости (цены и скидки бот берёт только из магазина).
- `telegram_channels` — список публичных каналов (без `@`), которые читаются через `t.me/s/`.
- `fourpda_forums` — id разделов 4PDA; новые темы раздела становятся уведомлениями.
- Регион влияет на цены Steam. Игры, недоступные в регионе (например, Witcher 3/Cyberpunk в `ru`), не дадут цену — поставьте `"region": "kz"` или `"us"`.

---

## Локальный запуск

```powershell
cd K:\opencode\gamewatch
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

$env:TELEGRAM_TOKEN="123456:AA..."
$env:GAMEWATCH_DRY_RUN="1"        # ничего не отправлять, только печатать
python -m src.main --check
```

Убрать `GAMEWATCH_DRY_RUN`, чтобы отправлять реально.

---

## Ограничения

- **Источники:** Google News (RU+EN), Telegram-канал @Mobsik, раздел 4PDA «Неофициальные порты». Reddit и YouTube из GitHub Actions отдают 403/не резолвятся.
- **4PDA** отдаёт публичную страницу раздела, но может блокировать IP датацентров (GitHub Actions). Если так — в логе будет `[4pda] forum 1273: ...`, остальные источники продолжат работать.
- 4PDA присылает только **новые темы**; давно существующая тема с обновлением порта не считается новой.
- Google News иногда отвечает **429** — встроены паузы и 3 ретрая; если игра пропущена, она проверится на следующий день.
- Полная проверка 31 игры занимает ~2–3 минуты (лимит job — 10 минут).
- GitHub cron может опаздывать на 5–20 минут; команды бота обрабатываются на каждом запуске (cron каждые 5 минут), обычно в течение ~10 минут.
- **В конце 2026 у GitHub массово не срабатывают расписания** (`schedule` не создаёт запуски, ручной `workflow_dispatch` работает). Если в Actions нет запусков по расписанию — используйте внешний cron, см. ниже.

---

## Если GitHub не запускает расписание

Симптом: в **Actions** есть только ручные запуски (`workflow_dispatch`), записей `schedule` нет, бот не отвечает на команды.

Обход — внешний бесплатный cron, который дёргает `workflow_dispatch` каждые 5 минут.

### 1. Токен GitHub

1. Открой https://github.com/settings/personal-access-tokens/new
2. **Token name:** `gamewatch-cron`
3. **Expiration:** 90 дней (потом продлить)
4. **Repository access:** Only select repositories → **GameRadar**
5. **Permissions → Repository permissions → Actions: Read and write**
6. **Generate token** и скопируй (`github_pat_...`)

### 2. Задание на cron-job.org

1. Зарегистрируйся на https://cron-job.org (бесплатно).
2. **Create cronjob**:
   - **Title:** `gamewatch`
   - **URL:** `https://api.github.com/repos/terem100/GameRadar/actions/workflows/watch.yml/dispatches`
   - **Request method:** `POST`
   - **Headers:**
     - `Authorization: Bearer github_pat_...`
     - `Accept: application/vnd.github+json`
     - `Content-Type: application/json`
   - **Request body:** `{"ref":"main"}`
   - **Schedule:** every 5 minutes
3. Сохрани и нажми **TEST RUN** — должен быть ответ **204 No Content** (успех).
4. Включи задание.

Дальше каждые 5 минут GitHub запускает workflow: бот забирает команды, отвечает и раз в сутки делает полную проверку (09:00 МСК). Ручной кнопки **Run workflow** больше не нужно.

Токен хранится только на cron-job.org и даёт доступ лишь к Actions одного репозитория. Если не нужен — удали задание и отзови токен.
- Совместимость порта с Dimensity 8300 Ultra бот не определяет — только помечает ⚙️ новости, где упомянут MediaTek/Mali. Проверять всё равно по описанию порта.
- GitHub отключает расписания после 60 дней без активности, но бот сам коммитит состояние `data/`, так что активность есть.

## Идеи для развития

- кнопки «добавить/удалить» под сообщением;
- отдельный источник — патчноуты Steam (`ISteamNews`);
- дайджест раз в неделю;
- проверка цен в других магазинах (IsThereAnyDeal).
