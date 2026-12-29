"""Локальный выбор конкретных строк. Сетевых запросов здесь нет."""

import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from .collection import redact

ROOT = Path(__file__).resolve().parents[1]


def digest(value):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()[:20]


def key(e):
    return f"{e['date']}|{e['ref']}|{'ot' if e['ot'] else 'reg'}"


def apply_comments(entries, comments):
    if not isinstance(comments, dict):
        raise ValueError("Ожидается объект в .local/comments.json.")
    for e in entries:
        if key(e) not in comments:
            continue
        text = comments[key(e)]
        if not isinstance(text, str) or not text.strip() or len(text.strip()) > 1000:
            raise ValueError("Проверьте комментарии. Нужен текст от 1 до 1000 символов.")
        if redact(text) != " ".join(text.split()):
            raise ValueError("Уберите личные данные, ссылки и секреты из комментариев.")
        e["comment"] = text.strip()


def snapshot(data, entries, tracker, sheet, comments):
    tasks = {}
    for task in (tracker or {}).get("tasks", []):
        if "id" in task:
            tasks["id:" + str(task["id"])] = task
        if task.get("ref") and task["ref"] not in data["dupRefs"]:
            tasks[task["ref"]] = task
    totals = Counter()
    for e in entries:
        totals[e["date"]] += e["h"]
    rows = []
    for number, e in enumerate(sorted(entries, key=key), 1):
        task = tasks.get(e["ref"], {})
        reason = e["warning"]
        if totals[e["date"]] > 24:
            reason = "Больше 24 часов за день"
        elif e["h"] <= 0 or e["h"] * 2 % 1:
            reason = "Проверьте длительность"
        elif not data["demo"] and key(e) not in comments:
            reason = reason or "Подготовьте итоговый комментарий"
        rows.append(
            dict(
                number=number,
                key=key(e),
                date=e["date"],
                ref=e["ref"],
                title=data["tracker"].get(e["ref"], {}).get("title", ""),
                task_id=task.get("id"),
                seconds_spent=int(e["h"] * 3600),
                logged=e["logged"],
                overtime=e["ot"],
                comment=e["comment"],
                reason=reason,
            )
        )
    review = dict(
        period=data["period"],
        rows=rows,
        demo=data["demo"],
        days=[
            dict(date=d["d"], norm=int(d["norm"] * 3600), block=d["block"], **d["portal"])
            for d in data["days"]
        ],
        checked=tracker is not None
        and any(d["portal"]["seconds"] is not None for d in data["days"]),
        source=(tracker or {}).get("source", "file" if sheet is not None else "none"),
        binding=(tracker or {}).get("binding"),
    )
    return {**review, "batch": digest(review)}


def select(review, batch, numbers):
    if review["demo"] or batch != review["batch"]:
        raise ValueError(
            "Нужен актуальный рабочий отчёт. Проверьте версию и выберите строки заново."
        )
    if not re.fullmatch(r"[1-9]\d*(?:,[1-9]\d*)*", numbers):
        raise ValueError("Передайте номера строк через запятую.")
    ids = [int(n) for n in numbers.split(",")]
    if len(set(ids)) != len(ids) or max(ids) > len(review["rows"]):
        raise ValueError("Неизвестные или повторяющиеся номера строк.")
    rows = [r for r in review["rows"] if r["number"] in ids]
    clear = {d["date"] for d in review["days"] if d["seconds"] == 0 and not d["block"]}
    if not review["checked"] or any(
        r["reason"]
        or r["date"] not in clear
        or (not r["task_id"] and review["source"] != "browser")
        for r in rows
    ):
        raise ValueError("Среди выбранных строк есть записи на сверку.")
    if len({(r["date"], r["task_id"] or r["ref"], r["overtime"]) for r in rows}) != len(rows):
        raise ValueError("Повтор задачи за один день. Объедините записи перед согласованием.")
    return dict(batch=batch, rows=rows, binding=review["binding"], checked=review["checked"])


def import_script(plan):
    if not plan["checked"] or not plan["binding"] or any(not r["task_id"] for r in plan["rows"]):
        return None
    template = (ROOT / "tracker/import-snippet.js").read_text(encoding="utf-8")
    # Подставляем только JSON-строку. Комментарии и названия никогда не являются кодом.
    payload = json.dumps(plan, ensure_ascii=False, separators=(",", ":"))
    return template.replace(
        "/* APPROVED_PLAN */ null", "JSON.parse(" + json.dumps(payload, ensure_ascii=False) + ")"
    )
