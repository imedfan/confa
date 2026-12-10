# Конфиг оркестратора

Команды запуска агентов через `hc run`; промпт — последний аргумент. Команды Claude заканчиваются на `--`
(разделитель после `--allowedTools`).

## Исполнитель (скилл implement)

```
agy --model gemini-4-neon-xhigh --dangerously-skip-permissions -i
```

Antigravity (`agy`), Gemini 4 Neon, effort xhigh (уровень в id модели).

`-i` (`--prompt-interactive`) — обычный интерфейс агента с первым заданием, как у Claude и Codex. Промпт — сразу после `-i`, последним аргументом. Позиционный промпт `agy` не принимает (exit 2, «Prompts are read only from -p/--print, -i/--prompt-interactive, or stdin»). `-p` не использовать: вывода по ходу работы нет, а `stream-json` — шумный JSON. После работы агент остаётся в диалоге и сам не завершается: окончание — по сигналу `hc send` из скилла, сессию закрывает оркестратор.

- Allowlist команд у `agy` нет (в отличие от Claude `--allowedTools`): запрет `make`, `mvn test`, `git commit`, `git push` держится только на скилле `implement`. Режим `--mode auto` на аккаунте недоступен (предупреждение `agy`, уходит в режим по умолчанию), поэтому `--dangerously-skip-permissions`: shell-команды (`hc run/wait/read/send`, `mvn spotless:apply`) выполняются без подтверждения.
- Тесты — только через верификатор.

Общий прогон (тикет) и финальная сборка (исправления спеки) — `final-build.py` скилла `implement`:

```
hc run --name build-NNN-A --cwd "$PWD" --timeout 900 -- python3 -I "<папка скилла implement>/final-build.py" --attempt A
hc wait build-NNN-A --timeout 900
hc read build-NNN-A --lines 120
```

- `build-NNN-A` — тикет, `build-fix-A` — исправления спеки; A = 1..3.
- Итог — последняя строка: `FINAL-BUILD: OK | FAIL | ENV_ERROR`.

Коммит — `commit-ticket.sh` скилла `implement`, без push:

```
hc run --name commit-NNN --cwd "$PWD" --timeout 120 -- "<папка скилла implement>/commit-ticket.sh" .scratch/tickets/NNN-<slug>.md .scratch/runs/NNN-<slug>.commit.md
hc run --name commit-fix --cwd "$PWD" --timeout 120 -- "<папка скилла implement>/commit-ticket.sh" --fix .scratch/tickets/NNN-<slug>.md .scratch/runs/<spec-slug>.fix.commit.md
hc wait commit-<NNN|fix> --timeout 120
hc read commit-<NNN|fix> --lines 40
```

- Итог: `COMMITTED NNN <хеш>` или `COMMITTED fix <хеш>`.

## Ревьюер (скилл code-review)

```
claude --model claude-opus-5-5 --effort xhigh --permission-mode dontAsk --allowedTools "Read,Grep,Glob,Edit(./.scratch/reviews/**),Write(./.scratch/reviews/**),Bash(git status:*),Bash(git diff:*),Bash(git log:*),Bash(git show:*),Bash(git branch:*),Bash(ls:*),Bash(tail:*),Bash(head:*),Bash(wc:*),Bash(rg:*),Bash(hc send:*)" --
```

Claude Opus 5.5, effort xhigh.

- Под-агенты `review-spec` / `review-standards` — средствами Claude Code, та же модель.
- Запись только в `.scratch/reviews/`; отчёт спеки — `.scratch/reviews/<spec-slug>.md`.
- Сигнал — `hc send`, одна строка без переводов строк, `$`, `#` и подстановок.

## Верификатор (скилл verify-summary)

```
claude --model haiku --effort medium --permission-mode dontAsk --settings '{"env":{"BASH_DEFAULT_TIMEOUT_MS":"600000","BASH_MAX_TIMEOUT_MS":"600000"}}' --allowedTools "Read,Bash(make test-one *),Bash(set -o pipefail),Bash(tail -c *)" --
```

- Команда — `make test-one T=<список>`, ровно один раз; список — изменённые и новые тестовые классы от исполнителя.
- Скилл запускает её составной командой `set -o pipefail; make test-one … 2>&1 | tail -c 25000`. В режиме dontAsk разрешение нужно каждой её части, поэтому в allowlist есть `Bash(set -o pipefail)` и `Bash(tail -c *)`; без них Bash отклоняется и верификатор отвечает `ENV_ERROR`.
- `make build` не запускает.
- Ответ — `VERIFY: OK | FAIL | ENV_ERROR`; итог — последняя такая строка.
- Вывод в файлы не сохраняет; файл `tool-results` читать можно.

Запускает только исполнитель:

```
hc run --name verify-NNN-R-K --cwd "$PWD" --timeout 900 -- <команда верификатора> "Используй скилл verify-summary. Тесты: A,B#method"
hc wait verify-NNN-R-K --timeout 900
hc read verify-NNN-R-K --lines 80
```

- Исправления спеки: `verify-fix-R-K`.
- Не запустился, другая модель или нет строки `VERIFY:` за 15 минут — исполнитель `BLOCKED`, причина `verify: …`.

## Оркестратор (скилл play-orchestra)

Запуск: `/play-orchestra .scratch/specs/<spec-slug>.md`. Журнал: `.scratch/runs/<spec-slug>.md`.

| Сессия | Что |
|---|---|
| `awake-<spec-slug>` | `caffeinate -i` |
| `impl-NNN`, `impl-NNN-retry` | исполнитель тикета |
| `verify-NNN-1-K` | узкий прогон тикета |
| `build-NNN-A` | общий прогон тикета |
| `commit-NNN` | коммит тикета |
| `rev-<spec-slug>` | ревьюер спеки |
| `impl-<spec-slug>-fix` | исполнитель исправлений |
| `verify-fix-1-K` | узкий прогон исправлений |
| `build-fix-A` | финальная сборка |
| `commit-fix` | коммит исправлений |

## Песочница Codex

Для агентов, запущенных в Codex (сейчас по ролям не используется, оставлено на случай возврата).

- До запуска агентов: `hc ls --json` и `docker info --format '{{.ServerVersion}}'`. При `Operation not permitted` или `permission denied` — повтор только проверки через `exec_command` с `sandbox_permissions="require_escalated"` и конкретным обоснованием. Docker недоступен и вне песочницы — ошибка окружения.
- `hc run`, `ls`, `wait`, `read`, `send`, `kill`, `rm` — с расширенным доступом после подтверждённого отказа песочницы. `hc run` агента — вне песочницы Codex.
- Узкие Maven/Make тесты с Testcontainers или записью в `~/.m2` — с запросом расширенного доступа при отказе песочницы. Maven repository не менять, тесты и проверки не отключать.
- Верификатор — через демон `hc` вне песочницы родителя; `make test-one` — одна команда, один запуск; preflight до верификатора.
- Расширенный доступ отклонён — остановить зависимый шаг, передать точную причину.
