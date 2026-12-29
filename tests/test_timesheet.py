import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts import collection, estimate, portal, reports, validate
from timesheet import demo, sample

ROOT = Path(__file__).resolve().parents[1]


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "tool"
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.local = self.root / ".local"
        for folder in ("templates", "scripts", "tracker"):
            shutil.copytree(ROOT / folder, self.root / folder)
        for file in ("timesheet.py", ".gitignore"):
            shutil.copyfile(ROOT / file, self.root / file)
        self.git("init", "-q")
        self.git("config", "user.email", "dev@example.invalid")
        self.git("config", "user.name", "Example")
        self.git("config", "commit.gpgsign", "false")

    def git(self, *args, env=None):
        subprocess.run(["git", *args], cwd=self.repo, check=True, env=env, capture_output=True)

    def commit(self, subject, day="2026-11-30T22:30:00+00:00", email="dev@example.invalid"):
        self.git(
            "commit",
            "-qm",
            subject,
            "--allow-empty",
            env=dict(
                os.environ,
                GIT_AUTHOR_EMAIL=email,
                GIT_AUTHOR_DATE=day,
                GIT_COMMITTER_DATE="2027-03-05T09:00:00+00:00",
            ),
        )

    def cli(self, *args, ok=True, portal_input=None):
        result = subprocess.run(
            [sys.executable, "timesheet.py", *args],
            cwd=self.root,
            env={
                **os.environ,
                "TZ": "Europe/Moscow",
                "TIMESHEET_API_BASE": "",
                "TIMESHEET_API_TOKEN": "",
            },
            input=json.dumps(portal_input) if portal_input is not None else None,
            text=True,
            capture_output=True,
            encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0 if ok else 1, result.stderr)
        return result.stdout + result.stderr

    def setup_config(self):
        self.cli("init", "--repo", str(self.repo))
        self.cli("doctor")
        return self.local / "config.json"

    def test_author_selection_and_private_diagnostics(self):
        self.assertIn("authors", self.cli("init", "--repo", str(self.repo)))
        auto = self.cli("doctor")
        self.assertIn("user.email", auto)
        self.assertNotIn("@", auto)
        self.commit("WEB-1: Исправлен фильтр")
        self.commit("WEB-2: Обновлена сетка", email="old@example.invalid")
        self.commit("WEB-3: Чужой коммит", email="other@example.invalid")
        path = self.local / "config.json"
        cfg = json.loads(path.read_text())
        for authors, expected in [
            ([], ["WEB-1"]),
            (["old@example.invalid"], ["WEB-2"]),
            (["old@example.invalid", "dev@example.invalid"], ["WEB-1", "WEB-2"]),
        ]:
            with self.subTest(size=len(authors)):
                cfg["authors"] = authors
                path.write_text(json.dumps(cfg))
                output = self.cli("doctor")
                self.assertNotIn("@", output)
                self.assertIn(f"Разных идентификаторов — {len(expected)}", output)
                if authors:
                    self.assertIn("только идентификаторы из authors", output)
                self.cli("collect", "--from", "2026-12-01", "--to", "2026-12-01")
                rows = json.loads((self.local / "work/commits.json").read_text())
                self.assertEqual(sorted(row["src"] for row in rows), expected)
        cfg["authors"] = ["  "]
        path.write_text(json.dumps(cfg))
        self.assertIn("authors", self.cli("doctor", ok=False))

    def test_import_keeps_current_author_when_requested(self):
        self.git("config", "user.email", "current-id")
        config = self.setup_config()
        legacy = self.base / "legacy.json"
        legacy.write_text(json.dumps({"authors": ["older-id"]}))
        args = ["authors", "--from-config", str(legacy), "--include-current"]
        self.assertNotIn("current-id", self.cli(*args))
        self.assertIn("Добавлено идентификаторов — 0", self.cli(*args))
        self.assertEqual(json.loads(config.read_text())["authors"], ["older-id", "current-id"])
        self.assertEqual(json.loads(legacy.read_text())["authors"], ["older-id"])

    def test_legacy_authors_import_no_personal_metadata(self):
        self.git("config", "user.email", "local-login")
        self.commit("WEB-1: Обновлён поиск", email="local-login")
        self.commit("WEB-2: Новая задача", email="alias@example.invalid")
        config = self.setup_config()
        before = json.loads(config.read_text())
        legacy = self.base / "legacy.json"
        legacy.write_text(
            json.dumps(
                {
                    "authors": ["local-login", "Example", "EXAMPLE"],
                    "projects": [{"name": "private project"}],
                    "title": "private title",
                }
            )
        )
        self.cli("collect", "--from", "2026-12-01", "--to", "2026-12-01")
        self.assertEqual(len(json.loads((self.local / "work/commits.json").read_text())), 1)
        output = self.cli("authors", "--from-config", str(legacy))
        self.assertNotIn("local-login", output)
        self.assertIn(
            "Добавлено идентификаторов — 0", self.cli("authors", "--from-config", str(legacy))
        )
        self.assertEqual(
            json.loads(config.read_text()), {**before, "authors": ["local-login", "Example"]}
        )
        self.cli("run", "--from", "2026-12-01", "--to", "2026-12-01")
        commits = json.loads((self.local / "work/commits.json").read_text())
        self.assertEqual(len(commits), 2)
        self.assertEqual(sum(bool(c.get("name_only")) for c in commits), 1)
        report = (self.local / "out/report.html").read_text()
        self.assertIn("Автор совпал только по имени", report)
        for value in ["local-login", "alias@example.invalid", "Example", "private project"]:
            self.assertNotIn(value, report + str(commits))

    def test_approved_rows_are_exact_and_bound_to_review(self):
        self.commit("APP-1: Обновлён поиск")
        self.commit("APP-2: Обновлена форма")
        self.setup_config()
        tracker = {
            "tasks": [
                {"id": 1, "ref": "APP-1", "title": "Поиск"},
                {"id": 2, "ref": "APP-2", "title": "Форма"},
            ],
            "time_spent": [],
            "binding": {"nonce": "demo", "proof": "test"},
        }
        (self.local / "tracker-tasks.json").write_text(json.dumps(tracker))
        comments = {
            "2026-12-01|APP-1|reg": "Исправлено отображение результатов.",
            "2026-12-01|APP-2|reg": "Добавлена форма.",
        }
        path = self.local / "comments.json"
        path.write_text(json.dumps(comments))
        self.cli("run", "--from", "2026-12-01", "--to", "2026-12-01")
        snapshot = json.loads((self.local / "work/review.json").read_text())
        self.assertEqual(len(snapshot["rows"]), 2)
        cmd = ("approved", "--batch", snapshot["batch"], "--rows")
        for numbers in ["", "0", "1,1", "1,3", "*", "1,"]:
            self.cli(*cmd, numbers, ok=False)
        self.cli(*cmd, "1")
        plan = json.loads(next((self.local / "out").glob("approved-*.json")).read_text())
        self.assertEqual([r["ref"] for r in plan["rows"]], ["APP-1"])
        script = next((self.local / "out").glob("import-*.js")).read_text()
        self.assertIn("Исправлено отображение результатов.", script)
        self.assertNotIn("Добавлена форма.", script)
        self.assertNotIn("/* APPROVED_PLAN */", script)
        comments["2026-12-01|APP-1|reg"] = "Изменён комментарий."
        path.write_text(json.dumps(comments))
        self.cli(*cmd, "1", ok=False)
        self.cli("build")
        self.cli(*cmd, "1", ok=False)

    def test_first_run_browser_and_changed_ledger(self):
        self.commit("APP-1: Обновлены фильтры")
        period = {"from": "2026-12-01", "to": "2026-12-02"}
        self.cli("run", "--repo", str(self.repo), "--from", period["from"], "--to", period["to"])
        snapshot = self.local / "work/review.json"
        (self.local / "comments.json").write_text(
            json.dumps({"2026-12-01|APP-1|reg": "Обновлены фильтры."})
        )
        self.cli("build")
        unavailable = json.loads(snapshot.read_text())
        self.assertFalse(unavailable["checked"])
        self.assertIsNone(unavailable["days"][0]["seconds"])
        self.assertTrue(unavailable["rows"][0]["reason"])
        self.cli("approved", "--batch", unavailable["batch"], "--rows", "1", ok=False)
        source = {
            "period": period,
            "tasks": [dict(ref="APP-1", title="Фильтры", employee="private")],
            "days": {"2026-12-01": dict(seconds=0, event=False)},
        }
        self.cli("build", "--portal-stdin", portal_input=source)
        clean = json.loads(snapshot.read_text())
        self.assertEqual(clean["source"], "browser")
        self.assertEqual(clean["days"][0]["seconds"], 0)
        self.assertIsNone(clean["days"][1]["seconds"])
        self.assertEqual(clean["rows"][0]["reason"], "")
        self.assertNotIn("private", (self.local / "work/source.json").read_text())
        self.cli("build")
        self.assertEqual(clean, json.loads(snapshot.read_text()))
        self.cli("approved", "--batch", clean["batch"], "--rows", "1")
        self.assertFalse(list((self.local / "out").glob("import-*.js")))
        source["days"]["2026-12-01"].update(
            seconds=900, entries=[dict(seconds=900, ref="APP-1", comment="private")]
        )
        self.cli("build", "--portal-stdin", portal_input=source)
        busy = json.loads(snapshot.read_text())
        self.assertEqual(busy["rows"][0]["logged"], 900)
        self.assertNotIn("private", (self.local / "out/report.html").read_text())
        for version in (clean, busy):
            self.cli("approved", "--batch", version["batch"], "--rows", "1", ok=False)
        self.cli("run", "--from", period["from"], "--to", period["to"])
        self.assertFalse(json.loads(snapshot.read_text())["checked"])

    def test_approval_requires_finished_description(self):
        self.commit("APP-1: Обновлён поиск")
        self.setup_config()
        self.cli("run", "--from", "2026-12-01", "--to", "2026-12-01")
        snapshot = json.loads((self.local / "work/review.json").read_text())
        result = self.cli("approved", "--batch", snapshot["batch"], "--rows", "1", ok=False)
        self.assertIn("на сверку", result)
        self.assertFalse(list((self.local / "out").glob("approved-*.json")))

    def test_demo_isolated_and_valid(self):
        self.cli("demo")
        self.assertFalse(self.local.exists())
        for path in (self.root / ".demo/out/weeks").glob("*.md"):
            validate.validate(path, False)
        self.assertFalse((self.root / "reports").exists())

    def test_exact_author_clones_timezone_redaction_and_drafts(self):
        self.commit("APP-9: Исправлено поле </script> <img> test@example.invalid token=hiddenValue")
        self.commit("APP-10: Чужая работа", email="anotherdev@example.invalid")
        self.commit("APP-11: Вне периода", day="2026-11-30T19:00:00Z")
        cfg = self.setup_config()
        settings = json.loads(cfg.read_text())
        settings["projects"][0]["repos"].append(str(self.repo))
        cfg.write_text(json.dumps(settings))
        self.cli("run", "--from", "2026-12-01", "--to", "2026-12-02")
        commits = json.loads((self.local / "work/commits.json").read_text())
        self.assertEqual(len(commits), 1)
        self.assertEqual(commits[0]["tm"], "01:30")
        self.assertEqual(commits[0]["src"], "APP-9")
        text = (self.local / "out/report.html").read_text()
        self.assertEqual(text.count("</script>"), 1)
        for private in ("hiddenValue", "example.invalid", str(self.repo), "APP-10", "APP-11"):
            self.assertNotIn(private, text + str(commits))
        self.assertNotIn("<img>", text)
        self.assertIn(r"\u003cimg>", text)
        self.assertNotIn("localStorage", text)
        self.assertNotIn("fetch(", text)
        self.assertNotIn("fonts.googleapis", text)
        self.assertEqual((self.local / "out/report.html").stat().st_mode & 0o777, 0o600)
        week = self.local / "out/weeks/2026-W49.md"
        self.assertTrue(week.exists())
        validate.validate(week, False)
        data = json.loads((self.local / "work/data.json").read_text())
        self.assertEqual(data["days"][1]["tasks"], [])
        self.cli("build")
        self.assertEqual(text, (self.local / "out/report.html").read_text())

    def test_translation_queue_and_csv(self):
        self.commit("fix: search")
        config = self.setup_config()
        self.cli("collect", "--from", "2026-12-01", "--to", "2026-12-01")
        mapping = sample("mapping")
        mapping["rules"] = {"p1": [["search", "APP-1", "high", "поиск"]]}
        (self.local / "mapping.json").write_text(json.dumps(mapping))
        self.cli("unmapped")
        self.assertNotIn("search", (self.local / "work/unmapped.md").read_text())
        self.cli("build")
        need = self.local / "work/need_ru.json"
        self.assertEqual(json.loads(need.read_text()), {"fix: search": ""})
        need.write_text(json.dumps({"fix: search": '=FORMULA(); "поиск"'}))
        self.cli("build")
        self.cli("ru-merge")
        self.cli("build")
        self.assertEqual(json.loads(need.read_text()), {})
        with (self.local / "out/timesheet.csv").open(encoding="utf-8-sig") as stream:
            rows = list(csv.reader(stream, delimiter=";"))
        self.assertEqual(rows[1][2], "APP-1")
        self.assertEqual(rows[1][6], """'=FORMULA(); "поиск" """.rstrip())
        original = config.read_bytes()
        self.cli("init")
        self.assertEqual(config.read_bytes(), original)
        settings = json.loads(original)
        settings["timezone_hours"] = 2
        config.write_text(json.dumps(settings))
        self.assertIn("Источники изменились", self.cli("build", ok=False))

    def test_unmerged_branch_and_portal_conflicts(self):
        self.commit("База", day="2026-11-29T10:00:00Z")
        self.git("branch", "-M", "main")
        self.git("switch", "-c", "feat/WEB-7")
        self.commit("Обновлён поиск")
        self.setup_config()
        sheet = {
            "tasks": [{"id": 7, "ref": "WEB-7", "title": "Поиск"}],
            "time_spent": [{"date": "2026-12-01", "attributes": {"time": {"seconds_spent": 45}}}],
        }
        (self.local / "tracker-tasks.json").write_text(json.dumps(sheet))
        self.cli("run", "--from", "2026-12-01", "--to", "2026-12-01")
        report = (self.local / "out/weeks/2026-W49.md").read_text()
        self.assertIn("WEB-7", report)
        self.assertIn("уже есть время", report)

    def test_empty_history_and_invalid_dates(self):
        self.setup_config()
        self.cli("run", "--from", "2026-12-10", "--to", "2026-12-01", ok=False)
        self.cli("run", "--from", "2026-12-01", "--to", "2026-12-01")
        self.assertEqual(json.loads((self.local / "out/weeks/index.json").read_text()), [])
        self.assertTrue((self.local / "out/report.html").exists())

    def test_private_paths_ignored(self):
        self.git("init", "-q", str(self.root))
        for file in [
            ".local/config.json",
            ".demo/out/report.html",
            "reports/2026-W01.md",
            "ru.json",
            "mapping.json",
            "tracker-tasks (2).json",
            "архив/work/data.json",
            "work/moves.json",
            "out/timesheet.csv",
            "timesheet.json",
        ]:
            self.git("-C", str(self.root), "check-ignore", "-q", file)


