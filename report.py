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
INK, MUTED, PAPER, RULE = '#181818', '#4b4b4b', '#f3f3f3', '#d2d2d2'


def count(n):
    return format(int(n), ',').replace(',', ' ')


def ms(value):
    return decimal(value, 3 if value < 100 else 2)


def decimal(value, places=2):
    return f'{value:,.{places}f}'.replace(',', ' ').replace('.', ',')


def factor(value):
    return f'{decimal(value)}×'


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
    rows = [('События', 'СУБД', 'Запрос', 'A, мс', 'B, мс', 'A / B')]
    for n in data.volumes:
        for engine in ENGINES:
            for query in QUERIES:
                rows.append((count(n), engine, query, ms(data.median(n, engine, 'A', query)),
                             ms(data.median(n, engine, 'B', query)), factor(data.speedup(n, engine, query))))
    return rows


def growth_table(data):
    transitions = list(zip(data.volumes, data.volumes[1:]))
    labels = [f'{count(b // 1000)} / {count(a // 1000)} тыс.' for a, b in transitions]
    rows = [('Запрос', 'СУБД', *(f'{state} ({label})' for label in labels for state in ('A', 'B')))]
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
    fig, axes = plt.subplots(1, len(data.volumes), figsize=(10.1, 3.55), sharey=True, layout='constrained')
    styles = {('PostgreSQL', 'A'): ('o', -0.24), ('PostgreSQL', 'B'): ('o', -0.08),
              ('SQLite', 'A'): ('s', 0.08), ('SQLite', 'B'): ('s', 0.24)}
    for ax, n in zip(axes, data.volumes):
        for (engine, state), (marker, offset) in styles.items():
            ax.scatter([i + offset for i in range(len(QUERIES))],
                       [data.median(n, engine, state, q) for q in QUERIES],
                       label=f'{engine} {state}', marker=marker, edgecolors=INK,
                       facecolors='white' if state == 'A' else INK, linewidths=1.15, s=33, zorder=4)
        ax.set_xticks(range(len(QUERIES)), QUERIES)
        ax.set_xlim(-0.55, len(QUERIES) - 0.45)
        ax.set_title(f'{count(n)} событий', color=INK, fontsize=11)
        ax.set_yscale('log')
        ax.yaxis.set_major_formatter(FuncFormatter(lambda value, _: f'{value:g}'.replace('.', ',')))
        ax.grid(axis='y', color=RULE, linewidth=0.6)
        ax.set_axisbelow(True)
    axes[0].set_ylabel('Медиана, мс (лог. шкала)')
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc='outside lower center', ncol=4, frameon=False, fontsize=9)
    return save_plot(fig)


def chart_indexes(data):
    fig, axes = plt.subplots(1, 2, figsize=(10.1, 3.5), sharey=True, layout='constrained')
    marks = (('o', -0.17), ('s', 0), ('^', 0.17))
    for ax, engine in zip(axes, ENGINES):
        for (marker, offset), n in zip(marks, data.volumes):
            ax.scatter([i + offset for i in range(len(QUERIES))], [data.speedup(n, engine, q) for q in QUERIES],
                       color=INK, marker=marker, label=f'{count(n)} событий', s=32, zorder=4)
        ax.axhline(1, color=MUTED, linewidth=1, linestyle='--')
        ax.set_xticks(range(len(QUERIES)), QUERIES)
        ax.set_xlim(-0.45, len(QUERIES) - 0.55)
        ax.set_title(engine, color=INK, fontsize=11)
        ax.set_yscale('log')
        ax.yaxis.set_major_formatter(FuncFormatter(lambda value, _: f'{value:g}'.replace('.', ',')))
        ax.grid(axis='y', color=RULE, linewidth=0.6)
        ax.set_axisbelow(True)
    axes[0].set_ylabel('Медиана A / B (лог. шкала)')
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc='outside lower center', ncol=3, frameon=False, fontsize=9)
    return save_plot(fig)


