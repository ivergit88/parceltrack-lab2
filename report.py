"""Build PDF and offline HTML reports from a completed benchmark run."""

import argparse
import base64
import csv
import io
import json
import os
import re
from html import escape
from pathlib import Path
from urllib.parse import quote

import matplotlib

matplotlib.use('Agg')
from matplotlib import pyplot as plt
from matplotlib.ticker import FuncFormatter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

ENGINES = ('PostgreSQL', 'SQLite')
QUERIES = ('Q1', 'Q2', 'Q3', 'Q4')
TITLES = {
    'Q1': 'История посылки', 'Q2': 'Доставленные посылки',
    'Q3': 'Последние 10 событий', 'Q4': 'Статистика складов',
}
AUTHOR = 'Ершов Иван, ТИДИ25'
TITLE = 'PostgreSQL и SQLite в ParcelTrack'
INK, MUTED, PAPER, RULE = '#14323c', '#46626c', '#edf5f5', '#c2d7da'
BLUE, RED, PURPLE = '#1b6585', '#a5422b', '#6a478d'


def count(n):
    return format(int(n), ',').replace(',', ' ')


def ms(value):
    return f'{value:.3f}' if value < 100 else f'{value:.2f}'


def factor(value):
    return f'{value:.2f}×'


def read_csv(path):
    with path.open(encoding='utf-8', newline='') as stream:
        return list(csv.DictReader(stream))


class Results:
    def __init__(self, directory):
        self.metadata = json.loads((directory / 'metadata.json').read_text(encoding='utf-8'))
        self.volumes = sorted(data['counts']['tracking_events'] for data in self.metadata['datasets'])
        self.summary = {(int(r['events']), r['engine'], r['scenario'], r['query']): r
                        for r in read_csv(directory / 'summary.csv')}
        self.index_ms = {(int(r['events']), r['engine']): float(r['create_ms'])
                         for r in read_csv(directory / 'index_creation.csv')}
        self.plans = {}
        for n in self.volumes:
            for engine in ENGINES:
                for scenario in ('A', 'B'):
                    path = directory / 'plans' / f'{n}_{engine.lower()}_{scenario}.txt'
                    sections = re.split(r'^\[(Q[1-4])\]\s*\n', path.read_text(encoding='utf-8'), flags=re.M)
                    for query, plan in zip(sections[1::2], sections[2::2]):
                        self.plans[n, engine, scenario, query] = plan.strip()

    def median(self, n, engine, scenario, query):
        return float(self.summary[n, engine, scenario, query]['median_ms'])

    def speedup(self, n, engine, query):
        return self.median(n, engine, 'A', query) / self.median(n, engine, 'B', query)

    def growth(self, before, after, engine, scenario, query):
        return self.median(after, engine, scenario, query) / self.median(before, engine, scenario, query)

    def measured_runs(self, volumes):
        return sum(key[0] in volumes for key in self.summary) * self.metadata['runs']


def input_table(data):
    rows = [('Набор', 'Клиенты', 'Склады', 'Посылки', 'События', 'Доставлено')]
    names = ('Малый', 'Большой', 'Дополнительный')
    for name, dataset in zip(names, data.metadata['datasets']):
        c = dataset['counts']
        rows.append((name, count(c['customers']), count(c['warehouses']), count(c['parcels']),
                     count(c['tracking_events']), f"{100 * dataset['delivered_share']:.0f}%"))
    return rows


def comparison_table(data):
    rows = [('События', 'СУБД', 'SQL', 'A, мс', 'B, мс', 'A / B')]
    for n in data.volumes:
        for engine in ENGINES:
            for query in QUERIES:
                rows.append((count(n), engine, query, ms(data.median(n, engine, 'A', query)),
                             ms(data.median(n, engine, 'B', query)), factor(data.speedup(n, engine, query))))
    return rows


def growth_table(data):
    transitions = list(zip(data.volumes, data.volumes[1:]))
    labels = [f'{count(b)} / {count(a)}' for a, b in transitions]
    rows = [('SQL', 'СУБД', *(f'{state} | {label}' for label in labels for state in ('A', 'B')))]
    for query in QUERIES:
        for engine in ENGINES:
            cells = [factor(data.growth(a, b, engine, state, query)) for a, b in transitions for state in ('A', 'B')]
            rows.append((query, engine, *cells))
    return rows