class CalculationTests(unittest.TestCase):
    def test_plan_and_manual_cap(self):
        cfg, commits, _ = demo()
        cfg["calendar"] = {
            "holidays": {"2026-11-30": "Выходной"},
            "short_days": ["2026-12-01"],
            "working_weekends": ["2026-12-05"],
        }
        cfg["manual_estimates"] *= 3
        data = estimate.build(cfg, commits, [], sample("mapping"))
        self.assertEqual([d["norm"] for d in data["days"]], [0, 7, 8, 8, 8, 8, 0])
        self.assertEqual(data["days"][2]["tasks"], [])
        self.assertEqual(sum(e["h0"] for e in data["est"]) + data["days"][3]["ot"], 2)
        self.assertEqual(sum(estimate.split(7.5, dict(a=1, b=2, c=1)).values()), 7.5)

    def test_tracker_and_iso_year(self):
        cfg, commits, tracker = demo()
        cfg["period"] = {"from": "2026-12-31", "to": "2027-01-04"}
        for c, date in zip(commits, ["2027-01-01", "2027-01-04"]):
            c["d"] = date
        data = estimate.build(cfg, commits[:2], [], sample("mapping"))
        tracker["tasks"].append(dict(id=5, ref="DEMO-1", title="Другая задача"))
        entries, _ = reports.enrich(data, sample("mapping"), tracker, {"unrelated": "other"})
        self.assertEqual(data["dupRefs"], ["DEMO-1"])
        self.assertEqual(list(dict(reports.drafts(data, entries))), ["2026-W53", "2027-W01"])
        portal.check(data, entries, tracker, None, "2027-01-05")
        self.assertTrue(all(e["warning"] for e in entries))
        self.assertNotIn("unrelated", reports.render(cfg, data))

    def test_move_outside_period_does_not_lose_commit(self):
        cfg, commits, _ = demo()
        cfg["rules"]["push_move"]["enabled"] = True
        commits[0].update(tm="08:00", lines=100)
        moves = collection.detect_moves(commits)
        data = estimate.build(cfg, commits, moves, sample("mapping"))
        self.assertEqual(data["days"][0]["web"]["n"], 1)

    def test_portal_grouped_and_pauses(self):
        sheet = {
            "data": {
                "time_spent": [
                    {
                        "task": {"id": 7},
                        "entries": [
                            {
                                "date": "2026-11-30",
                                "attributes": {"time": {"type": "pause", "seconds_spent": 60}},
                            },
                            {
                                "attributes": {
                                    "event": {"from": "2026-12-02", "until": "2026-12-03"}
                                }
                            },
                        ],
                    },
                    {"2026-12-01": [{"attributes": {"time": {"seconds_spent": 1800}}}]},
                ]
            }
        }
        cfg, commits, tracker = demo()
        data = estimate.build(cfg, commits, [], sample("mapping"))
        entries, _ = reports.enrich(data, sample("mapping"), tracker, {})
        portal.check(data, entries, tracker, sheet, "2026-12-04")
        flags = [d["block"] for d in data["days"]]
        self.assertFalse(flags[0])
        self.assertIn("уже", flags[1])
        self.assertEqual(flags[2:4], ["Кадровое событие"] * 2)
        self.assertIn("Будущая", flags[5])
        sheet["data"]["time_spent"].append({"attributes": {"time": {"seconds_spent": 300}}})
        portal.check(data, entries, tracker, sheet, "2026-12-04")
        self.assertTrue(all(e["warning"] for e in entries))
