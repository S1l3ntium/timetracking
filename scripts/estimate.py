"""Расчёт сессий и распределение оценок. Адаптировано из «Табеля из git»."""

import collections
import datetime as dt
import re

from .collection import KEY_FULL

W = {"commit": 1.0, "merge": 0.3, "infra": 0.1}


def d2s(d):
    return d.isoformat()


def s2d(s):
    return dt.date.fromisoformat(s)


def dm(s):
    return f"{s[8:]}.{s[5:7]}"


def num(x):
    return f"{x:g}".replace(".", ",")


def mins(tm):
    return int(tm[:2]) * 60 + int(tm[3:])


def hm(m):
    return f"{int(m // 60) % 24:02d}:{int(m % 60):02d}"


def r05(x):
    return round(x * 2) / 2


def apply_mapping(c, M):
    h7 = c["h"][:7]
    rules = M.get("rules", {}).get(c["p"], [])
    if c["h"] in M.get("commits", {}):
        task, conf, why = M["commits"][c["h"]]
    elif c["k"] == "infra":
        task, conf, why = M["infra_label"], "high", "слияние веток"
    elif h7 in M.get("commits", {}):
        task, conf, why = M["commits"][h7]
    elif KEY_FULL.fullmatch(c["src"]):
        task, conf, why = c["src"], "key", "ключ в коммите или ветке"
    elif c["src"] in M.get("branches", {}):
        task, conf, why = M["branches"][c["src"]]
    else:
        task, conf, why = c["src"], "", ""
        for rx, ref, cf, wy in rules:
            if re.search(rx, c["s"], re.I):
                task, conf, why = ref, cf, wy
                break
    task = M.get("aliases", {}).get(task, task)
    for previous, start, end, new, reason in M.get("remaps", []):
        if task == previous and start <= c["d"] <= end:
            return new, "high", reason
    return task, conf, why


def calendar(cfg):
    cal = cfg.get("calendar", {})
    hol = cal.get("holidays", {})
    short = set(cal.get("short_days", []))
    extra = set(cal.get("working_weekends", []))
    hours = cfg["rules"]["day_hours"]
    out = []
    d = s2d(cfg["period"]["from"])
    while d <= s2d(cfg["period"]["to"]):
        k = d2s(d)
        working = (d.weekday() < 5 and k not in hol) or k in extra
        norm = 0 if not working else (hours - 1 if k in short else hours)
        out.append((k, not working, norm, hol.get(k, "")))
        d += dt.timedelta(1)
    return out


def split(total, w, step=0.5):
    if total <= 0 or not w:
        return {}
    s = sum(w.values())
    units = round(total / step)
    raw = {k: v / s * units for k, v in w.items()}
    fl = {k: int(v) for k, v in raw.items()}
    for k in sorted(raw, key=lambda k: raw[k] - fl[k], reverse=True)[: units - sum(fl.values())]:
        fl[k] += 1
    return {k: v * step for k, v in fl.items() if v}


def weights(cs):
    w = collections.defaultdict(float)
    for c in cs:
        w[(c["p"], c["task"])] += W[c["k"]]
    return w


def sessions(cs, R):
    night = mins(R["night_until"])
    late = mins(R["late_return_after"])
    groups = []
    for part in ([c for c in cs if mins(c["tm"]) < night], [c for c in cs if mins(c["tm"]) >= night]):
        for t in sorted(mins(c["tm"]) for c in part):
            if (
                groups
                and groups[-1][2] == (t < night)
                and not (t >= late and t - groups[-1][1] > R["gap"] * 60)
            ):
                groups[-1][1] = t
            else:
                groups.append([t, t, t < night])
    out = []
    for a, b, n in groups:
        s = max(out[-1][1] if out else 0, a - R["ramp"] * 60)
        out.append((s, b, (b - s) / 60, n))
    return out