def index_table(data):
    rows = [('События', 'PostgreSQL, мс', 'SQLite, мс', 'Рост PG', 'Рост SQLite')]
    previous = None
    for n in data.volumes:
        timings = tuple(data.index_ms[n, engine] for engine in ENGINES)
        growth = tuple(factor(current / old) for current, old in zip(timings, previous)) if previous else ('-', '-')
        rows.append((count(n), *(ms(value) for value in timings), *growth))
        previous = timings
    return rows


def save_plot(fig):
    stream = io.BytesIO()
    fig.savefig(stream, format='png', dpi=165, facecolor='white')
    plt.close(fig)
    return stream.getvalue()


def chart_times(data):
    fig, axes = plt.subplots(1, len(data.volumes), figsize=(10.1, 3.15), sharey=True, layout='constrained')
    styles = {('PostgreSQL', 'A'): (BLUE, 'o', '--'), ('PostgreSQL', 'B'): (BLUE, 'o', '-'),
              ('SQLite', 'A'): (RED, 's', '--'), ('SQLite', 'B'): (RED, 's', '-')}
    for ax, n in zip(axes, data.volumes):
        for (engine, state), (color, marker, line) in styles.items():
            ax.plot(QUERIES, [data.median(n, engine, state, q) for q in QUERIES],
                    label=f'{engine} {state}', color=color, marker=marker, linestyle=line,
                    markerfacecolor='white' if state == 'A' else color, linewidth=1.45, markersize=4.8)
        ax.set_title(f'{count(n)} событий', color=INK, fontsize=11)
        ax.set_yscale('log')
        ax.yaxis.set_major_formatter(FuncFormatter(lambda value, _: f'{value:g}'))
        ax.grid(axis='y', color=RULE, linewidth=0.6)
        ax.set_axisbelow(True)
    axes[0].set_ylabel('Медиана, мс (лог. шкала)')
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc='outside lower center', ncol=4, frameon=False, fontsize=9)
    return save_plot(fig)


def chart_indexes(data):
    fig, axes = plt.subplots(1, 2, figsize=(10.1, 3.1), sharey=True, layout='constrained')
    marks = ((BLUE, 'o', -0.15), (RED, 's', 0), (PURPLE, '^', 0.15))
    for ax, engine in zip(axes, ENGINES):
        for (color, marker, offset), n in zip(marks, data.volumes):
            ax.scatter([i + offset for i in range(4)], [data.speedup(n, engine, q) for q in QUERIES],
                       color=color, marker=marker, label=f'{count(n)} событий', s=35, zorder=4)
        ax.axhline(1, color=MUTED, linewidth=1, linestyle='--')
        ax.set_xticks(range(4), QUERIES)
        ax.set_title(engine, color=INK, fontsize=11)
        ax.set_yscale('log')
        ax.yaxis.set_major_formatter(FuncFormatter(lambda value, _: f'{value:g}'))
        ax.grid(axis='y', color=RULE, linewidth=0.6)
        ax.set_axisbelow(True)
    axes[0].set_ylabel('Медиана A / B (лог. шкала)')
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc='outside lower center', ncol=3, frameon=False, fontsize=9)
    return save_plot(fig)


def access(plan, engine):
    if engine == 'PostgreSQL':
        pieces = ('GroupAggregate', 'Hash Join', 'Merge Join', 'Bitmap Heap Scan', 'Bitmap Index Scan',
                  'Index Only Scan', 'Index Scan using events_parcel_recent_idx', 'Seq Scan', 'Sort', 'Limit')
        found = [node for node in pieces if re.search(r'^\s*(?:->\s+)?' + node + ' ', plan, re.M)]
        return ', '.join(node.replace(' using events_parcel_recent_idx', '') for node in found)
    return ', '.join(line.partition(' (')[0].replace('events_parcel_recent_idx', 'индекса посылок')
                     .replace('events_warehouse_parcel_idx', 'индекса складов')
                     .replace('count(DISTINCT)', 'DISTINCT').replace('USE TEMP B-TREE FOR ', 'B-tree для ')
                     for line in plan.splitlines())


def plan_table(data, queries):
    n = 100_000
    rows = [('SQL', 'СУБД', 'План A', 'План B')]
    for query in queries:
        for engine in ENGINES:
            rows.append((query, engine, *(access(data.plans[n, engine, state, query], engine) for state in ('A', 'B'))))
    return rows