def environment_text(data):
    m = data.metadata
    env, pg, sq = m['environment'], m['engines']['PostgreSQL'], m['engines']['SQLite']
    host = f" ({env['host']})" if env['host'] else ''
    ram = f", {decimal(env['ram_gib'], 1)} ГиБ доступной памяти" if 'ram_gib' in env else ''
    return [
        f"{env['os'].split(' / ', 1)[0]}{host}. {env['cpu']}{ram}. {env['disk']}. Python {env['python']}.",
        f"PostgreSQL {pg['version'].split()[0]} ({pg['driver']}, {pg['connection']}), SQLite {sq['version']}. "
        f"В PostgreSQL work_mem={pg['work_mem']}, shared_buffers={pg['shared_buffers']}, JIT={pg['jit']}, "
        f"max_parallel_workers_per_gather={pg['max_parallel_workers_per_gather']}. "
        f"В SQLite foreign_keys={sq['foreign_keys']}, automatic_index={sq['automatic_index']}, "
        f"страница {sq['page_size']} байт. Все настройки в results/metadata.json.",
    ]


def methods(data):
    m = data.metadata
    total, base = data.measured_runs(data.volumes), data.measured_runs((10_000, 100_000))
    extension = f' На миллионе событий ещё {total - base} замеров.' if total > base else ''
    dataset = m['datasets'][0]
    return [
        f"Генератор с seed {m['seed']} создаёт один комплект CSV на каждый объём. Этот комплект загружается "
        'в PostgreSQL и файловую SQLite. В обеих схемах есть первичные и внешние ключи, NOT NULL и проверки '
        'веса и статуса. Время событий хранится в UTC с точностью до секунды.',
        f"Большая часть событий приходится на несколько складов и небольшую группу посылок. Для Q1 и Q3 выбрана посылка "
        f"№{dataset['parcel_id']} с {dataset['cases_for_parcel']} событиями, в том числе с одинаковым временем.",
        'В A есть только индексы первичных ключей. Для B добавлены индексы по посылке и складу. После загрузки '
        'выполнен ANALYZE, в PostgreSQL вместе с VACUUM. После индексации статистика обновлена повторно. '
        'Autovacuum экспериментальных таблиц отключён на весь прогон.',
        f"Соединения открыты заранее. В каждой комбинации {m['warmups']} прогрева и {m['runs']} замеров "
        f'от execute() до fetchall() через perf_counter(). На двух основных объёмах {base} замера.{extension}',
        'Строки совпали в обеих СУБД в сценариях A и B. Для сверки метки времени приведены к одному формату, '
        'а строки Q2 отсортированы по id. Сверка и EXPLAIN выполнялись после остановки таймера.',
    ]


