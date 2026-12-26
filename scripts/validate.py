#!/usr/bin/env python3
"""Проверка недельных отчётов и пересчёт сводок в Markdown. Python 3.9+."""
import argparse
import re
import sys
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BEGIN = '<!-- summary:start -->'
END = '<!-- summary:end -->'
INDEX = f'''# Отчёты по рабочим неделям

Часы — оценки, а не показания таймера. Откройте неделю, чтобы увидеть задачи по дням.

{BEGIN}
{END}

[Источники и хронология](evidence.md)
'''
EVIDENCE = '# Основания для сверки\n\n[Все недели](report.md)\n'
DAYS = 'Понедельник Вторник Среда Четверг Пятница Суббота Воскресенье'.split()
SHORT = 'Пн Вт Ср Чт Пт Сб Вс'.split()
DATE = r'\d{2}\.\d{2}\.\d{4}'
HOURS = r'\d+(?:,5)?'
DAY = re.compile(rf'## ({DATE}) · (\w+) · ({HOURS}) ч')
TASK = re.compile(rf'### (.+?) · ({HOURS}) ч')
NOTE = re.compile(r'> (🟡 Распределено|🔴 Требует уточнения): (.+)')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def date(text):
    return datetime.strptime(text, '%d.%m.%Y').date()


def number(text):
    return Decimal(text.replace(',', '.'))


def fmt(value):
    return format(value, 'f').replace('.', ',')


def parse(header, body):
    period = re.search(rf'^\*\*Период:\*\* ({DATE}) — ({DATE})$', header, re.M)
    plan = re.search(rf'^\*\*План:\*\* ({HOURS}) ч$', header, re.M)
    require(period and plan, 'Не указан период или план по шаблону')
    start, end = map(date, period.groups())
    require(start <= end, 'Неверные границы периода')
    days, totals, seen, notes = {}, defaultdict(Decimal), {}, []
    review = Decimal(0)
    lines = body.splitlines()
    i = 0

    def take():
        nonlocal i
        while i < len(lines) and not lines[i].strip():
            i += 1
        if i == len(lines):
            return None
        i += 1
        return lines[i - 1]

    line = take()
    while line is not None:
        m = DAY.fullmatch(line)
        require(m, f'Ожидался заголовок дня: {line}')
        label, weekday, hours = m.groups()
        d = date(label)
        require(start <= d <= end, f'{label}: вне периода')
        require(not days or d > max(days), f'{label}: повтор или нарушен порядок дат')
        require(weekday == DAYS[d.weekday()], f'{label}: неверный день недели')
        entries = days[d] = {}
        line = take()
        while line is not None and not line.startswith('## '):
            m = TASK.fullmatch(line)
            require(m, f'{label}: неверный заголовок задачи: {line}')
            key, amount = m.groups()
            amount = number(amount)
            where = f'{label} · {key}'
            require(key == key.strip() and '|' not in key, f'{where}: неверный ключ')
            require(key not in entries, f'{where}: повтор задачи')
            require(amount > 0, f'{where}: нулевые часы')
            entries[key] = amount
            totals[key] += amount
            title = take() or ''
            require(re.fullmatch(r'\*\*[^*]+\*\*', title) and title.strip('* '), f'{where}: нет темы')
            line = take()
            if line and line.startswith('>'):
                note = NOTE.fullmatch(line)
                require(note and note[2].strip(), f'{where}: неверная пометка')
                if note[1].startswith('🟡'):
                    sources = re.findall(DATE, note[2])
                    require(sources and any(date(s) != d for s in sources), f'{where}: нет исходной даты переноса')
                review += amount
                notes.append(f'{where} · {fmt(amount)} ч — {line[2:]}')
                line = take()
            require(line == '```text', f'{where}: нет блока text')
            first = i
            while i < len(lines) and lines[i] != '```':
                i += 1
            require(i < len(lines), f'{where}: блок не закрыт')
            text = '\n'.join(lines[first:i])
            i += 1
            normalized = ' '.join(text.casefold().split())
            require(normalized, f'{where}: пустое описание')
            require(len(text) <= 1000, f'{where}: {len(text)} символов, лимит 1000')
            require(normalized not in seen, f'{where}: повтор текста из {seen.get(normalized)}')
            seen[normalized] = where
            line = take()
        require(entries and sum(entries.values()) == number(hours), f'{label}: неверная сумма за день')
    require(days, 'Нет записей')
    for key, amount in totals.items():
        if ' / ' in key:
            notes.append(f'Нет ID: {key} — {fmt(amount)} ч')
    planned = number(plan[1])
    actual = sum(totals.values())
    if planned != actual:
        require(re.search(r'^\*\*Отклонение:\*\* \S.+$', header, re.M), 'Итог не совпадает с планом: добавьте пояснение «**Отклонение:** …»')
        notes.append(f'План {fmt(planned)} ч, распределено {fmt(actual)} ч')
    return days, totals, notes, planned, review


