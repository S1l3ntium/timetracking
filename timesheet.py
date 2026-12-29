#!/usr/bin/env python3
"""Сбор табеля из локальной истории Git. Справка по команде — <команда> --help."""

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import tempfile
import webbrowser
from pathlib import Path

from scripts import approvals, collection, estimate, portal, reports
from scripts import tracker as sources

ROOT = Path(__file__).resolve().parent


def read(path):
    if path.is_symlink():
        raise ValueError(f"Символическая ссылка вместо файла {path.name}.")
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as e:
        raise ValueError(f"Проверьте JSON в {path.name}, строка {e.lineno}.") from None


def write(path, value):
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    if path.is_symlink() or ROOT not in path.resolve().parents:
        raise ValueError("Недопустимый путь для записи.")
    path.parent.mkdir(exist_ok=True, parents=True, mode=0o700)
    with tempfile.NamedTemporaryFile(
        mode="w", dir=path.parent, delete=False, encoding="utf-8", newline=""
    ) as f:
        f.write(value)
    os.replace(f.name, path)


def sample(name):
    return read(ROOT / "templates" / f"{name}.example.json")


def initialize(base, repos):
    cfg = sample("config")
    offset = dt.datetime.now().astimezone().utcoffset()
    if offset is not None:
        cfg["timezone_hours"] = offset.total_seconds() / 3600
    cfg["projects"] = [
        {"key": f"p{i}", "name": f"Проект {i}", "repos": [str(path.resolve())]}
        for i, path in enumerate(repos, 1)
    ]
    for name, value in [("config", cfg), ("mapping", sample("mapping")), ("ru", {})]:
        path = base / f"{name}.json"
        if not path.exists():
            write(path, value)
            print(f"Создан .local/{name}.json")
        elif name == "config":
            print("Существующий .local/config.json сохранён. Добавляйте проекты в projects.")
    print("До сбора проверьте authors в .local/config.json.")
    print(
        "Пустой список берёт user.email каждого репозитория. При смене почты или имени укажите все свои идентификаторы."
    )
    print("Затем выполните python3 timesheet.py doctor")


def import_authors(base, cfg, path, include_current):
    incoming = read(path.expanduser()).get("authors")
    if not collection.author_keys(incoming):
        raise ValueError("Исходный список authors пуст.")
    if include_current:
        for project in cfg["projects"]:
            for repo in project["repos"]:
                root = Path(repo).expanduser().resolve()
                collection.check_root(root)
                incoming.append(collection.configured_author(root))
    keys = collection.author_keys(cfg["authors"])
    added = 0
    for value in incoming:
        key = value.strip().casefold()
        if key not in keys:
            cfg["authors"].append(value.strip())
            keys.add(key)
            added += 1
    if added:
        write(base / "config.json", cfg)
    print(f"Добавлено идентификаторов — {added}. Всего разных — {len(keys)}.")
    print("Проверьте authors в .local/config.json, затем повторите сбор через run.")


def period(cfg, args):
    if bool(args.start) != bool(args.end) or (args.week and args.start):
        raise ValueError("Укажите либо --week, либо обе даты --from и --to.")
    if args.start:
        return {"from": args.start, "to": args.end}
    week = args.week or cfg["period"].get("week")
    if not week:
        return cfg["period"]
    if week not in ("current", "last"):
        raise ValueError("В week допустимы current и last.")
    tz = dt.timezone(dt.timedelta(hours=cfg["timezone_hours"]))
    today = dt.datetime.now(tz).date()
    start = today - dt.timedelta(days=today.weekday() + (7 if week == "last" else 0))
    end = min(start + dt.timedelta(days=4), today)
    return {"from": start.isoformat(), "to": end.isoformat()}