def analysis(data):
    big, latest = 100_000, data.volumes[-1]
    pg_q3 = data.plans[big, 'PostgreSQL', 'B', 'Q3']
    sq_q1_a = data.plans[big, 'SQLite', 'A', 'Q1']
    pg_q4_b = data.plans[latest, 'PostgreSQL', 'B', 'Q4']
    heap = re.search(r'Heap Fetches:\s+(\d+)', pg_q4_b)
    spill = re.search(r'\bDisk: (\d+)kB', data.plans[big, 'PostgreSQL', 'A', 'Q4'])

    def on_large(query):
        return ('На наборе из 100 000 событий ускорение составило '
                f"{factor(data.speedup(big, 'PostgreSQL', query))} в PostgreSQL и "
                f"{factor(data.speedup(big, 'SQLite', query))} в SQLite.")

    q1_order = ('SQLite в A читает строки в порядке id.'
                if 'ORDER BY' not in sq_q1_a else 'SQLite в A сортирует найденные строки.')
    q3_order = ('В PostgreSQL на 100 тыс. событий Bitmap Heap Scan читает найденные строки, '
                'затем Sort располагает их по времени и id.'
                if 'Bitmap' in pg_q3 else
                'В PostgreSQL на 100 тыс. событий Index Scan под LIMIT читает записи в нужном порядке.')
    q3_extra = ''
    if latest > big and 'Index Scan using events_parcel_recent_idx' in data.plans[latest, 'PostgreSQL', 'B', 'Q3']:
        q3_extra = ' На миллионе событий PostgreSQL использует Index Scan и останавливается после десяти строк.'
    q4_extra = ''
    if heap and int(heap[1]) == 0:
        q4_extra = f' На {count(latest)} событий PostgreSQL прочитал данные событий из индекса (Heap Fetches = 0).'
    elif heap:
        q4_extra = f' На {count(latest)} событий PostgreSQL проверял видимость строк в таблице ({count(heap[1])} Heap Fetches).'
    sqlite_q4_a = data.plans[latest, 'SQLite', 'A', 'Q4']
    if latest > big and sqlite_q4_a.startswith('SCAN w\nSCAN e'):
        q4_extra += ' SQLite на миллионе событий в A сканировала события для каждого склада, в B читала их по индексу.'
    spill_text = f' Сортировка заняла {count(spill[1])} КиБ на диске.' if spill else ''
    return {
        'Q1': [
            'В A обе СУБД просматривают таблицу событий. ' + q1_order + ' В B индекс находит 32 события по parcel_id. '
            'Обе СУБД сортируют их по id, потому что внутри индекса они идут по времени. ' + on_large('Q1'),
        ],
        'Q2': [
            'Фильтр по статусу пропускает 82% посылок. При такой доле обе СУБД обходят parcels целиком. '
            'Обычный индекс по статусу потребовал бы прочитать из таблицы большую часть строк. '
            'Дополнительные индексы созданы для событий, поэтому Q2 использует один и тот же план в A и B. '
            f"На большом наборе клиент получает {count(data.summary[big, 'PostgreSQL', 'A', 'Q2']['rows'])} строк.",
        ],
        'Q3': [
            'В A обе СУБД сканируют события и сортируют совпадения перед LIMIT 10. В B SQLite читает по индексу '
            'первые десять событий в нужном порядке. ' + q3_order + q3_extra + ' ' + on_large('Q3'),
        ],
        'Q4': [
            'Q4 считает события и уникальные посылки по каждому складу. На 100 тыс. событий PostgreSQL '
            'в A использует Hash Join и сортирует строки перед GroupAggregate.' + spill_text +
            ' В B строки из индекса (warehouse_id, parcel_id) уже упорядочены для Merge Join и подсчёта.',
            'На 100 тыс. событий SQLite в A проходит события и ищет склад по PK. В B находит события каждого '
            'склада в покрывающем индексе. Временные деревья для DISTINCT и ORDER BY остаются. ' + on_large('Q4'),
            'Q4 обрабатывает весь набор событий.' + q4_extra,
        ],
    }


def conclusions(data):
    first, big = data.volumes[:2]
    last = data.volumes[-1]
    pg, sq = ENGINES
    return [
        f'При росте с {count(first)} до {count(big)} событий время Q1 в A выросло '
        f"в {decimal(data.growth(first, big, pg, 'A', 'Q1'))} раза в PostgreSQL и "
        f"в {decimal(data.growth(first, big, sq, 'A', 'Q1'))} раза в SQLite. "
        'С индексами время поиска Q1 и Q3 меняется слабее. Число событий выбранной посылки одинаково во всех наборах.',
        f"На {count(last)} событий Q2 возвращает {count(data.summary[last, pg, 'A', 'Q2']['rows'])} строк. "
        f'На том же наборе время Q4 после индексации сократилось в {decimal(data.speedup(last, pg, "Q4"))} раза '
        f'в PostgreSQL и в {decimal(data.speedup(last, sq, "Q4"))} раза в SQLite.',
        'Время создания включает два CREATE INDEX и коммит. ANALYZE запускается отдельно. '
        'При увеличении набора растёт объём данных, который нужно прочитать для построения индексов.',
        'Замеры относятся к локальному чтению одним клиентом на прогретом кэше. Сценарии шли в порядке A, B. '
        'В исходных данных события выбранной посылки расположены подряд.',
    ]