def row(*cells):
    return '| ' + ' | '.join(cells) + ' |'


def summary(days, totals, notes, planned, review):
    actual = sum(totals.values())
    out = [f'**Дней с записями:** {len(days)} · **Распределено:** {fmt(actual)} ч · **На сверку дат и работ:** {fmt(review)} ч',
           '', f'**Остаток плана:** {fmt(planned - actual)} ч', '', '## По задачам', '',
           row('Задача', 'Часы', 'Доля'), '|---|---:|---:|']
    for key, value in totals.items():
        share = f'{100 * value / actual:.1f}'.replace('.', ',')
        out.append(row(key, fmt(value), share + '%'))
    out.append(row('**Итого**', f'**{fmt(actual)}**', '**100%**'))
    if notes:
        out.extend(['', '## На сверку', '', *('- ' + note for note in notes)])
    out.extend(['', '## Календарь', '', row('Дата', 'День', *totals, 'Всего'),
                '|---|---|' + '---:|' * (len(totals) + 1)])
    for d, entries in days.items():
        values = [fmt(entries[k]) if k in entries else '—' for k in totals]
        out.append(row(d.strftime('%d.%m.%Y'), SHORT[d.weekday()], *values, fmt(sum(entries.values()))))
    out.append(row('**Итого**', '', *map(fmt, totals.values()), f'**{fmt(actual)}**'))
    return '\n'.join(out)


def validate(path, refresh):
    raw = path.read_text(encoding='utf-8')
    require(raw.count(BEGIN) == raw.count(END) == 1 and raw.index(BEGIN) < raw.index(END), 'Проверьте границы summary')
    header, rest = raw.split(BEGIN)
    old, body = rest.split(END)
    require('```' not in old and '### ' not in old, 'В сводке обнаружены записи, пересчёт отменён')
    data = parse(header, body)
    start, end = re.search(rf'^\*\*Период:\*\* ({DATE}) — ({DATE})$', header, re.M).groups()
    key = date(start).strftime('%G-W%V')
    require(date(end).strftime('%G-W%V') == key, 'Разделите период по рабочим неделям')
    if path.parent.name == 'reports':
        require(path.stem == key, f'Ожидается имя {key}.md')
    new = '\n\n' + summary(*data) + '\n\n'
    if old != new:
        require(refresh, 'Сводка не совпадает с записями. Проверьте данные и запустите --refresh')
        path.write_text(header + BEGIN + new + END + body, encoding='utf-8')
    days, totals, notes, planned, review = data
    actual = sum(totals.values())
    print(f'{key} OK: дней {len(days)}, записей {sum(map(len, days.values()))}, всего {fmt(actual)} ч')
    for note in notes:
        print('!', note)
    return f'[{key}](reports/{path.name})', f'{start} — {end}', len(days), planned, actual, review


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('file', nargs='?', type=Path, help='одна неделя без обновления оглавления')
    parser.add_argument('--refresh', action='store_true', help='пересчитать сводки и оглавление')
    args = parser.parse_args()
    if args.file:
        validate(args.file, args.refresh)
        return
    reports = ROOT / 'reports'
    index = ROOT / 'report.md'
    if args.refresh:
        reports.mkdir(exist_ok=True)
    require(index.is_file() or args.refresh, 'Нет report.md. Запустите python3 scripts/validate.py --refresh')
    raw = index.read_text(encoding='utf-8') if index.exists() else INDEX
    require(raw.count(BEGIN) == raw.count(END) == 1 and raw.index(BEGIN) < raw.index(END), 'Проверьте границы оглавления')
    header, rest = raw.split(BEGIN)
    old, footer = rest.split(END)
    weeks = [validate(p, args.refresh) for p in sorted(reports.glob('*.md'))]
    rows = [row('Неделя', 'Период', 'Дней', 'План, ч', 'Оценка, ч', 'Сверка дат и работ, ч'),
            '|---|---|---:|---:|---:|---:|']
    for link, period, *values in weeks:
        rows.append(row(link, period, *map(fmt, values)))
    if weeks:
        sums = [sum(col) for col in list(zip(*weeks))[2:]]
        rows.append(row('**Итого**', '', *(f'**{fmt(n)}**' for n in sums)))
    else:
        print('В reports/ пока нет отчётов. Создайте первую неделю по шаблону templates/report.md.')
    new = '\n\n' + '\n'.join(rows) + '\n\n'
    if old != new:
        require(args.refresh, 'Оглавление устарело. Запустите --refresh')
        index.write_text(header + BEGIN + new + END + footer, encoding='utf-8')
    evidence = ROOT / 'evidence.md'
    if args.refresh and not evidence.exists():
        with evidence.open('x', encoding='utf-8') as stream:
            stream.write(EVIDENCE)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError) as exc:
        sys.exit(f'Ошибка: {exc}')
