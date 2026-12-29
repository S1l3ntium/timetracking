"""Единый набор оценок для HTML, CSV и недельных черновиков."""

import base64
import collections
import csv
import hashlib
import html
import io
import json
import re
from pathlib import Path

from . import validate
from .collection import KEY_FULL, redact
from .estimate import apply_mapping, num, s2d, split

ROOT = Path(__file__).resolve().parents[1]
PALETTE = [
    ("#2a78d6", "#599af4"),
    ("#e95f2b", "#f07e45"),
    ("#148860", "#3aba89"),
    ("#ba8004", "#e4ae36"),
    ("#ce4f8e", "#e57bac"),
    ("#64773a", "#b0c773"),
]


def unmapped(commits, mapping):
    lines = ["# Без ключа задачи", ""]
    count = 0
    for c in commits:
        task, _, _ = apply_mapping(c, mapping)
        if KEY_FULL.fullmatch(task) or task in mapping["new_tasks"]:
            continue
        count += 1
        lines.append(f"    {c['p']} {c['d']} {c['tm']} {c['h'][:7]} · {task} · {c['s']}")
    print(f"Без ключа задачи — {count}.")
    return "\n".join(lines) + "\n"


def enrich(data, mapping, tracker, ru):
    """Включаем в отчёт только данные задач и переводы выбранного периода."""
    by_ref = collections.defaultdict(list)
    by_id = {}
    if tracker is not None:
        for task in tracker["tasks"]:
            key = "id:" + str(int(task["id"])) if "id" in task else None
            if key not in by_id and task.get("ref"):
                by_ref[task["ref"]].append(task)
            if key:
                by_id[key] = task
    used = {r["task"] for d in data["days"] for r in d["tasks"]}
    used.update(t for e in data["est"] for _, t, _ in e["split"])
    info, issues, duplicates, missing = {}, [], [], {}
    for key in sorted(used):
        if len(by_ref[key]) > 1:
            duplicates.append(key)
            issues.append(f"{key} встречается несколько раз. Выберите id:N.")
            continue
        t = by_id.get(key) or next(iter(by_ref[key]), None) or mapping["created"].get(key)
        if t:
            info[key] = dict(
                ref=t.get("ref") or key,
                title=redact(t["title"]),
                status=redact(t.get("status") or ""),
                roles=t.get("roles", []),
            )
        elif not KEY_FULL.fullmatch(key):
            issues.append(f"Нет ключа трекера для «{key}».")
        elif tracker is not None:
            issues.append(f"{key} отсутствует в выгрузке.")
    data.update(
        tracker=info,
        dupRefs=duplicates,
        newTasks={k: redact(v) for k, v in mapping["new_tasks"].items() if k in used},
    )
    if tracker is None:
        issues.append("Выгрузка трекера не подключена. Ключи и даты задач не проверены.")
    for day in data["days"]:
        if day["carried"] or day.get("capped"):
            issues.append(f"{day['d']} · Проверьте перенос или ограничение часов. {day['why']}")
        for row in day["tasks"]:
            if row.get("name_only"):
                issues.append(
                    f"{day['d']} · {row['task']} · Автор совпал только по имени. Сверьте коммиты."
                )
            phrases = []
            for _, subject, kind, *_ in row["c"]:
                if kind != "commit":
                    continue
                phrase = ru.get(subject)
                if not phrase and re.search("[а-яё]", subject, re.I):
                    phrase = re.sub(r"^(?:[A-Z][A-Z0-9]*-\d+|\w+(?:\([^)]*\))?)\s*[:–-]\s*", "", subject)
                if not phrase:
                    missing[subject] = ""
                elif phrase not in phrases:
                    phrases.append(redact(phrase))
            row["uncertain"] = any(c[3] in ("medium", "low") for c in row["c"])
            if row["uncertain"]:
                issues.append(f"{day['d']} · Проверьте соответствие задаче {row['task']}.")
            row["comment"] = ". ".join(phrases[:3]) or (
                "Слияние веток" if row["c"] and all(c[2] != "commit" for c in row["c"]) else ""
            )
    entries = aggregate(data)
    for e in entries:
        key, date = e["ref"], e["date"]
        task = by_id.get(key) or next(iter(by_ref[key]), None)
        if task and (
            (task.get("created_at") and date < task["created_at"][:10])
            or (task.get("closed_at") and date > task["closed_at"][:10])
        ):
            issues.append(f"{date} · {key} вне срока задачи.")
    if missing:
        issues.append(f"Требуют перевода или описания — {len(missing)}. Заполните work/need_ru.json.")
    data["issues"] = list(dict.fromkeys(issues))
    return entries, missing


def aggregate(data):
    rows = {}
    for day in data["days"]:

        def add(project, task, overtime, amount, note):
            if not amount:
                return
            key = day["d"], task, overtime
            item = rows.setdefault(
                key, dict(date=day["d"], ref=task, ot=overtime, projects=[], h=0, parts=[])
            )
            item["h"] += amount
            if project not in item["projects"]:
                item["projects"].append(project)
            if note and note not in item["parts"]:
                item["parts"].append(note)

        for row in day["tasks"]:
            for field in ("reg", "ot"):
                add(row["p"], row["task"], field == "ot", row[field], row["comment"])
        for est in data["est"]:
            if est["d"] == day["d"]:
                weights = {(p, task): value for p, task, value in est["split"]}
                for (p, task), amount in split(est["h0"], weights).items():
                    add(p, task, True, amount, redact(est["why"]))
    for item in rows.values():
        item["comment"] = ". ".join(item.pop("parts"))
    return list(rows.values())


