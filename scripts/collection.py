"""Локальная история Git. В кэш не попадают пути, имена и адреса авторов."""

import collections
import datetime as dt
import os
import re
import subprocess
from pathlib import Path

KEY = re.compile(r"(?<![A-Za-z0-9])([A-Z][A-Z0-9]*)\s*-\s*(\d+)\b")
KEY_FULL = re.compile(r"([A-Z][A-Z0-9]*-\d+|id:\d+)")
INFRA = re.compile(
    r"(?:development|develop|dev|master|main|production|staging|release|hotfixes)(?:/.*)?$"
)
STASH = re.compile(r"^(?:WIP on |On |index on |untracked files on )")
PRIVATE = re.compile(
    r"https?://\S+|[\w.+-]+@[\w.-]+|/(?:Users|home)/[^/\s]+\S*|[A-Z]:\\Users\\\S+"
    r"|\b(?:bearer\s+|(?:token|password|secret|api[_-]?key)\s*[:=]\s*)\S+"
    r"|\b(?:gh[pousr]_|glpat-|sk-)[\w-]{10,}|\b(?:\d{1,3}\.){3}\d{1,3}\b",
    re.I,
)


def redact(value):
    return " ".join(PRIVATE.sub("[скрыто]", value).split())


def git(repo, *args):
    env = dict(
        os.environ,
        LC_ALL="C",
        GIT_OPTIONAL_LOCKS="0",
        GIT_NO_LAZY_FETCH="1",
        GIT_ALLOW_PROTOCOL="",
        GIT_TERMINAL_PROMPT="0",
    )
    env.pop("TIMESHEET_API_TOKEN", None)
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode:
        raise ValueError(f"Git ({args[0]}). Проверьте путь, доступ и полноту клона.")
    return result.stdout


def author_keys(values):
    if not isinstance(values, list) or any(
        not isinstance(v, str) or not v.strip() or not v.isprintable() for v in values
    ):
        raise ValueError("Поле authors должно быть списком непустых идентификаторов Git или [].")
    return {v.strip().casefold() for v in values}


def check_root(repo):
    base = Path(git(repo, "rev-parse", "--show-toplevel").strip()).resolve()
    if base != repo:
        raise ValueError("Для каждого проекта нужен корень репозитория.")


def configured_author(repo):
    try:
        value = git(repo, "config", "--get", "user.email").strip()
        author_keys([value])
        return value
    except ValueError:
        raise ValueError(
            "Не удалось прочитать Git user.email. Укажите свои идентификаторы в authors."
        ) from None


def identities(repo, authors):
    check_root(repo)
    return author_keys(authors) or author_keys([configured_author(repo)])


def key_of(text):
    m = KEY.search(text)
    return f"{m[1]}-{m[2]}" if m else None


def branch_label(subject):
    match = re.search(r"(?:branch|from) '?([^\s']+)", subject)
    if match:
        name = re.sub("^origin/", "", match[1])
        if not INFRA.fullmatch(name):
            return key_of(name) or "ветка " + redact(name)
    return None


def branch_map(repo, start):
    best = {}
    log = git(repo, "log", "--all", "--merges", f"--since={start}", "--format=%P|%s")
    for line in log.split("\n"):
        if "|" not in line:
            continue
        parents, subject = line.split("|", 1)
        parents = parents.split()
        label = branch_label(subject)
        if len(parents) < 2 or not label:
            continue
        revs = git(repo, "rev-list", "--max-count=151", f"{parents[0]}..{parents[1]}").split()
        if len(revs) <= 150:
            for sha in revs:
                if sha not in best or len(revs) < best[sha][1]:
                    best[sha] = (label, len(revs))
    # Для ещё не слитых веток берём только часть истории вне основной ветки.
    refs = git(repo, "for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads").splitlines()
    heads = dict(line.split() for line in refs)
    base = next(
        (heads[name] for name in ("main", "master", "develop", "development") if name in heads), None
    )
    if base:
        hints = collections.defaultdict(set)
        for name, tip in heads.items():
            label = key_of(name)
            if not label:
                continue
            for sha in git(
                repo, "rev-list", "--first-parent", "--max-count=150", f"{base}..{tip}"
            ).split():
                hints[sha].add(label)
        for sha, labels in hints.items():
            if len(labels) == 1:
                best.setdefault(sha, (next(iter(labels)), 0))
    return best


def collect(cfg):
    tz = dt.timezone(dt.timedelta(hours=cfg["timezone_hours"]))
    start, end = cfg["period"]["from"], cfg["period"]["to"]
    commits, seen = [], set()
    rule = cfg["rules"]["push_move"]
    home = cfg.get("home_author", "").casefold()
    for proj in cfg["projects"]:
        for path in proj["repos"]:
            repo = Path(path).expanduser().resolve()
            selected = identities(repo, cfg["authors"])
            best = branch_map(repo, start)
            # Дата коммитера может измениться при rebase. Сверяем дату автора.
            log = git(
                repo,
                "log",
                "--all",
                "--reflog",
                "-z",
                "--format=%H%x00%ae%x00%aE%x00%an%x00%aN%x00%at%x00%P%x00%s",
            )
            fields = iter(log.split("\0"))
            for sha, raw, mapped, name, canonical, stamp, parents, subject in zip(*[fields] * 8):
                addresses = {raw.casefold(), mapped.casefold()}
                names = {name.casefold(), canonical.casefold()}
                name_only = selected.isdisjoint(addresses)
                if name_only and (not cfg["authors"] or selected.isdisjoint(names)):
                    continue
                if sha in seen or STASH.match(subject):
                    continue
                t = dt.datetime.fromtimestamp(int(stamp), tz)
                date = t.date().isoformat()
                if not start <= date <= end:
                    continue
                seen.add(sha)
                subject = redact(subject)
                merge = len(parents.split()) > 1
                label = key_of(subject) or (branch_label(subject) if merge else None)
                kind = ("merge" if label else "infra") if merge else "commit"
                if not label:
                    label = best.get(sha, ("без задачи · " + sha[:7],))[0]
                c = dict(
                    p=proj["key"], h=sha, d=date, tm=t.strftime("%H:%M"), k=kind, src=label, s=subject
                )
                if name_only:
                    c["name_only"] = True
                if (
                    rule["enabled"]
                    and proj.get("push_move", True)
                    and home in addresses | names
                    and not merge
                ):
                    if "07:00" <= c["tm"] < f"{rule['max_hour']:02d}:00":
                        stat = git(
                            repo,
                            "show",
                            "--no-ext-diff",
                            "--no-textconv",
                            "--shortstat",
                            "--format=",
                            sha,
                        )
                        c["lines"] = sum(
                            int(n) for n in re.findall(r"(\d+) (?:insertion|deletion)", stat)
                        )
                commits.append(c)
    return sorted(commits, key=lambda c: (c["d"], c["tm"], c["h"]))


def detect_moves(commits):
    groups = collections.defaultdict(list)
    for c in commits:
        groups[c["p"], c["d"]].append(c)
    moves = []
    for (project, date), group in groups.items():
        batch = []
        for c in group:
            if c["tm"] < "07:00":
                continue
            if "lines" not in c:
                break
            batch.append(c)
        if batch:
            moves.append(
                dict(
                    p=project,
                    hashes=[c["h"] for c in batch],
                    n=len(batch),
                    lines=sum(c["lines"] for c in batch),
                    first_tm=batch[0]["tm"],
                    **{"from": date},
                )
            )
    return moves