def check(cfg):
    start, end = (dt.date.fromisoformat(cfg["period"][k]) for k in ("from", "to"))
    if end < start:
        raise ValueError("Начало периода позже окончания.")
    dt.timezone(dt.timedelta(hours=cfg["timezone_hours"]))
    keys = set()
    for project in cfg["projects"]:
        key = project["key"]
        if (
            not re.fullmatch("[a-z][a-z0-9_-]*", key)
            or key in keys
            or key
            in "d we norm hol span ot why cs regular tasks carried capped base est all days constructor".split()
        ):
            raise ValueError("Проверьте уникальность и формат ключей проектов. Пример ключа — p1.")
        if not project["repos"] or not isinstance(project["repos"], list):
            raise ValueError("Для каждого проекта нужен список repos.")
        keys.add(key)
    if not keys:
        raise ValueError("Добавьте проекты в .local/config.json. См. README.md.")
    rules = cfg["rules"]

    def half_hours(value):
        return isinstance(value, (int, float)) and 0 <= value <= 24 and value * 2 % 1 == 0

    for name in (
        "day_hours",
        "ramp",
        "lunch",
        "lunch_from",
        "gap",
        "min_ot",
        "weekday_ot_cap",
        "spread_per_day",
    ):
        if not half_hours(rules[name]):
            raise ValueError(f"Проверьте {name}. Шаг часов — 0,5.")
    if rules["day_hours"] < 1 or rules["lunch"] > rules["lunch_from"]:
        raise ValueError("Проверьте длительность рабочего дня и обеда.")
    for name in ("night_until", "late_return_after"):
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", rules[name]):
            raise ValueError(f"Проверьте {name}. Нужен формат ЧЧ:ММ.")
    for days in cfg["calendar"].values():
        for date in days:
            dt.date.fromisoformat(date)
    pm = rules["push_move"]
    if pm["enabled"] and (not cfg.get("home_author", "").strip() or pm["lines_per_hour"] <= 0):
        raise ValueError("Для переноса задайте home_author и положительный lines_per_hour.")
    for targets in cfg["push_spread"].values():
        if not targets or any(not half_hours(h) or not h for _, h in targets):
            raise ValueError("Проверьте часы в push_spread.")
    for e in cfg["manual_estimates"]:
        dt.date.fromisoformat(e["date"])
        if not half_hours(e["hours"]) or e["project"] not in keys or not e["task"].strip():
            raise ValueError("Проверьте manual_estimates. Шаг часов — 0,5.")


def fingerprint(cfg):
    source = {k: cfg.get(k) for k in ("projects", "authors", "timezone_hours", "home_author")}
    source["push_move"] = cfg["rules"]["push_move"]
    return hashlib.sha256(json.dumps(source, sort_keys=True).encode()).hexdigest()


def demo():
    cfg = sample("config")
    cfg["projects"] = [{"key": "web", "name": "Витрина"}, {"key": "api", "name": "Сервис"}]
    cfg["title"] = "Табель по Git · Демо"
    cfg["period"] = {"from": "2026-11-30", "to": "2026-12-06"}
    cfg["manual_estimates"] = [
        dict(
            date="2026-12-03",
            hours=1,
            project="web",
            task="DEMO-2",
            why="Обсуждение сценариев поиска",
        )
    ]
    commits = []
    for i, (day, tm, project, title) in enumerate(
        [
            ("11-30", "10:00", "web", "DEMO-1: Добавлен поиск"),
            ("11-30", "18:00", "api", "DEMO-1: Подключены подсказки"),
            ("12-01", "11:30", "api", "DEMO-2: Обновлены фильтры"),
            ("12-01", "16:00", "web", "DEMO-1: Исправлен сброс строки поиска"),
            ("12-03", "09:30", "web", "DEMO-2: Сохранены выбранные фильтры"),
            ("12-03", "19:30", "web", "DEMO-2: Добавлено пустое состояние"),
            ("12-04", "14:00", "api", "Проверена сортировка"),
            ("12-05", "12:00", "api", "DEMO-2: Исправлен порядок результатов"),
        ]
    ):
        commits.append(
            dict(
                p=project,
                h=f"{i:07d}",
                d="2026-" + day,
                tm=tm,
                k="commit",
                s=title,
                src=collection.key_of(title) or "без задачи",
            )
        )
    tracker = {
        "tasks": [
            dict(id=i, ref=f"DEMO-{i}", title=t, status="В работе")
            for i, t in enumerate(["Поиск", "Фильтры"], 1)
        ],
        "period": cfg["period"],
        "source": "demo",
        "time_spent": [
            {
                "task": {"id": 1},
                "entries": [
                    {
                        "date": "2026-11-30",
                        "attributes": {"time": {"type": "work", "seconds_spent": 28800}},
                    },
                    {
                        "date": "2026-12-01",
                        "attributes": {"time": {"type": "work", "seconds_spent": 1800}},
                    },
                ],
            },
            {"date": "2026-12-02", "attributes": {"time": {"type": "work", "seconds_spent": 7200}}},
        ],
    }
    return cfg, commits, tracker