def environment_text(data):
    m = data.metadata
    env, pg, sq = m['environment'], m['engines']['PostgreSQL'], m['engines']['SQLite']
    host = f" Хост {env['host']}." if env['host'] else ''
    ram = f" Доступная RAM {env['ram_gib']:.2f} ГиБ." if 'ram_gib' in env else ''
    return [
        f"{env['os']}.{host} CPU {env['cpu']}.{ram} Диск {env['disk']}. Python {env['python']}.",
        f"PostgreSQL {pg['version']}, {pg['driver']}, {pg['connection']}. shared_buffers={pg['shared_buffers']}, "
        f"work_mem={pg['work_mem']}, JIT={pg['jit']}, параллельные планы и автоподготовка выключены. "
        f"SQLite {sq['version']}, страница {sq['page_size']} байт, журнал {sq['journal_mode']}, "
        f"foreign_keys={sq['foreign_keys']}, automatic_index={sq['automatic_index']}, "
        f"кэш операторов выключен. Полные настройки во входном metadata.json.",
    ]


def methods(data):
    m = data.metadata
    n = data.volumes[-1]
    total, base = data.measured_runs(data.volumes), data.measured_runs((10_000, 100_000))
    extension = f' Дополнительный объём дал ещё {total - base} замеров.' if total > base else ''
    return [
        'По одному CSV-набору на объём загружено в PostgreSQL и файловую SQLite. Схемы используют PK, FK, '
        'NOT NULL и проверку веса и статуса. Время хранится в UTC до секунды.',
        f"Seed {m['seed']}. Частые склады и посылки получают больше событий. Посылка №{m['datasets'][0]['parcel_id']} "
        f"имеет {m['datasets'][0]['cases_for_parcel']} события в каждом наборе. Она используется в Q1 и Q3, "
        'включая случаи равного времени событий.',
        'A содержит только PK. В B добавлены индексы событий по посылке и по складу. После загрузки и '
        'создания индексов выполнен ANALYZE. PostgreSQL один раз перед A выполняет VACUUM. '
        'Фоновый autovacuum для экспериментальных таблиц выключен. Соединения открыты заранее.',
        f"На комбинацию приходятся {m['warmups']} прогрева и {m['runs']} измерений от execute() до fetchall() "
        f'по perf_counter(). База эксперимента содержит 32 комбинации и {base} замера.{extension} '
        'Нормализация UTC, сортировка Q2, проверка строк и EXPLAIN вынесены за пределы таймера.',
        f'В каждом объёме результаты совпали построчно в четырёх сочетаниях СУБД и индексации. '
        f'На {count(n)} событий Q1, Q2, Q3 и Q4 вернули соответственно '
        + ', '.join(count(data.summary[n, 'PostgreSQL', 'A', q]['rows']) for q in QUERIES) + ' строк.',
    ]


