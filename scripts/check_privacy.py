#!/usr/bin/env python3
"""Проверка рабочей копии и индекса Git без печати найденных значений."""

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRIVATE_DIRS = {".local", ".demo", "reports", "work", "out", "archive", "архив"}
PRIVATE_FILES = {
    "config.json",
    "mapping.json",
    "ru.json",
    "report.html",
    "report.md",
    "evidence.md",
    "timesheet.json",
    "commits.json",
    "need_ru.json",
    "moves.json",
    "data.json",
    "unmapped.md",
}
SIGNALS = {
    "путь к профилю": re.compile(r"/(?:Users|home)/[\w.-]+/|[A-Z]:\\Users\\[^\\]+\\"),
    "адрес почты": re.compile(r"[\w.+-]+@(?!example\.(?:invalid|com)\b)[\w.-]+\.[a-z]{2,}", re.I),
    "похожее на ключ значение": re.compile(
        r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----|(?:glpat-|gh[pousr]_|sk-)[\w-]{16,}|"
        r"Bearer\s+[\w.-]{16,}|https?://[^\s/]+:[^\s/]+@",
        re.I,
    ),
}


def risk(name, raw):
    path = Path(name)
    if (
        path.parts[0] in PRIVATE_DIRS
        or path.name.startswith((".env", "tracker-tasks"))
        or (path.name in PRIVATE_FILES and name != "templates/report.md")
        or path.suffix in (".csv", ".zip", ".xlsx", ".log", ".jsonl")
    ):
        return "частный файл"
    try:
        content = raw.decode("utf-8")
    except UnicodeDecodeError:
        return "двоичный файл"
    return next((label for label, pattern in SIGNALS.items() if pattern.search(content)), None)


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, stderr=subprocess.DEVNULL)


def main():
    problems = []
    for tree, args in [
        ("индекс", ("diff", "--cached", "--name-only", "--diff-filter=ACMR")),
        ("рабочая копия", ("ls-files", "--cached", "--others", "--exclude-standard")),
    ]:
        for name in git(*args, "-z").decode().strip("\0").split("\0"):
            if not name:
                continue
            path = ROOT / name
            if tree == "индекс":
                raw = git("show", ":" + name)
            elif path.is_symlink():
                problems.append((tree, "символическая ссылка"))
                continue
            elif path.is_file():
                raw = path.read_bytes()
            else:
                continue
            reason = risk(name, raw)
            if reason:
                problems.append((tree, reason))
    if problems:
        for tree, reason in problems:
            print(f"Проверьте {tree} — {reason}.")
        sys.exit(1)
    print("Признаки личных файлов, путей, почты и известных форматов ключей не найдены.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.CalledProcessError):
        sys.exit("Не удалось проверить все файлы Git.")