def generate(base, cfg, mapping, commits, tracker, ru, selection=None):
    work, out = base / "work", base / "out"
    data = estimate.build(cfg, commits, collection.detect_moves(commits), mapping)
    entries, missing = reports.enrich(data, mapping, tracker, ru)
    data["demo"] = base.name == ".demo"
    data["rules"] = {
        key: cfg["rules"][key]
        for key in (
            "ramp",
            "lunch",
            "lunch_from",
            "weekday_ot_cap",
            "fill_norm",
            "spread_long_days",
        )
    }
    data["rules"]["push_move"] = {"enabled": cfg["rules"]["push_move"]["enabled"]}
    sheet = tracker if tracker and "time_spent" in tracker else None
    path = base / "timesheet.json"
    if not data["demo"] and tracker is not None and tracker.get("source") == "unavailable":
        sheet = None
    elif not data["demo"] and sheet is None and path.exists():
        sheet = read(path)
    comments_path = base / "comments.json"
    comments = read(comments_path) if not data["demo"] and comments_path.exists() else {}
    approvals.apply_comments(entries, comments)
    tz = dt.timezone(dt.timedelta(hours=cfg["timezone_hours"]))
    portal.check(data, entries, tracker, sheet, dt.datetime.now(tz).date().isoformat())
    review = approvals.snapshot(data, entries, tracker, sheet, comments)
    if selection:
        if read(work / "review.json") != review:
            raise ValueError("Данные изменились. Обновите отчёт и повторите согласование.")
        plan = approvals.select(review, selection.batch, selection.rows)
        suffix = approvals.digest(plan)
        script = approvals.import_script(plan)
        write(out / f"approved-{suffix}.json", plan)
        print(f"Выбрано строк — {len(plan['rows'])}. Файл .local/out/approved-{suffix}.json")
        if script:
            write(out / f"import-{suffix}.js", script)
            print(f"Для ручного запуска в портале — .local/out/import-{suffix}.js")
        else:
            print("Для импорта скриптом нужна свежая выгрузка с привязкой к профилю.")
        print("Ничего не отправлено.")
        return None
    data["review"] = review
    weeks = dict(reports.drafts(data, entries))
    page = reports.render(cfg, data)
    translations = work / "need_ru.json"
    previous = read(translations) if translations.exists() else {}
    for key, value in previous.items():
        if value.strip() and key not in ru:
            missing[key] = value
    write(translations, missing)
    write(work / "review.json", review)
    write(work / "data.json", data)
    write(out / "report.html", page)
    write(out / "timesheet.csv", reports.csv_text(data, entries))
    for week, text in weeks.items():
        write(out / "weeks" / f"{week}.md", text)
    # Только текущие недели из manifest относятся к последнему запуску.
    write(out / "weeks" / "index.json", list(weeks))
    regular = sum(e["h"] for e in entries if not e["ot"])
    overtime = sum(e["h"] for e in entries if e["ot"])
    print(f"Оценка — {estimate.num(regular)} ч в норме и {estimate.num(overtime)} ч сверхурочно.")
    print(f"На сверку — {len(data['issues'])}. Переводов в очереди — {len(missing)}.")
    print(f"{base.name}/out/report.html · {base.name}/out/timesheet.csv")
    print("Черновики недель — " + (", ".join(weeks) or "нет записей"))
    return out / "report.html"