def build(cfg, commits, moves, M):
    R = cfg["rules"]
    for c in commits:
        c["task"], c["conf"], c["why"] = apply_mapping(c, M)
    H = {c["h"]: c for c in commits}
    PR = [p["key"] for p in cfg["projects"]]
    cal = calendar(cfg)
    calmap = {k: (we, norm, hol) for k, we, norm, hol in cal}
    pm = R["push_move"]
    spread_cfg = cfg.get("push_spread", {})
    EST, moved_in, moved = [], collections.defaultdict(list), set()
    for m in moves:
        if not pm["enabled"] or m["lines"] < pm["min_lines"]:
            continue
        cs = [H[h] for h in m["hashes"] if h in H]
        if not cs:
            continue

        w = collections.defaultdict(float)
        for c in cs:
            w[(c["p"], c["task"])] += 1
        sp = [[k[0], k[1], v] for k, v in w.items()]
        stamp = dm(m["from"])
        if m["from"] in spread_cfg:
            targets = [tuple(x) for x in spread_cfg[m["from"]]]
            why = f"пачка из {m['n']} коммит. {stamp} в {m['first_tm']}, ≈{m['lines']} строк — разнесена вручную"
        else:
            prev = d2s(s2d(m["from"]) - dt.timedelta(1))
            we = calmap.get(prev, (True, 0, ""))[0]
            h = min(
                pm["cap_weekend"] if we else pm["cap_weekday"],
                max(1, r05(1 + m["lines"] / pm["lines_per_hour"])),
            )
            targets = [(prev, h)]
            why = f"{m['n']} коммит. запушено утром {stamp} в {m['first_tm']}, {m['lines']} строк"
        if any(t not in calmap for t, _ in targets):
            continue
        moved.update(c["h"] for c in cs)
        for t, h in targets:
            EST.append(
                {
                    "id": f"{t}-{m['p']}-{m['from']}",
                    "d": t,
                    "h": h,
                    "kind": "push",
                    "why": why,
                    "split": sp,
                }
            )
            for c in cs:
                moved_in[t].append(dict(c, tm=f"{stamp} {c['tm']}"))
    for e in cfg.get("manual_estimates", []):
        if e["date"] not in calmap:
            continue
        EST.append(
            {
                "id": f"{e['date']}-manual-{len(EST)}",
                "d": e["date"],
                "h": e["hours"],
                "kind": "manual",
                "why": e.get("why", "вручную"),
                "split": [[e["project"], M.get("aliases", {}).get(e["task"], e["task"]), 1]],
            }
        )
    byd = collections.defaultdict(list)
    for c in commits:
        if c["h"] not in moved:
            byd[c["d"]].append(c)
    days = []
    for k, we, norm, hol in cal:
        cs = sorted(byd.get(k, []), key=lambda c: c["tm"])
        ss = sessions(cs, R)
        day = [x for x in ss if not x[3]]
        extra = [x for x in ss if x not in day[:1]]
        main = (day[0][2] - (R["lunch"] if day[0][2] >= R["lunch_from"] else 0)) if day else 0
        worked = main + sum(x[2] for x in extra)
        if R["fill_norm"] and not we and day:
            worked = max(norm, main) + sum(x[2] for x in extra)
        ot = r05(max(0, worked - norm)) if ss else 0
        regular = min(norm, max(0, r05(worked)))
        if not we and ot < R["min_ot"]:
            ot = 0
        span = " + ".join(f"{hm(a)}–{hm(b)}" for a, b, _, _n in ss)
        why = ""
        if ss:
            why = f"коммиты {span}" + (f" ≈ {num(round(worked, 1))} ч" if ot else "")
            if day and day[0][2] >= R["lunch_from"]:
                why += f", минус {num(R['lunch'])} ч обеда"
            if ot:
                why += ", нерабочий день" if we else f", сверх {num(norm)} ч"
            if len(ss) > 1 and not we:
                why += "; отдельная вечерняя или ночная сессия"
        rec = {
            "d": k,
            "we": we,
            "norm": norm,
            "hol": hol,
            "span": span,
            "ot": ot,
            "why": why,
            "cs": cs,
            "regular": regular,
        }
        for p in PR:
            v = [c for c in cs if c["p"] == p]
            rec[p] = {"n": len(v), "f": v[0]["tm"] if v else "", "l": v[-1]["tm"] if v else ""}
        days.append(rec)
    prev_reg = None
    for i, d in enumerate(days):
        cs, norm = d["cs"], d["norm"]
        carried = False
        only_infra = bool(cs) and all(c["k"] == "infra" for c in cs)
        if R["fill_norm"] and only_infra and norm and prev_reg:
            w = collections.defaultdict(float, prev_reg)
            for c in cs:
                w[(c["p"], c["task"])] += 0.5 / len(cs)
            reg, ot = split(norm, w), split(d["ot"], weights(cs))
            carried = True
        elif cs:
            norm = d["regular"]
            if d["ot"] and norm:
                night = R["night_until"]
                day_cs = [c for c in cs if c["tm"] >= night]
                end = max(mins(c["tm"]) for c in day_cs) if day_cs else max(mins(c["tm"]) for c in cs)
                late = [c for c in day_cs if mins(c["tm"]) >= end - (d["ot"] + R["ramp"]) * 60] + [
                    c for c in cs if c["tm"] < night
                ]
                ot = split(d["ot"], weights(late or cs))
                reg = split(norm, weights(cs))
            elif not norm:
                ot, reg = split(d["ot"], weights(cs)), {}
            else:
                ot, reg = {}, split(norm, weights(cs))
            if norm:
                prev_reg = reg
        elif R["fill_norm"] and norm:
            carried = True
            src = prev_reg
            if src is None:
                nxt = next((x for x in days[i + 1 :] if x["norm"] and x["cs"]), None)
                src = weights(nxt["cs"]) if nxt else {}
            reg, ot = split(norm, src), {}
        else:
            reg, ot = {}, {}
        mi = moved_in.get(d["d"], [])
        keys = set(reg) | set(ot) | {(c["p"], c["task"]) for c in cs + mi}
        d["tasks"] = [
            {
                "p": k[0],
                "task": k[1],
                "name_only": any(c.get("name_only") for c in cs + mi if (c["p"], c["task"]) == k),
                "reg": reg.get(k, 0),
                "ot": ot.get(k, 0),
                "c": [
                    [c["tm"], c["s"], c["k"], c.get("conf", ""), c.get("why", ""), c.get("src", "")]
                    for c in cs + mi
                    if (c["p"], c["task"]) == k
                ],
            }
            for k in sorted(keys)
        ]
        d["carried"] = carried
        del d["cs"]
    post_process(cfg, days, EST)
    hours = {p: [0] * 24 for p in PR}
    for c in commits:
        hours[c["p"]][int(c["tm"][:2])] += 1
    data = {
        "projects": [{"key": p["key"], "name": p["name"]} for p in cfg["projects"]],
        "period": cfg["period"],
        "days": days,
        "hours": hours,
        "est": EST,
        "timezone": f"UTC{cfg['timezone_hours']:+g}",
        "infraTask": M.get("aliases", {}).get(M["infra_label"], M["infra_label"]),
    }
    return data