def analysis(data):
    big, latest = 100_000, data.volumes[-1]
    pg_q3 = data.plans[big, 'PostgreSQL', 'B', 'Q3']
    sq_q1_a = data.plans[big, 'SQLite', 'A', 'Q1']
    pg_q4_b = data.plans[latest, 'PostgreSQL', 'B', 'Q4']
    heap = re.search(r'Heap Fetches:\s+(\d+)', pg_q4_b)
    spill = re.search(r'\bDisk: (\d+)kB', data.plans[big, 'PostgreSQL', 'A', 'Q4'])

    def on_large(query):
        return ('На 100 000 событий медиана A / B составила '
                f"{factor(data.speedup(big, 'PostgreSQL', query))} в PostgreSQL и "
                f"{factor(data.speedup(big, 'SQLite', query))} в SQLite.")

    q1_order = ('В SQLite по PK строка физически адресуется через rowid. В A сканирование уже даёт порядок id. '
                if 'ORDER BY' not in sq_q1_a else 'В A план SQLite явно сортирует результат. ')
    q3_order = ('В PostgreSQL план B на 100 000 событий использует bitmap-поиск и отдельно сортирует кандидатов. '
                'Bitmap группирует обращения к страницам, поэтому порядок ключей индекса не сохраняется. '
                if 'Bitmap' in pg_q3 else
                'В PostgreSQL план B на 100 000 событий использует упорядоченный индексный доступ под LIMIT. ')
    q3_extra = ''
    if latest > big and 'Index Scan using events_parcel_recent_idx' in data.plans[latest, 'PostgreSQL', 'B', 'Q3']:
        q3_extra = ' На миллионе событий PostgreSQL выбрал Index Scan под LIMIT и убрал Sort.'
    q4_extra = ''
    if heap and int(heap[1]) == 0:
        q4_extra = f' На объёме {count(latest)} PostgreSQL прочитал данные событий из индекса (Heap Fetches = 0).'
    elif heap:
        q4_extra = (f' На объёме {count(latest)} у Index Only Scan в PostgreSQL было {count(heap[1])} Heap Fetches. '
                    'Некоторые страницы требовали проверки видимости в таблице. '
                    'Это увеличивает цену индексного прохода.')
    sqlite_q4_a = data.plans[latest, 'SQLite', 'A', 'Q4']
    if latest > big and sqlite_q4_a.startswith('SCAN w\nSCAN e'):
        q4_extra += (' На этом объёме SQLite в A сначала обходит склады и для каждого сканирует таблицу событий. '
                     'В B диапазон событий склада читается из индекса.')
    spill_text = f' Сортировка использовала диск ({count(spill[1])} КиБ).' if spill else ''
    return {
        'Q1': [
            'Запрос возвращает всю историю посылки по id. Без индекса оба движка просматривают таблицу событий. '
            + q1_order + 'В B индекс быстро находит совпадения по parcel_id, а вывод сортируется по id. '
            'Внутри ключа посылки индекс отсортирован сначала по времени события.',
            on_large('Q1'),
        ],
        'Q2': [
            'Индекс по status не добавлен. Условие выбирает 82% таблицы, и запрос возвращает четыре поля для '
            'каждой доставленной посылки. Просмотр таблицы позволяет прочитать строки последовательно. '
            'Оба движка сохранили сканирование parcels в A и B.',
            on_large('Q2') + ' План и индексы таблицы parcels совпадают, поэтому разница замеров Q2 не показывает эффект индекса.',
        ],
        'Q3': [
            'В A движки читают события, фильтруют их и сортируют по времени и id перед LIMIT 10. '
            'В SQLite индекс B отдаёт строки в нужном порядке, поэтому поиск останавливается после десяти строк. '
            + q3_order.rstrip() + q3_extra,
            on_large('Q3'),
        ],
        'Q4': [
            'Для каждого склада JOIN даёт строки событий, а GROUP BY считает все события и уникальные посылки. '
            'На 100 000 событий PostgreSQL в A использует Hash Join, сортировку и GroupAggregate.' + spill_text +
            ' В B порядок индекса (warehouse_id, parcel_id) подходит для Merge Join и GroupAggregate.',
            'SQLite в A обходит события и ищет склады по PK. В B движок проходит склады и берёт события из '
            'покрывающего индекса. Временные деревья для DISTINCT и ORDER BY сохраняются. ' + on_large('Q4'),
            'Агрегация в обоих сценариях обрабатывает весь объём.' + q4_extra,
        ],
    }


def conclusions(data):
    first, big = data.volumes[:2]
    last = data.volumes[-1]
    pg, sq = ENGINES
    return [
        f'При росте с {count(first)} до {count(big)} событий медиана Q1 без индексов выросла '
        f"в {data.growth(first, big, pg, 'A', 'Q1'):.2f} раза в PostgreSQL и "
        f"в {data.growth(first, big, sq, 'A', 'Q1'):.2f} раза в SQLite. "
        'Индексный поиск Q1 и Q3 возвращает фиксированные 32 и 10 строк, поэтому его время растёт слабее.',
        f"Q2 на максимальном объёме возвращает {count(data.summary[last, pg, 'A', 'Q2']['rows'])} строк. "
        'При росте числа посылок увеличивается и объём клиентской выборки. Работа Q4 зависит от числа событий. '
        f'На {count(last)} событий выигрыш Q4 составил {factor(data.speedup(last, pg, "Q4"))} в PostgreSQL '
        f'и {factor(data.speedup(last, sq, "Q4"))} в SQLite. В сценарии B медиана Q4 составила '
        f'{ms(data.median(last, pg, "B", "Q4"))} мс в PostgreSQL и '
        f'{ms(data.median(last, sq, "B", "Q4"))} мс в SQLite.',
        f'На {count(last)} событий создание обоих индексов заняло {ms(data.index_ms[last, pg])} мс в PostgreSQL '
        f'и {ms(data.index_ms[last, sq])} мс в SQLite. В замер входят создание двух индексов и коммит. '
        'ANALYZE выполняется отдельно. Индексы требуют места и обновляются при записи.',
        'Результаты относятся к одному локальному клиенту, синтетическим данным и прогретым запросам. '
        'Движки тестировались последовательно, A перед B. Кэш принудительно не очищался. '
        'События тестовой посылки расположены рядом в исходном наборе. На замеры влияют драйверы, '
        'состояние кэша и фоновые процессы. Конкурентные операции и стоимость обновлений не измерялись.',
    ]


