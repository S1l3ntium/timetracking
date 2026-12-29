"""Сверка персонального табеля и оценок Git за один и тот же период."""

import datetime as dt
from collections import Counter, defaultdict
from typing import NamedTuple, Optional

from .collection import KEY_FULL


class Record(NamedTuple):
    kind: str
    start: Optional[str]
    end: Optional[str]
    seconds: int = 0
    task_id: Optional[int] = None
    ref: Optional[str] = None
    overtime: Optional[bool] = None


def normalize(value, date=None, parent=None):
    """Плоский список, группы task/entries и объекты с датами в ключах."""
    if isinstance(value, list):
        for item in value:
            yield from normalize(item, date, parent)
    elif isinstance(value, dict):
        task = value.get("task") or parent or {}
        day = value.get("date") or date
        if "attributes" not in value:
            if "entries" in value:
                if not isinstance(value["entries"], (list, dict)):
                    raise ValueError("Неизвестная группа записей в табеле.")
                yield from normalize(value["entries"], day, task)
                return
            for key, item in value.items():
                if key in ("task", "project", "date"):
                    continue
                if not isinstance(item, (dict, list)):
                    raise ValueError("Неизвестная структура табеля.")
                group = key[:10] if len(key) >= 10 and key[4] == key[7] == "-" else day
                yield from normalize(item, group, task)
            if value and value.keys() <= {"task", "project", "date"}:
                raise ValueError("Отсутствуют записи группы табеля.")
            return
        attributes = value["attributes"]
        event = attributes.get("event")
        time = attributes.get("time")
        if event:
            start = event.get("from") or day
            yield Record("event", start, event.get("until") or start)
            return
        if not time or time.get("type", "work") not in ("work", "pause"):
            raise ValueError("Неизвестный тип записи в табеле.")
        if time.get("type") == "pause":
            return
        seconds = time["seconds_spent"]
        if type(seconds) is not int or seconds < 0:
            raise ValueError("Проверьте длительность записи в табеле.")
        task = attributes.get("task") or task
        task_id = task.get("id") or time.get("task_id") or value.get("task_id")
        ref = task.get("ref") or value.get("ref")
        project = attributes.get("project") or task.get("project") or {}
        if not ref and project.get("identifier") and task.get("internal_id") is not None:
            ref = f"{project['identifier']}-{task['internal_id']}"
        ot = time.get("overtime", attributes.get("overtime", value.get("overtime")))
        yield Record(
            "work",
            day,
            day,
            seconds,
            task_id if type(task_id) is int and task_id > 0 else None,
            ref if isinstance(ref, str) and KEY_FULL.fullmatch(ref) else None,
            ot if type(ot) is bool else None,
        )
    else:
        raise ValueError("Неизвестная запись табеля.")