def pdf_report(data, charts, path):
    fonts = Path(matplotlib.get_data_path()) / 'fonts' / 'ttf'
    pdfmetrics.registerFont(TTFont('Body', str(fonts / 'DejaVuSans.ttf')))
    pdfmetrics.registerFont(TTFont('Bold', str(fonts / 'DejaVuSans-Bold.ttf')))
    styles = {
        'title': ParagraphStyle('Title', fontName='Bold', fontSize=24, leading=29, textColor=INK, spaceAfter=10),
        'heading': ParagraphStyle('Heading', fontName='Bold', fontSize=19, leading=23, textColor=INK, spaceAfter=11),
        'section': ParagraphStyle('Section', fontName='Bold', fontSize=12, leading=16, textColor=INK,
                                  spaceBefore=13, spaceAfter=6, keepWithNext=True),
        'body': ParagraphStyle('Body', fontName='Body', fontSize=10.3, leading=15.8, textColor=INK, spaceAfter=8),
        'note': ParagraphStyle('Note', fontName='Body', fontSize=9, leading=13.5, textColor=MUTED, spaceAfter=8),
        'cell': ParagraphStyle('Cell', fontName='Body', fontSize=8.1, leading=11, textColor=INK),
        'column': ParagraphStyle('Column', fontName='Bold', fontSize=8.1, leading=11, textColor=INK),
    }
    doc = SimpleDocTemplate(str(path), pagesize=A4, leftMargin=45, rightMargin=45, topMargin=55,
                            bottomMargin=52, title=TITLE, author=AUTHOR)
    story = []

    def paragraph(text, style='body'):
        story.append(Paragraph(escape(text), styles[style]))

    def table(rows, proportions, compact=False):
        cells = [[Paragraph(escape(str(value)), styles['column' if i == 0 else 'cell']) for value in row]
                 for i, row in enumerate(rows)]
        widths = [(doc.width - 12) * p / sum(proportions) for p in proportions]
        grid = Table(cells, colWidths=widths, repeatRows=1, hAlign='LEFT')
        grid.setStyle(TableStyle([
            ('LINEBELOW', (0, 0), (-1, 0), 0.8, colors.HexColor(INK)),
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
        canvas.setFont('Body', 8)
        canvas.setFillColor(colors.HexColor(MUTED))
        canvas.drawRightString(A4[0] - 45, 28, str(document.page))

    paragraph('Лабораторная работа №2', 'note')
    paragraph(TITLE, 'title')
    paragraph(AUTHOR)
    paragraph('Данные и методика', 'section')
    table(input_table(data), (1.5, 1, .85, 1, 1, 1.1), compact=True)
    for item in methods(data):
        paragraph(item)
    paragraph('Окружение', 'section')
    for item in environment_text(data):
        paragraph(item, 'note')
    story.append(PageBreak())

    paragraph('Медианы замеров', 'heading')
    paragraph('В A есть только индексы первичных ключей. В B добавлены два индекса. '
              'Ускорение рассчитано как медиана A / медиана B.')
    table(comparison_table(data), (1.15, 1.4, .65, 1, 1, .9), compact=True)
    paragraph('Все замеры в results/raw.csv. Медианы, минимумы, максимумы и SHA-256 результатов в results/summary.csv.', 'note')
    story.append(PageBreak())

    paragraph('Время запросов и эффект индексов', 'heading')
    paragraph('Медианы по СУБД', 'section')
    chart(charts[0], 492, 3.55 / 10.1)
    paragraph('Пустые маркеры обозначают A, заполненные обозначают B.', 'note')
    paragraph('Ускорение по объёмам', 'section')
    chart(charts[1], 492, 3.5 / 10.1)
    paragraph('Пунктир на уровне 1× означает одинаковую медиану в A и B.', 'note')
    story.append(PageBreak())

    findings = analysis(data)
    paragraph('Разбор планов Q1-Q4', 'heading')
    for query in QUERIES:
        paragraph(f'{query}  {TITLES[query]}', 'section')
        for item in findings[query]:
            paragraph(item)
    paragraph('Полные планы в results/plans/ и HTML-отчёте.', 'note')
    story.append(PageBreak())

    paragraph('Рост объёма и время индексации', 'heading')
    paragraph('Отношение медианы на большем наборе к медиане на меньшем.', 'note')
    table(growth_table(data), (1.0, 1.35, *([1.58] * (2 * (len(data.volumes) - 1)))), compact=True)
    comments = conclusions(data)
    for item in comments[:2]:
        paragraph(item)
    paragraph('Время создания двух индексов', 'section')
    table(index_table(data), (1.02, 1.36, 1.13, 0.93, 1.12), compact=True)
    paragraph(comments[2])
    paragraph('Условия сравнения', 'section')
    paragraph(comments[3])
    doc.build(story, onFirstPage=footer, onLaterPages=footer)


CSS = '''
:root{color-scheme:light;--ink:#181818;--muted:#4b4b4b;--tint:#f3f3f3;--rule:#d2d2d2}
*{box-sizing:border-box}body{margin:0;background:#fff;color:var(--ink);font:1rem/1.56 system-ui,sans-serif}
main{max-width:66rem;margin:auto;padding:0 clamp(1rem,4vw,2.5rem) 4rem}
header{padding:2.7rem 0 1.35rem;border-bottom:1px solid var(--ink)}
h1{font-size:clamp(1.9rem,5vw,3rem);line-height:1.14;margin:.18em 0 .35em}
h2{font-size:clamp(1.4rem,3vw,1.8rem);line-height:1.2;margin:1.4em 0 .7em}
h3{font-size:1.09rem;margin:1.25em 0 .4em}p{max-width:76ch;margin:.5em 0 .9em}
header p,figcaption{color:var(--muted)}nav{display:flex;flex-wrap:wrap;gap:.55em 1.25em;margin-top:1.15em}
a,a:visited{color:var(--ink);text-underline-offset:.18em}:focus-visible{outline:2px solid var(--ink);outline-offset:2px}
section+section{border-top:1px solid var(--rule);margin-top:2rem}.table-wrap{max-width:100%;overflow-x:auto;margin:1em 0}
table{width:100%;border-collapse:collapse;text-align:left;font-variant-numeric:tabular-nums;font-size:.92rem}
th,td{padding:.46em .65em;vertical-align:top}th{border-bottom:1px solid var(--ink)}tr:last-child td{border-bottom:1px solid var(--rule)}
tbody tr:nth-child(even){background:var(--tint)}figure{margin:1.35em 0 1.8em}img{display:block;max-width:100%;height:auto}
figcaption{font-size:.93em}details{border-bottom:1px solid var(--rule)}summary{cursor:pointer;padding:.5em 0;font-weight:600}
pre{font-size:.82rem;overflow-x:auto;padding:1em;background:var(--tint);line-height:1.45}
@media(max-width:40rem){header{padding-top:1.6rem}.table-wrap table{min-width:32rem}}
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
    comments = conclusions(data)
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
<header><p>Лабораторная работа №2</p><h1>{TITLE}</h1><p>{AUTHOR}</p>
<nav aria-label="Разделы отчёта"><a href="#method">Методика</a><a href="#times">Замеры</a><a href="#queries">Запросы</a><a href="#scaling">Рост объёма</a><a href="#plans">Полные планы</a></nav></header>
<section id="method"><h2>Данные и методика</h2>{html_table(input_table(data))}{paragraphs(methods(data))}
<h3>Окружение</h3>{paragraphs(environment_text(data))}</section>
<section id="times"><h2>Медианы замеров</h2><p>Ускорение рассчитано как медиана A / медиана B.</p>
{html_table(comparison_table(data))}
{figure(charts[0], 'Медианы по СУБД. Пустые маркеры обозначают A, заполненные обозначают B.')}
{figure(charts[1], 'Ускорение по объёмам. Пунктир на уровне 1× означает одинаковую медиану.')}
<p>{links}</p></section>
<section id="queries"><h2>Разбор планов Q1-Q4</h2>{interpretation}</section>
<section id="scaling"><h2>Рост объёма и время индексации</h2>
<p>Отношение медианы на большем объёме к медиане на меньшем.</p>{html_table(growth_table(data))}
{paragraphs(comments[:2])}<h3>Время создания двух индексов</h3>{html_table(index_table(data))}
{paragraphs(comments[2:3])}<h3>Условия сравнения</h3>{paragraphs(comments[3:])}</section>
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