def pdf_report(data, charts, path):
    fonts = Path(matplotlib.get_data_path()) / 'fonts' / 'ttf'
    pdfmetrics.registerFont(TTFont('Body', str(fonts / 'DejaVuSans.ttf')))
    pdfmetrics.registerFont(TTFont('Bold', str(fonts / 'DejaVuSans-Bold.ttf')))
    styles = {
        'title': ParagraphStyle('Title', fontName='Bold', fontSize=30, leading=36, textColor=INK, spaceAfter=14),
        'heading': ParagraphStyle('Heading', fontName='Bold', fontSize=19, leading=23, textColor=INK, spaceAfter=13),
        'section': ParagraphStyle('Section', fontName='Bold', fontSize=12, leading=17, textColor=BLUE,
                                  spaceBefore=13, spaceAfter=6, keepWithNext=True),
        'body': ParagraphStyle('Body', fontName='Body', fontSize=10.3, leading=15.8, textColor=INK, spaceAfter=8),
        'note': ParagraphStyle('Note', fontName='Body', fontSize=9, leading=13.5, textColor=MUTED, spaceAfter=8),
        'cell': ParagraphStyle('Cell', fontName='Body', fontSize=8.1, leading=11, textColor=INK),
        'column': ParagraphStyle('Column', fontName='Bold', fontSize=8.1, leading=11, textColor='white'),
    }
    doc = SimpleDocTemplate(str(path), pagesize=A4, leftMargin=45, rightMargin=45, topMargin=65,
                            bottomMargin=53, title=TITLE, author=AUTHOR)
    story = []

    def paragraph(text, style='body'):
        story.append(Paragraph(escape(text), styles[style]))

    def table(rows, proportions, compact=False):
        cells = [[Paragraph(escape(str(value)), styles['column' if i == 0 else 'cell']) for value in row]
                 for i, row in enumerate(rows)]
        widths = [(doc.width - 12) * p / sum(proportions) for p in proportions]
        grid = Table(cells, colWidths=widths, repeatRows=1, hAlign='LEFT')
        grid.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor(INK)),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), (colors.white, colors.HexColor(PAPER))),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('TOPPADDING', (0, 0), (-1, -1), 3 if compact else 6),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 3 if compact else 6),
            ('LINEBELOW', (0, -1), (-1, -1), 0.65, colors.HexColor(RULE)),
        ]))
        story.extend((grid, Spacer(1, 12)))

    def chart(content, width, ratio):
        story.extend((Image(io.BytesIO(content), width=width, height=width * ratio), Spacer(1, 6)))

    def footer(canvas, document):
        canvas.setStrokeColor(colors.HexColor(RULE))
        canvas.setLineWidth(0.55)
        canvas.line(45, A4[1] - 49, A4[0] - 45, A4[1] - 49)
        canvas.line(45, 41, A4[0] - 45, 41)
        canvas.setFont('Bold', 8)
        canvas.setFillColor(colors.HexColor(BLUE))
        canvas.drawString(45, A4[1] - 38, 'PARCELTRACK  /  БАЗЫ ДАННЫХ')
        canvas.setFont('Body', 8)
        canvas.setFillColor(colors.HexColor(MUTED))
        canvas.drawString(45, 28, 'Лабораторная работа №2')
        canvas.drawRightString(A4[0] - 45, 28, str(document.page))

    paragraph(TITLE, 'title')
    paragraph(f'{AUTHOR}. Индивидуальная работа.', 'note')
    paragraph('Проверялось, как объём данных и индексы влияют на четыре типичных запроса сервиса отслеживания посылок.')
    paragraph('Данные и методика', 'section')
    table(input_table(data), (1.5, 1, .85, 1, 1, 1.1), compact=True)
    for item in methods(data):
        paragraph(item)
    paragraph('Окружение', 'section')
    for item in environment_text(data):
        paragraph(item, 'note')
    story.append(PageBreak())

    paragraph('Сводка замеров', 'heading')
    paragraph('A использует PK, B также использует два дополнительных индекса. A / B больше 1 означает ускорение. '
              'В таблице указано клиентское время с получением всех строк.')
    table(comparison_table(data), (1.15, 1.4, .65, 1, 1, .9), compact=True)
    paragraph('Медиана рассчитана по семи запускам. Исходные времена находятся в results/raw.csv. '
              'Минимум, максимум и контрольные суммы результатов находятся в results/summary.csv.', 'note')
    story.append(PageBreak())

    paragraph('Сравнение на графиках', 'heading')
    paragraph('Время по движкам', 'section')
    chart(charts[0], 492, 3.15 / 10.1)
    paragraph('Точки показывают медианы. Вертикальная ось логарифмическая. '
              'Пунктир соответствует сценарию A, сплошная линия сценарию B.', 'note')
    paragraph('Влияние индексов', 'section')
    chart(charts[1], 492, 3.1 / 10.1)
    paragraph('Для каждого объёма показано отношение A / B. Пунктир при 1× показывает уровень равенства. '
              'Вертикальная ось логарифмическая.', 'note')
    story.append(PageBreak())

    findings = analysis(data)
    for title, queries in (('Поиск событий посылки', ('Q1', 'Q3')), ('Широкая выборка и агрегация', ('Q2', 'Q4'))):
        paragraph(title, 'heading')
        for query in queries:
            paragraph(f'{query}  {TITLES[query]}', 'section')
            for item in findings[query]:
                paragraph(item)
        paragraph('Планы на 100 000 событий', 'section')
        table(plan_table(data, queries), (.55, 1.25, 2.55, 2.7))
        paragraph('Полные планы обеих СУБД доступны в results/plans/ и в HTML-версии отчёта.', 'note')
        story.append(PageBreak())

    paragraph('Масштабирование и цена индексов', 'heading')
    paragraph('Рост времени при увеличении объёма', 'section')
    paragraph('В каждой паре объёмов показано отношение медианы на большем наборе к медиане на меньшем.', 'note')
    table(growth_table(data), (0.6, 1.35, *([1.58] * (2 * (len(data.volumes) - 1)))), compact=True)
    comments = conclusions(data)
    for item in comments[:2]:
        paragraph(item)
    paragraph('Создание дополнительных индексов', 'section')
    table(index_table(data), (1.02, 1.36, 1.13, 0.93, 1.12), compact=True)
    paragraph(comments[2])
    paragraph('Границы эксперимента', 'section')
    paragraph(comments[3])
    doc.build(story, onFirstPage=footer, onLaterPages=footer)