def reconcile(data, entries, tasks, sheet, today):
    """Секунды дня учитываются один раз. Неизвестное время не равно нулю."""
    logs = defaultdict(list)
    events = set()
    undated = False
    period = checked_days = None
    if sheet is not None:
        payload = sheet.get("data", sheet)
        if not isinstance(payload.get("time_spent"), (list, dict)):
            raise ValueError("В выгрузке нет time_spent. Используйте персональный табель.")
        checked_days = payload.get("checked_days")
        period = payload.get("period") or sheet.get("period")
        for record in normalize(payload["time_spent"]):
            if not record.start:
                undated = True
                continue
            first = dt.date.fromisoformat(record.start[:10]).isoformat()
            last = dt.date.fromisoformat(record.end[:10]).isoformat()
            if record.kind == "event":
                events.update(d["d"] for d in data["days"] if first <= d["d"] <= last)
            elif record.seconds:
                logs[first].append(record)
    if undated:
        data["issues"].append("В табеле есть записи без даты. Согласование приостановлено.")
    if sheet is None:
        data["issues"].append("Личный табель недоступен. Согласование приостановлено.")

    by_day = defaultdict(list)
    for entry in entries:
        by_day[entry["date"]].append(entry)

    def identity(task):
        if task:
            return task.get("id") or task.get("ref")
        return None

    for day in data["days"]:
        k = day["d"]
        outside = period and not period["from"] <= k <= period["to"]
        missing = checked_days is not None and k not in checked_days
        known = sheet is not None and not outside and not undated and not missing
        items = []
        totals = Counter()
        for record in logs[k] if known else ():
            # Сопоставляем строго по ID. При его отсутствии допустим уникальный ключ.
            task = tasks.get("id:" + str(record.task_id) if record.task_id else record.ref)
            task_id = identity(task)
            if task and record.ref and record.ref not in (task.get("ref"), f"id:{task_id}"):
                task_id = None
            totals[task_id, record.overtime] += record.seconds
            ref = task.get("ref") if task_id else record.ref if task is None else None
            items.append(
                dict(
                    ref=ref or (f"id:{task_id}" if task_id else None),
                    seconds=record.seconds,
                    overtime=record.overtime,
                )
            )
        logged = sum(totals.values()) if known else None
        day["portal"] = dict(seconds=logged, items=items, event=k in events)
        counts = Counter(identity(tasks.get(e["ref"])) for e in by_day[k])
        by_type = Counter((identity(tasks.get(e["ref"])), e["ot"]) for e in by_day[k])
        for e in by_day[k]:
            task_id = identity(tasks.get(e["ref"]))
            e["logged"] = None
            if not known or not task_id or any(t is None for t, _ in totals):
                continue
            if by_type[task_id, e["ot"]] > 1 or (totals[task_id, None] and counts[task_id] > 1):
                # Нет разбиения по норме и переработке. Показываем только сумму в дне.
                continue
            e["logged"] = totals[task_id, e["ot"]] + totals[task_id, None]

        reason = ""
        if k > today:
            reason = "Будущая дата"
        elif undated:
            reason = "Есть записи без даты"
        elif outside:
            reason = "Вне периода сверки"
        elif missing:
            reason = "День не проверен"
        elif sheet is None:
            reason = "Нет данных табеля"
        elif k in events:
            reason = "Кадровое событие"
        elif logged:
            reason = "В портале уже есть время"
        elif day["carried"]:
            reason = "Проверьте распределение по дням"
        day["block"] = reason
        if reason and by_day[k] and sheet is not None and not undated:
            data["issues"].append(f"{k} · {reason}.")


def check(data, entries, tracker, sheet, today):
    tasks = {}
    if tracker:
        for task in tracker["tasks"]:
            if "id" in task:
                tasks["id:" + str(task["id"])] = task
            if task.get("ref") and task["ref"] not in data["dupRefs"]:
                tasks[task["ref"]] = task
    reconcile(data, entries, tasks, sheet, today)
    blocked = {d["d"]: d["block"] for d in data["days"]}
    uncertain = {
        (d["d"], r["task"]) for d in data["days"] for r in d["tasks"] if r.get("uncertain")
    }
    by_name = {(d["d"], r["task"]) for d in data["days"] for r in d["tasks"] if r.get("name_only")}
    data["blockedTasks"] = {}
    for entry in entries:
        k, ref = entry["date"], entry["ref"]
        task = tasks.get(ref)
        reason = ""
        if (k, ref) in by_name:
            reason = "Проверьте автора по email"
        elif not KEY_FULL.fullmatch(ref):
            reason = "Нет ключа"
        elif (k, ref) in uncertain:
            reason = "Уточните соответствие"
        elif ref in data["dupRefs"]:
            reason = "Неоднозначный ключ"
        elif tracker is None:
            reason = "Нет списка задач"
        elif task is None:
            reason = "Нет в выгрузке"
        elif (task.get("created_at") and k < task["created_at"][:10]) or (
            task.get("closed_at") and k > task["closed_at"][:10]
        ):
            reason = "Вне срока задачи"
        if reason:
            data["blockedTasks"][k + "|" + ref] = reason
        if len(entry["comment"]) > 1000:
            reason = "Сократите комментарий"
        entry["warning"] = blocked[k] or reason or ("Нет описания" if not entry["comment"] else "")