def csv_text(data, entries):
    names = {p["key"]: p["name"] for p in data["projects"]}
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, delimiter=";")
    writer.writerow(
        ["Дата", "Проект", "Задача", "Название", "Часы", "Сверхурочно", "Комментарий", "На сверку"]
    )

    def cell(value):
        text = str(value)
        return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text

    for e in entries:
        title = data["tracker"].get(e["ref"], {}).get("title", "")
        projects = ", ".join(names[p] for p in e["projects"])
        writer.writerow(
            map(
                cell,
                [
                    e["date"],
                    projects,
                    e["ref"],
                    title,
                    num(e["h"]),
                    "да" if e["ot"] else "",
                    e["comment"],
                    e.get("warning", ""),
                ],
            )
        )
    return "\ufeff" + stream.getvalue()


def drafts(data, entries):
    """Группируем по ISO-неделям и объединяем норму с переработкой для валидатора."""
    weeks = collections.defaultdict(list)
    by_day = collections.defaultdict(dict)
    for day in data["days"]:
        weeks[s2d(day["d"]).strftime("%G-W%V")].append(day)
    for e in entries:
        key = e["ref"]
        if not KEY_FULL.fullmatch(key):
            key = f"{','.join(e['projects'])} / {key}"
        record = by_day[e["date"]].setdefault(key, [0, [], []])
        warning = e.get("warning")
        if warning and warning not in record[2]:
            record[2].append(warning)
        record[0] += e["h"]
        if e["comment"] and e["comment"] not in record[1]:
            record[1].append(e["comment"])
    for week, days in weeks.items():
        dates = [s2d(d["d"]).strftime("%d.%m.%Y") for d in days]
        plan = sum(d["norm"] for d in days)
        header = [
            f"# Рабочая неделя {week}",
            "",
            f"**Период:** {dates[0]} — {dates[-1]}",
            "",
            f"**План:** {num(plan)} ч",
            "",
            f"**Часовой пояс:** {data['timezone']}",
            "",
            "Черновик по Git. Сверьте даты, задачи, описания и часы.",
            "",
        ]
        lines, gaps, seen = [], [], set()
        for day, label in zip(days, dates):
            tasks = by_day[day["d"]]
            total = sum(x[0] for x in tasks.values())
            if total != day["norm"]:
                gaps.append(f"{label} ({num(total)} из {num(day['norm'])} ч)")
            if not tasks:
                continue
            weekday = validate.DAYS[s2d(day["d"]).weekday()]
            lines.extend([f"## {label} · {weekday} · {num(total)} ч", ""])
            for key, (hours, comments, warnings) in tasks.items():
                safe_key = html.escape(redact(key).replace("|", "·").replace("\\", "/"))
                text = ". ".join(comments).replace("```", "").strip() or "Уточнить результат работы."
                normalized = " ".join(text[:1000].casefold().split())
                if normalized in seen:
                    warnings.append("проверьте возможный повтор работы")
                    text = f"{label} · {safe_key}. " + text
                seen.add(normalized)
                note = ". ".join(["Оценка по Git", *warnings])
                lines.extend(
                    [
                        f"### {safe_key} · {num(hours)} ч",
                        "",
                        "**Работа по задаче**",
                        "",
                        f"> 🔴 Требует уточнения: {note}.",
                        "",
                        "```text",
                        text[:1000],
                        "```",
                        "",
                    ]
                )
        if not lines:
            continue
        if gaps:
            header.extend(["**Отклонение:** по имеющимся данным " + ", ".join(gaps), ""])
        head, body = "\n".join(header) + "\n", "\n" + "\n".join(lines)
        summary = validate.summary(*validate.parse(head, body))
        yield week, f"{head}{validate.BEGIN}\n\n{summary}\n\n{validate.END}{body}"


def render(cfg, data):
    template = (ROOT / "templates/timesheet.html").read_text(encoding="utf-8")
    colors = {}
    buttons, legend, styles = [], [], []
    for i, project in enumerate(data["projects"]):
        k, name = project["key"], html.escape(project["name"])
        colors[k] = PALETTE[i % len(PALETTE)]
        sw = f'<span class="sw {k}"></span>'
        buttons.append(f'<button type="button" data-m="{k}">{sw}{name}</button>')
        legend.append(f"<span>{sw}{name}</span>")
        styles.append(f".sw.{k}, .day .bars i.{k}, .tbar.{k} {{background:var(--pc-{k})}}")
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    values = dict(
        TITLE=html.escape(cfg["title"]),
        FROM=data["period"]["from"],
        TO=data["period"]["to"],
        PROJECT_CSS_LIGHT="".join(f"--pc-{k}:{c[0]};" for k, c in colors.items()),
        PROJECT_CSS_DARK="".join(f"--pc-{k}:{c[1]};" for k, c in colors.items()),
        PROJECT_CLASSES="\n".join(styles),
        PROJECT_BUTTONS="\n".join(buttons),
        PROJECT_LEGEND="\n".join(legend),
        DATA=payload,
        CHECK_NOTES="".join(f"<li>{html.escape(i)}</li>" for i in data["issues"])
        or "<li>Дополнительных замечаний нет.</li>",
    )
    result = re.sub(r"__([A-Z_]+)__", lambda m: values[m[1]], template)
    script = result.split("<script>", 1)[1].split("</script>", 1)[0]
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    return result.replace("SCRIPT_HASH", digest, 1)