CSS = '''
:root{color-scheme:light;--ink:#14323c;--blue:#1b6585;--muted:#46626c;--tint:#edf5f5;--rule:#c2d7da}
*{box-sizing:border-box}body{margin:0;color:var(--ink);font:1rem/1.62 system-ui,sans-serif}
main{max-width:70rem;margin:auto;padding:0 clamp(1rem,4vw,3rem) 4rem}
header{padding:3.5rem 0 1.4rem;border-bottom:3px solid var(--ink)}
h1{font-size:clamp(2.2rem,6vw,4.2rem);line-height:1.02;letter-spacing:-.055em;max-width:18ch;margin:.2em 0 .3em}
h2{font-size:clamp(1.45rem,4vw,2.1rem);line-height:1.17;margin:1.45em 0 .7em}
h3{font-size:1.15rem;margin:1.5em 0 .5em}p{max-width:76ch;margin:.5em 0 1em}
header p,figcaption,.fine{color:var(--muted)}nav{display:flex;flex-wrap:wrap;gap:.55em 1.4em;margin-top:1.5em}
a{color:var(--blue);text-underline-offset:.19em}a:focus-visible,summary:focus-visible{outline:3px solid #a5422b}
section+section{border-top:1px solid var(--rule);margin-top:2.6rem}.table-wrap{max-width:100%;overflow-x:auto;margin:1.25em 0}
table{width:100%;border-collapse:collapse;text-align:left;font-variant-numeric:tabular-nums;font-size:.91rem}
th{background:var(--ink);color:white;padding:.55em .7em}td{border-bottom:1px solid var(--rule);padding:.52em .7em;vertical-align:top}
tbody tr:nth-child(even){background:var(--tint)}figure{margin:1.6em 0 2.2em}img{display:block;max-width:100%;height:auto}
figcaption{font-size:.93em}details{border-bottom:1px solid var(--rule)}summary{cursor:pointer;padding:.55em 0;font-weight:650}
pre{font-size:.82rem;overflow-x:auto;padding:1em;background:var(--tint);line-height:1.48}
@media(max-width:40rem){header{padding-top:1.9rem}th,td{padding:.45em}.table-wrap table{min-width:34rem}}
'''


