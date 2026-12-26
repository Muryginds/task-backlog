# task-backlog

Навык Hermes: очередь задач проекта в самом Git-репозитории. Карточки `docs/backlog/cards/<ID>.md` заводятся сразу с критериями приёмки, самопроверками и проверками оператором; работа идёт в ветке `feat/<ID>-<slug>` и через PR; `scripts/taskflow.py` (только stdlib, Python ≥ 3.8, Linux и macOS) меняет статусы командами переходов, проверяет карточки и рисует доску. Подходит любому проекту с Git. Проект со своей очередью (`docs/ROADMAP.md`, `docs/PROCESS.md`, Issues) навык не заменяет.

## Установка

```bash
git clone https://github.com/Muryginds/task-backlog.git <каталог навыков>/productivity/task-backlog
```

Правила процесса — в `SKILL.md`; их копия для проекта попадает в `docs/backlog/README.md` командой `init`. Что изменилось — в `CHANGELOG.md`.

## Использование

Подробная инструкция для владельца проекта — подключение, заведение, приёмка, типовые ошибки, пример карточки — в `USAGE.md`. Кратко:

```bash
TF="python3 <каталог навыков>/productivity/task-backlog/scripts/taskflow.py"
cd <проект>
$TF init --vendor --hooks                   # docs/backlog/ (README с правилами и доской, _TEMPLATE.md), копия скрипта, pre-commit
$TF new --title 'Экспорт списка в CSV' --type feature --priority P2 --files src/export.py,tests/test_export.py
# заполнить разделы карточки → закоммитить на основной ветке → ветка feat/T-01-<slug>
$TF take T-01                               # свободна → в работе (owner и branch из git)
$TF review T-01 --pr https://github.com/<owner>/<repo>/pull/1
$TF close T-01                              # после «принято» по всем проверкам оператором
$TF validate                                # зелёный перед каждым коммитом с карточками (хук делает сам)
$TF next                                    # СВОБОДНА СЕЙЧАС / ВЗЯТО / ЗАБЛОКИРОВАНО
$TF board                                   # перезаписать доску в docs/backlog/README.md
```

Корень проекта находится сам (текущий каталог → Git-корень); `--root <путь>` — иначе. Проект может переписать под себя `docs/backlog/cards/_TEMPLATE.md` (плейсхолдеры `{{…}}` сохранить) и правила в README (маркеры `taskflow:board-*` сохранить). Копия скрипта в `docs/backlog/taskflow.py` позволяет хуку и CI работать без навыка.

## Разработка

```bash
python3 -m unittest discover -s scripts -p 'test_*.py'    # все тесты зелёные
```

## Лицензия

MIT.
