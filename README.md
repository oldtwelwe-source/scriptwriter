# Scriptwriter

Два независимых LLM-пайплайна для генерации длинных YouTube-сценариев. Общий API-транспорт, всё остальное — отдельно.

> Глубокая техническая документация — в [CLAUDE.md](./CLAUDE.md).

---

## Два пайплайна

### 1. `generate_script.py` — мультиканальный writer
Пишет сценарий **с нуля по теме**, без исходника. Каналы лежат в `channels/<name>/` со своими `role.txt`, `info.txt`, `examples/*.txt` и `settings.json`. Один API-вызов на генерацию, до 2 ретраев если сценарий слишком короткий. Запускается через интерактивный `start.py` / `START.bat`.

### 2. `generate_jiang.py` + `jiang_gui.pyw` — rewriter с retention-полировкой
Берёт уже готовый сценарий конкурента, делает уникализацию + расширение ~30% + retention polish + SEO. На выходе — voice-over-ready текст и `seo.txt`. Tkinter GUI (`Jiang.bat`) для основного флоу, CLI с флагами для batch-работы.

---

## Pipeline rewriter'а (3 API-вызова)

```
source script (competitor)
        │
        ▼
┌──────────────────────────────────────┐
│ 1. Rewrite & Expand                  │
│    5 структурных шаблонов:           │  classic / scenarios / pov /
│    выбирается случайный, исключая    │  detective / onion
│    предыдущий (.last_template)       │
│    + retry если <1800 слов           │
├──────────────────────────────────────┤
│ 2. Retention polish                  │
│    open loops, re-hooks каждые       │
│    200–300 слов, pattern interrupts, │
│    callbacks, длина ±5%              │
├──────────────────────────────────────┤
│ 3. SEO (всегда)                      │
│    3 title-варианта по CTR-правилам, │
│    3 thumbnail-промпта,              │
│    300–400 слов description,         │
│    30 хэштегов, 20 тегов             │
└──────────────────────────────────────┘
        │
        ▼
   final.txt + seo.txt + meta.json
```

## Технические особенности

**Шаблонная ротация без повторов.** `pick_template()` читает `jiang/.last_template`, выбирает равномерно из 4 оставшихся, записывает новый выбор обратно. Два подряд запуска никогда не используют один шаблон. Override через `--template <key>`. Выбор логируется в `meta.json` для воспроизводимости.

**CTR-driven title rules — на данных, не на чутье.** Анализ двух vidIQ CSV-экспортов конкурентов показал ~200× разницу в просмотрах между title с вопросом («Why X…» — 499 просмотров) и утверждением («The Real Reason X…» — 116k) на одной и той же теме одного канала с разницей в день. Правила в `prompts/seo.txt` запрещают открывать на `Why/If/How/What/When/Should/Could/Does/Is/Are/Can/Will`, требуют named entity + concrete verb в первых 40 символах, ровно 1 из 3 вариантов с триггером из ротации 15 фраз, остальные на структурной силе (pivot / escalation / specific number).

**Source-title steering.** Когда передан `--source-title`, он трактуется как **proven viral signal**: V1 и V2 обязаны сохранить named entity + направление утверждения конкурента (если конкурент пишет «collapse» — нельзя писать «rises»), различаться только структурой/формулировкой. V3 может пивотнуть на вторичный угол. Не больше 3 подряд скопированных слов. Логика: в нише viral-заголовок конкурента уже закодировал горячую тему — дрейф в сторону теряет именно то, что сработало.

**Cost guard против скрытого биллинга.** В мае KIE начал нестабильно биллить hidden/adaptive-thinking output tokens на Claude 4.x даже при `thinkingFlag: False` и маленьком `max_tokens`. Зафиксированные кейсы: `max_tokens=64`, ответ `OK`, биллинг 1350 output tokens; реальный блок с `max_tokens=2333`, видимых 394 слов, биллинг 15010 output tokens / 23.43 credit. Все три скрипта теперь делают cheap preflight, отказывают с `COST GUARD` если billed output превышает запрошенный `max_tokens`. Опциональный compact mode (`KIE_COMPACT_COST_MODE=1`) и Haiku fallback с лимитом кредитов на вызов как emergency опции.

**Stdlib-only HTTP.** Все запросы через `urllib` — никаких `requests`, `anthropic` SDK. Один общий transport-хелпер для KIE Claude endpoint, `thinkingFlag: False` + `thinkingProcess: False` в каждом запросе.

**Структурная валидация SEO output.** SEO guard 2026-05-04: скрипты явно требуют 7 SEO-секций и валидируют что в ответе все нужные заголовки. Без guard'а KIE иногда возвращал короткий generic SEO с таймстемпами вместо полного формата канала.

## Стек

`Python 3.x` · `urllib` · `tkinter` (GUI) · `KIE Claude Sonnet 4.6` (через `api.kie.ai/claude/v1`) · stdlib-only

## Структура

```
scriptwriter/
├── start.py                    # Лаунчер для generate_script.py
├── generate_script.py          # Мультиканальный writer
├── generate_jiang.py           # Rewriter pipeline
├── jiang_gui.pyw               # Tkinter GUI для rewriter'а
├── seo_only.py                 # Re-run только SEO-пасса
│
├── channels/<name>/
│   ├── role.txt                # Системный промпт канала
│   ├── info.txt                # Контекст / голос
│   ├── examples/*.txt          # Few-shot примеры
│   └── settings.json           # Per-channel параметры
│
└── jiang/
    ├── style.md                # Стиль голоса (hand-distilled из examples/)
    ├── examples/               # Реф-сценарии
    ├── prompts/
    │   ├── rewrite_<key>.txt   # 5 структурных шаблонов
    │   ├── retention.txt       # Retention polish
    │   ├── seo.txt             # SEO + правила title/thumbnail
    │   └── distill.txt         # Регенерация style.md из examples/
    └── titles/competitors.txt  # Анализ паттернов конкурентов
```

## Запуск

```bash
# Multi-channel writer (интерактивно)
START.bat

# Jiang rewriter — GUI
Jiang.bat

# Jiang rewriter — CLI
python generate_jiang.py -i source.txt --source-title "..."
python generate_jiang.py --stdin --only-rewrite
python seo_only.py             # Только SEO на последний final.txt
```

## ENV

| Переменная | Назначение |
|---|---|
| `KIE_API_KEY` | Ключ KIE (обязателен) |
| `KIE_CLAUDE_MODEL` | Override модели (по умолчанию `claude-sonnet-4-6`) |
| `KIE_COMPACT_COST_MODE` | `=1` — emergency compact mode без polish |
| `KIE_ALLOW_CHEAP_HAIKU_FALLBACK` | `=1` — разрешить fallback на Haiku |
| `KIE_HAIKU_FALLBACK_MAX_CREDITS` | Лимит кредитов на Haiku-вызов (default 3) |
