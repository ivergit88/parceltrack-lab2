# ParcelTrack. Лабораторная работа №2

Ершов Иван, ТИДИ25. PostgreSQL и SQLite на запросах Q1-Q4.

## Запуск

Нужны Python 3.11+, SQLite 3.37+ в модуле `sqlite3` и локальный PostgreSQL. Создайте БД `parceltrack` от имени пользователя PostgreSQL, который будет запускать замеры. Скрипт создаёт свою схему в этой БД и удаляет её после прогона.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
createdb parceltrack
export PGDATABASE=parceltrack
python benchmark.py --disk 'SSD NVMe' --out work/base
python report.py --results work/base --out work/base-report
```

Для подключения по TCP задайте `PGHOST=127.0.0.1`. Порт, пользователя и файл паролей можно указать через `PGPORT`, `PGUSER` и `PGPASSFILE`. В PowerShell среда запускается командой `.venv\Scripts\Activate.ps1`, переменные задаются в форме `$env:PGDATABASE = 'parceltrack'`.

Прогон с миллионом событий и сборка обоих отчётов:

```bash
python benchmark.py --include-million --disk 'SSD NVMe' --out work/full
python report.py --results work/full --out work/full-report
python -m unittest discover -s tests -v
```

Для замеров укажите новую папку в `--out`. `--workspace` задаёт место для CSV и файла SQLite на локальном диске. В `--disk` укажите тип диска, в `--host` при необходимости укажите ОС и RAM компьютера.

Проверить генератор отдельно можно так:

```bash
python generate.py --events 10000 --seed 42 --out work/example-data
```

## Как проведены замеры

На каждый объём создан один комплект CSV. PostgreSQL загружает его через `COPY`, SQLite через `executemany` с `PRAGMA foreign_keys=ON`.

В A есть только индексы первичных ключей. В B добавлены два индекса из `sql/indexes.sql`. Статистика обновляется после загрузки и индексации. В PostgreSQL перед A выполнен `VACUUM (ANALYZE)`. Autovacuum экспериментальных таблиц отключён на весь прогон.

На комбинацию приходятся два прогрева и семь замеров от `execute()` до `fetchall()`. Планы, сверка строк и время создания индексов записаны отдельно от замеров запросов.

| Запрос | Индексация |
| --- | --- |
| Q1 | Индекс находит события по `parcel_id`. Затем они сортируются по `id`. |
| Q2 | Запрос возвращает 82% посылок. Обе СУБД читают таблицу целиком. |
| Q3 | При упорядоченном чтении индекса достаточно взять первые десять строк. Такой план выбрала SQLite на всех объёмах и PostgreSQL на миллионе событий. |
| Q4 | Индекс `(warehouse_id, parcel_id)` содержит оба поля событий для соединения и подсчёта уникальных посылок. |

## Материалы

| Файл | Содержимое |
| --- | --- |
| [`results/raw.csv`](results/raw.csv) | 224 базовых и 112 дополнительных замеров |
| [`results/summary.csv`](results/summary.csv) | Медиана, минимум, максимум, число строк и SHA-256 результата |
| [`results/index_creation.csv`](results/index_creation.csv) | Общее время создания двух индексов для каждой пары СУБД и объёма |
| [`results/plans/`](results/plans/) | `EXPLAIN (ANALYZE, BUFFERS)` и `EXPLAIN QUERY PLAN` для Q1-Q4 |
| [`results/metadata.json`](results/metadata.json) | Seed, размеры и состав данных, хэши CSV, версии и настройки |
| [`report.pdf`](report.pdf), [`report.html`](report.html) | Отчёты. В HTML можно раскрыть планы по каждому объёму и сценарию. |

## Окружение

Ubuntu 24.04 под WSL2 на Windows 11 Home. Intel Core Ultra 7 155H, 32 ГиБ RAM на компьютере и 15,4 ГиБ в WSL2. Обе базы на одном NVMe SSD в ext4. PostgreSQL 16.15, SQLite 3.45.1, Python 3.12.3. PostgreSQL подключён по сокету Unix. Настройки обеих СУБД в `results/metadata.json`.