def merge_rows(d):
    merged = {}
    for r in d["tasks"]:
        key = (r["p"], r["task"])
        if key in merged:
            m = merged[key]
            m["reg"] += r["reg"]
            m["ot"] += r["ot"]
            m["c"] += r["c"]
        else:
            merged[key] = r
    d["tasks"] = sorted(merged.values(), key=lambda r: -(r["reg"] + r["ot"]))


def post_process(cfg, days, EST):
    R = cfg["rules"]
    cap = R["weekday_ot_cap"]
    est_on = collections.defaultdict(float)
    for e in EST:
        available = max(0, cap - est_on[e["d"]])
        if not cfg_we(days, e["d"]) and e["h"] > available:
            e["why"] += f" · из {num(e['h'])} ч учтено {num(available)} ч по лимиту"
            e["h"] = available
        e["h0"] = e["h"]
        est_on[e["d"]] += e["h"]
    idx = {d["d"]: i for i, d in enumerate(days)}
    for d in days:
        recount(d)
    for d in days:
        if d["we"]:
            continue
        excess = d["ot"] - max(0, cap - est_on[d["d"]])
        if excess <= 0:
            continue
        rows = [r for r in d["tasks"] if r["ot"] > 0]
        tot = sum(r["ot"] for r in rows)
        units = round(excess * 2)
        raw = [r["ot"] / tot * units for r in rows]
        fl = [int(x) for x in raw]
        for i in sorted(range(len(rows)), key=lambda i: fl[i] - raw[i])[: units - sum(fl)]:
            fl[i] += 1
        pieces = []
        for r, u in zip(rows, fl):
            u = min(u, round(r["ot"] * 2))
            if u:
                r["ot"] -= u / 2
                pieces.append([r["p"], r["task"], u / 2])
        recount(d)
        placed = 0.0
        got = collections.defaultdict(float)
        if R["spread_long_days"]:
            i0 = idx[d["d"]]
            cands = sorted(
                [
                    j
                    for j in range(max(0, i0 - 5), min(len(days), i0 + 6))
                    if j != i0 and not days[j]["we"]
                ],
                key=lambda j: (abs(j - i0), j),
            )
            for j in cands:
                t = days[j]
                give = R.get("spread_per_day", 2)
                while give >= 0.5 and pieces:
                    pc = pieces[0]
                    donors = [
                        r
                        for r in t["tasks"]
                        if r["reg"] >= 0.5 and not (r["p"] == pc[0] and r["task"] == pc[1])
                    ]
                    if not donors:
                        break
                    max(donors, key=lambda r: r["reg"])["reg"] -= 0.5
                    row = next((r for r in t["tasks"] if r["p"] == pc[0] and r["task"] == pc[1]), None)
                    if not row:
                        row = {"p": pc[0], "task": pc[1], "reg": 0, "ot": 0, "c": []}
                        t["tasks"].append(row)
                    row["reg"] += 0.5
                    pc[2] -= 0.5
                    give -= 0.5
                    placed += 0.5
                    got[t["d"]] += 0.5
                    if pc[2] < 0.5:
                        pieces.pop(0)
                t["tasks"] = [r for r in t["tasks"] if r["reg"] or r["ot"] or r["c"]]
                if not pieces:
                    break
        dropped = sum(p[2] for p in pieces)
        for k, v in got.items():
            t = days[idx[k]]
            t["carried"] = True
            t["why"] = (
                t["why"] + "; " if t["why"] else ""
            ) + f"в норму дня включено {num(v)} ч работы с длинного дня {dm(d['d'])}"
        d["why"] += (
            f"; переработка ограничена {num(cap)} ч"
            + (f", {num(placed)} ч учтено в норме соседних дней" if placed else "")
            + (f", {num(dropped)} ч не учтено" if dropped else "")
        )
        d["capped"] = True
    for d in days:
        merge_rows(d)
        recount(d)


def cfg_we(days, k):
    for d in days:
        if d["d"] == k:
            return d["we"]
    return True


def recount(d):
    d["ot"] = sum(r["ot"] for r in d["tasks"])
    for k, v in list(d.items()):
        if isinstance(v, dict) and "n" in v:
            v["ot"] = sum(r["ot"] for r in d["tasks"] if r["p"] == k)
            v["h"] = sum(r["reg"] + r["ot"] for r in d["tasks"] if r["p"] == k)