def load_tracker(base, cfg, source, args):
    """Текущий сбор связан со своей сверкой. Новый collect сбрасывает данные вкладки."""
    if getattr(args, "portal_stdin", False):
        try:
            incoming = json.load(sys.stdin)
        except json.JSONDecodeError:
            raise ValueError("Не удалось разобрать данные сверки.") from None
        source["browser"] = sources.browser(incoming, cfg["period"])
        write(base / "work/source.json", source)
    if "browser" in source:
        return source["browser"]
    live = sources.connected(cfg)
    if live is not None:
        return live
    if cfg.get("tracker_export"):
        path = base / Path(cfg["tracker_export"]).expanduser()
        if path.exists():
            return read(path)
    return None


def main():
    os.umask(0o077)
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="подготовить локальные настройки без перезаписи")
    init.add_argument(
        "--repo",
        metavar="PATH",
        action="append",
        default=[],
        type=Path,
        help="корень репозитория, можно указать несколько раз",
    )
    approved = sub.add_parser("approved", help="проверить выбранные строки и сохранить их локально")
    approved.add_argument("--batch", required=True, help="версия отчёта")
    approved.add_argument("--rows", required=True, help="номера через запятую")
    authors = sub.add_parser("authors", help="добавить только список авторов из прежнего конфига")
    authors.add_argument("--from-config", type=Path, required=True, metavar="PATH")
    authors.add_argument(
        "--include-current",
        action="store_true",
        help="также добавить user.email настроенных репозиториев",
    )
    for name, help_text in [
        ("demo", "посмотреть пример без чтения рабочих данных"),
        ("run", "собрать коммиты и сформировать отчёты"),
        ("collect", "обновить локальную историю и список без ключей"),
        ("build", "пересчитать отчёты из последнего сбора"),
        ("unmapped", "обновить список коммитов без ключа задачи"),
        ("ru-merge", "сохранить заполненные переводы в локальный словарь"),
        ("doctor", "проверить настройки, проекты и фильтр авторов без записи"),
    ]:
        p = sub.add_parser(name, help=help_text)
        if name in ("run", "collect"):
            p.add_argument("--week", choices=["current", "last"], help="рабочая неделя")
            p.add_argument("--from", dest="start", metavar="YYYY-MM-DD")
            p.add_argument("--to", dest="end", metavar="YYYY-MM-DD")
        if name in ("run", "build", "demo"):
            p.add_argument("--open", action="store_true", help="открыть отчёт в браузере")
        if name in ("run", "build"):
            p.add_argument(
                "--portal-stdin",
                action="store_true",
                help="принять сверенные данные открытого портала от Codex",
            )
        if name == "run":
            p.add_argument(
                "--repo",
                action="append",
                type=Path,
                help="на первом запуске настроить эти репозитории и авторов Git",
            )
    args = cli.parse_args()
    base = ROOT / (".demo" if args.command == "demo" else ".local")
    if any(p.is_symlink() for p in [base, base / "work", base / "out", base / "out/weeks"]):
        raise ValueError("Используйте обычные каталоги для локальных данных.")
    if args.command == "init":
        return initialize(base, args.repo)
    if args.command == "demo":
        cfg, commits, tracker = demo()
        mapping, ru = sample("mapping"), {}
    else:
        repos = getattr(args, "repo", None)
        if repos and not (base / "config.json").exists():
            for repo in repos:
                collection.check_root(repo.expanduser().resolve())
            initialize(base, [repo.expanduser() for repo in repos])
        if not (base / "config.json").exists():
            raise ValueError("Сначала выполните python3 timesheet.py init --repo ПУТЬ")
        cfg = read(base / "config.json")
        if repos and {repo.expanduser().resolve() for repo in repos} != {
            Path(repo).expanduser().resolve()
            for project in cfg["projects"]
            for repo in project["repos"]
        }:
            raise ValueError("Выбранные проекты отличаются от настройки. Сбор отменён.")
        if args.command == "authors":
            return import_authors(base, cfg, args.from_config, args.include_current)
        mapping = {**sample("mapping"), **read(base / "mapping.json")}
        ru = read(base / "ru.json")
        work = base / "work"
        if args.command == "ru-merge":
            added = {k: v.strip() for k, v in read(work / "need_ru.json").items() if v.strip()}
            write(base / "ru.json", {**ru, **added})
            print(f"Сохранено переводов — {len(added)}. Запустите python3 timesheet.py build")
            return
        if args.command == "doctor":
            args.week = args.start = args.end = None
        fresh = args.command in ("collect", "run", "doctor")
        if fresh:
            cfg["period"] = period(cfg, args)
        else:
            if not (work / "source.json").exists():
                raise ValueError("Сначала выполните python3 timesheet.py collect")
            source = read(work / "source.json")
            if fingerprint(cfg) != source["fingerprint"]:
                raise ValueError("Источники изменились. Повторите collect или run.")
            cfg["period"] = source["period"]
        check(cfg)
        print(
            f"Период {cfg['period']['from']} — {cfg['period']['to']}, UTC{cfg['timezone_hours']:+g}"
        )
        if args.command == "doctor":
            addresses = set()
            for p in cfg["projects"]:
                for path in p["repos"]:
                    addresses.update(
                        collection.identities(Path(path).expanduser().resolve(), cfg["authors"])
                    )
            if cfg["authors"]:
                print("Авторы — только идентификаторы из authors для всех проектов.")
            else:
                print("Авторы — текущий user.email каждого репозитория.")
                print(
                    "Если почта менялась, укажите все свои адреса в authors в .local/config.json."
                )
            print(f"Разных идентификаторов — {len(addresses)}. Проектов — {len(cfg['projects'])}.")
            return
        if fresh:
            commits = collection.collect(cfg)
            write(work / "commits.json", commits)
            write(work / "moves.json", collection.detect_moves(commits))
            source = dict(period=cfg["period"], fingerprint=fingerprint(cfg))
            write(work / "source.json", source)
        else:
            commits = read(work / "commits.json")
        if args.command == "approved":
            tracker = load_tracker(base, cfg, source, args)
            return generate(base, cfg, mapping, commits, tracker, ru, args)
        print(f"Коммитов — {len(commits)}.")
        by_name = sum(bool(c.get("name_only")) for c in commits)
        if by_name:
            print(f"Совпали только по имени — {by_name}. Сверьте авторство в отчёте.")
        if not commits:
            print("Проверьте даты и поле authors в .local/config.json.")
        write(work / "unmapped.md", reports.unmapped(commits, mapping))
        if args.command in ("collect", "unmapped"):
            return
        tracker = load_tracker(base, cfg, source, args)
    page = generate(base, cfg, mapping, commits, tracker, ru)
    if args.open:
        webbrowser.open(page.as_uri())


if __name__ == "__main__":
    try:
        main()
    except OSError as e:
        sys.exit(
            f"Не удалось прочитать или записать файл. Проверьте доступ и настройки ({e.errno})."
        )
    except (KeyError, TypeError, AttributeError, re.error, IndexError) as e:
        sys.exit(
            f"Ошибка формата настроек или выгрузки ({type(e).__name__}). Сверьте с templates/."
        )
    except ValueError as e:
        sys.exit(f"Ошибка. {e}")