def html_table(rows):
    head = ''.join(f'<th scope="col">{escape(str(value))}</th>' for value in rows[0])
    body = ''.join('<tr>' + ''.join(f'<td>{escape(str(value))}</td>' for value in row) + '</tr>' for row in rows[1:])
    return f'<div class="table-wrap" tabindex="0" role="region" aria-label="Таблица"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def html_report(data, charts, path, source):
    def paragraphs(lines):
        return '\n'.join(f'<p>{escape(line)}</p>' for line in lines)

    def figure(png, caption):
        image = base64.b64encode(png).decode('ascii')
        return f'<figure><img src="data:image/png;base64,{image}" alt="{escape(caption)}"><figcaption>{escape(caption)}</figcaption></figure>'

    findings = analysis(data)
    interpretation = '\n'.join(f'<h3>{q} {TITLES[q]}</h3>' + paragraphs(findings[q]) for q in QUERIES)
    plan_details = []
    for n in data.volumes:
        plan_details.append(f'<h3>{count(n)} событий</h3>')
        for engine in ENGINES:
            for state in ('A', 'B'):
                plan = '\n\n'.join(f'[{q}]\n{data.plans[n, engine, state, q]}' for q in QUERIES)
                plan_details.append(f'<details><summary>{engine}, сценарий {state}</summary><pre>{escape(plan)}</pre></details>')

    source_url = quote(os.path.relpath(source, path.parent).replace(os.sep, '/'))
    links = ' '.join(f'<a href="{source_url}/{filename}">{filename}</a>' for filename in
                     ('raw.csv', 'summary.csv', 'index_creation.csv', 'metadata.json'))
    document = f'''<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{TITLE}</title><style>{CSS}</style></head><body><main>
<header><p>Лабораторная работа №2 / {AUTHOR}</p><h1>{TITLE}</h1>
<p>Сравнение времени выполнения Q1-Q4 при росте объёма и добавлении индексов.</p>
<nav aria-label="Разделы отчёта"><a href="#method">Данные и методика</a><a href="#times">Замеры</a><a href="#queries">Запросы</a><a href="#scaling">Масштабирование</a><a href="#plans">Полные планы</a></nav></header>
<section id="method"><h2>Данные и методика</h2>{html_table(input_table(data))}{paragraphs(methods(data))}
<h3>Окружение</h3>{paragraphs(environment_text(data))}</section>
<section id="times"><h2>Замеры</h2><p>Время включает выполнение запроса и получение всех строк. A / B больше 1 означает ускорение.</p>
{html_table(comparison_table(data))}
{figure(charts[0], 'Медианы по запросам и движкам, мс. Логарифмическая шкала.')}
{figure(charts[1], 'Отношение медиан A / B для всех объёмов. Логарифмическая шкала.')}
<p>Данные для скачивания <span class="fine">{links}</span></p></section>
<section id="queries"><h2>Что показали планы</h2>{interpretation}</section>
<section id="scaling"><h2>Масштабирование и цена индексов</h2>
<p>Отношение медианы на большем объёме к медиане на меньшем.</p>{html_table(growth_table(data))}
{paragraphs(conclusions(data)[:2])}<h3>Время создания двух индексов</h3>{html_table(index_table(data))}
{paragraphs(conclusions(data)[2:])}</section>
<section id="plans"><h2>Полные планы выполнения</h2>
<p>PostgreSQL EXPLAIN (ANALYZE, BUFFERS) и SQLite EXPLAIN QUERY PLAN.</p>{''.join(plan_details)}</section>
</main></body></html>
'''
    path.write_text(document, encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--results', type=Path, default=Path('results'))
    parser.add_argument('--out', type=Path, default=Path('.'))
    args = parser.parse_args()
    data = Results(args.results)
    charts = chart_times(data), chart_indexes(data)
    args.out.mkdir(parents=True, exist_ok=True)
    pdf_report(data, charts, args.out / 'report.pdf')
    html_report(data, charts, args.out / 'report.html', args.results)


if __name__ == '__main__':
    main()
