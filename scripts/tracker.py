"""Только чтение. Два источника для разных браузеров и окружений Codex."""

import datetime as dt
import http.client
import json
import os
from urllib.parse import quote, urlencode, urlsplit

from .collection import KEY_FULL, redact


def browser(snapshot, period):
    """Из видимых строк интерфейса. Пропущенный день не считается пустым."""
    if snapshot.get("period") != period:
        raise ValueError("Период портала не совпадает с периодом Git.")
    tasks = []
    for task in snapshot["tasks"]:
        ref = task["ref"]
        if not KEY_FULL.fullmatch(ref) or ref.startswith("id:"):
            raise ValueError("Нужен ключ задачи портала.")
        cleaned = dict(ref=ref, title=redact(task.get("title") or ref))
        for key in ("created_at", "closed_at"):
            if task.get(key):
                cleaned[key] = dt.date.fromisoformat(task[key]).isoformat()
        tasks.append(cleaned)
    checked, rows = [], []
    for date, value in snapshot["days"].items():
        date = dt.date.fromisoformat(date).isoformat()
        if not period["from"] <= date <= period["to"]:
            raise ValueError("День вне запрошенного периода.")
        if value is None:
            continue
        # Сумму из заголовка дня проверяем независимо от отдельных строк.
        total = value["seconds"]
        if type(total) is not int or not 0 <= total <= 86400:
            raise ValueError("Некорректный итог дня в портале.")
        event = value["event"]
        if type(event) is not bool:
            raise ValueError("Проверьте доступность рабочего дня.")
        checked.append(date)
        if event:
            rows.append(dict(date=date, attributes={"event": {"from": date}}))
        remaining = total
        for item in value.get("entries", []):
            seconds, ref = item["seconds"], item.get("ref")
            if type(seconds) is not int or seconds <= 0 or seconds > remaining:
                raise ValueError("Сумма строк не совпадает с итогом дня.")
            if ref is not None and not KEY_FULL.fullmatch(ref):
                raise ValueError("Неверный ключ списания.")
            remaining -= seconds
            time = dict(type="work", seconds_spent=seconds)
            if type(item.get("overtime")) is bool:
                time["overtime"] = item["overtime"]
            rows.append(dict(date=date, ref=ref, attributes=dict(time=time)))
        if remaining:
            rows.append(
                dict(date=date, attributes=dict(time=dict(type="work", seconds_spent=remaining)))
            )
    return dict(source="browser", period=period, tasks=tasks, time_spent=rows, checked_days=checked)


def api(cfg, base, token):
    """Прямой доступ, если в окружении уже настроена авторизация API портала."""
    url = urlsplit(base)
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username is not None
        or url.password is not None
        or url.query
        or url.fragment
        or not token
    ):
        raise ValueError("Проверьте настройки чтения портала.")
    connection = http.client.HTTPSConnection(url.hostname, url.port, timeout=15)

    def get(path, **params):
        # Не следуем перенаправлениям. Содержимое ошибки и URL не пишем в лог.
        query = "?" + urlencode(params) if params else ""
        connection.request(
            "GET",
            url.path.rstrip("/") + path + query,
            headers={
                "Accept": "application/json",
                "Authorization": "Bearer " + token,
                "Cache-Control": "no-store",
            },
        )
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("Портал не подтвердил запрос.")
        data = json.loads(response.read())
        return data.get("data", data) if isinstance(data, dict) else data

    period = cfg["period"]
    tz = dt.timezone(dt.timedelta(hours=cfg["timezone_hours"]))

    def boundary(key, time):
        return dt.datetime.combine(dt.date.fromisoformat(period[key]), time, tz).isoformat()

    try:
        user_id = get("/user")["user"]["id"]
        if not user_id:
            raise ValueError("Нет активного профиля.")
        sheet = get(
            "/service/hrm/timesheets/" + quote(str(user_id), safe=""),
            date_from=boundary("from", dt.time()),
            date_until=boundary("to", dt.time(23, 59, 59)),
        )
        if not isinstance(sheet["time_spent"], (dict, list)):
            raise ValueError("Неизвестный формат табеля.")
        tasks = {}
        views = {
            "my_tasks": "мои задачи",
            "im_worker": "помощник",
            "im_viewer": "наблюдатель",
            "im_assigner": "постановщик",
        }
        for flag, role in views.items():
            for state in ("opened", "closed"):
                result = get(
                    "/service/project/tasks",
                    **{flag: 1},
                    state=state,
                    without_pagination=1,
                    with_project=1,
                )
                if not isinstance(result, list):
                    raise ValueError("Неполный ответ портала.")
                for task in result:
                    key = task["id"]
                    if type(key) is not int or key <= 0:
                        raise ValueError("Неверный идентификатор задачи.")
                    prefix = (task.get("project") or {}).get("identifier")
                    ref = f"{prefix}-{task.get('internal_id')}"
                    status = task.get("status") or {}
                    row = tasks.setdefault(
                        key,
                        dict(
                            id=key,
                            ref=ref if KEY_FULL.fullmatch(ref) else None,
                            title=redact(task["title"]),
                            status=redact(status.get("name") or status.get("title") or state),
                            created_at=task.get("created_at"),
                            closed_at=task.get("closed_at"),
                            roles=[],
                        ),
                    )
                    if role not in row["roles"]:
                        row["roles"].append(role)
        return dict(
            source="api", period=period, tasks=list(tasks.values()), time_spent=sheet["time_spent"]
        )
    finally:
        connection.close()


def connected(cfg):
    base, token = os.getenv("TIMESHEET_API_BASE"), os.getenv("TIMESHEET_API_TOKEN")
    if not (base or token):
        return None
    try:
        return api(cfg, base or "", token)
    except (OSError, http.client.HTTPException, KeyError, TypeError, ValueError, AttributeError):
        # Не подменяем сбой старой выгрузкой или пустым табелем.
        print("Не удалось прочитать портал. Согласование отключено, доступен черновик.")
        return dict(source="unavailable", tasks=[])
