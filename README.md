# ParcelTrack · лабораторная работа №2

Ершов Иван, ТИДИ25. Индивидуальная работа. Сравнение PostgreSQL и SQLite на запросах Q1-Q4.

## Запуск

Нужны Python 3.11+, SQLite 3.37+ в модуле `sqlite3` и локальный PostgreSQL. Используйте отдельную БД `parceltrack`. Пользователь PostgreSQL должен иметь право создавать в ней схемы. Скрипт создаёт схему с уникальным именем и удаляет её по завершении.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
createdb parceltrack
export PGDATABASE=parceltrack
python benchmark.py --disk 'SSD NVMe' --out work/base
python report.py --results work/base --out work/base-report
```

`createdb` рассчитан на работающий локальный PostgreSQL с уже настроенной аутентификацией. При подключении через TCP задайте `PGHOST=127.0.0.1`, а при необходимости `PGPORT`, `PGUSER` и путь к файлу паролей `PGPASSFILE`. В Windows PowerShell активируйте среду через `.venv\Scripts\Activate.ps1` и задавайте переменные через `$env:PGDATABASE = 'parceltrack'`. Соединение выполняется по сокету Unix или через loopback.

Полный прогон с дополнительным объёмом. Команда `report.py` создаёт PDF и автономный HTML с графиками и раскрываемыми планами. Отчёт можно пересобрать отдельно от бенчмарка.

```bash
python benchmark.py --include-million --disk 'SSD NVMe' --out work/full
python report.py --results work/full --out work/full-report
python -m unittest discover -s tests -v
```

`--out` у бенчмарка указывает на новую папку. `--workspace` задаёт папку на локальном диске для временных CSV и файла SQLite. В отчёт записывается значение `--disk`. Для запуска в виртуальной среде передайте ОС и RAM компьютера через `--host`.

Проверить генератор отдельно можно так:

```bash
python generate.py --events 10000 --seed 42 --out work/example-data
```

## Что измеряется

- Генератор записывает один комплект CSV на объём. PostgreSQL читает его через `COPY`, SQLite через `executemany`. Ограничения PK, FK и `NOT NULL` действуют при загрузке. В SQLite включён `PRAGMA foreign_keys=ON`.
- Сценарий A использует только PK, сценарий B добавляет два индекса из `sql/indexes.sql`. Данные и запросы остаются теми же. `ANALYZE` выполняется после загрузки и после добавления индексов. В PostgreSQL первый `ANALYZE` выполняется вместе с `VACUUM`, чтобы индексное чтение проходило при одинаковом состоянии видимости строк на всех объёмах. Для экспериментальных таблиц отключён autovacuum. Создание индексов измеряется отдельно от `SELECT`.
- На каждую комбинацию приходятся два прогрева и семь замеров в мс. Отсчёт идёт от `execute()` до `fetchall()`. Времена всех семи запусков присутствуют в CSV. Планы снимаются отдельно после всех замеров соответствующего сценария.
- Каждый измеренный результат сверяется построчно после приведения меток времени UTC к одному формату. Только Q2 сортируется в Python, поскольку для него порядок строк не задан. Нормализация и сравнение выполняются после остановки таймера.

| Запрос | Ход запроса и назначение индексов |
| --- | --- |
| Q1 | История посылки №1 по `id`. Индекс на событиях находит диапазон по `parcel_id`. Выдачу нужно отсортировать по `id`. |
| Q2 | Все доставленные посылки. Доля `delivered` равна 82%, поэтому для этой широкой выборки используется просмотр таблицы. |
| Q3 | Последние 10 событий посылки №1. В индексе внутри `parcel_id` строки идут по `event_time DESC, id DESC`, поэтому можно остановиться после десяти строк. |
| Q4 | `JOIN` со складами и `GROUP BY`. Индекс `(warehouse_id, parcel_id)` содержит оба поля событий, нужные для запроса. Все события всё равно участвуют в подсчёте. |

## Материалы

| Файл | Содержимое |
| --- | --- |
| [`results/raw.csv`](results/raw.csv) | 224 базовых и 112 дополнительных замеров |
| [`results/summary.csv`](results/summary.csv) | Медиана, минимум, максимум, число строк и SHA-256 результата |
| [`results/index_creation.csv`](results/index_creation.csv) | Общее время создания двух индексов для каждой пары СУБД и объёма |
| [`results/plans/`](results/plans/) | `EXPLAIN (ANALYZE, BUFFERS)` и `EXPLAIN QUERY PLAN` для Q1-Q4 |
| [`results/metadata.json`](results/metadata.json) | Seed, размеры и состав данных, хэши CSV, версии и настройки |
| [`report.pdf`](report.pdf), [`report.html`](report.html) | Отчёт для сдачи и автономный отчёт, собранный из результатов |

Замеры проведены в Ubuntu 24.04 под WSL2 на Windows 11 Home. Процессор Intel Core Ultra 7 155H, 32 ГиБ RAM на компьютере и около 15,4 ГиБ в WSL2. Данные обеих СУБД находились в ext4 WSL2 на одном NVMe SSD. Версии с прогона: PostgreSQL 16.15, SQLite 3.45.1, Python 3.12.3. PostgreSQL подключался по сокету Unix, JIT и параллельные планы были выключены. Для SQLite использовался файловый режим, автоматические индексы и кэш подготовленных операторов отключены. Полные значения сохранены в `results/metadata.json`.
