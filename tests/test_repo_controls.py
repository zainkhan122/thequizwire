#!/usr/bin/env python3
"""Offline tests for stable quiz identity, answer order, and v3 four-choice scaffolding."""
import collections
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "reelkit"))
sys.path.insert(0, str(ROOT / "engine"))
sys.path.insert(0, str(ROOT / "tools"))
from quiz_contract import (  # noqa: E402
    BALANCE_ALGORITHM,
    BALANCE_LOOKBACK,
    LETTERS,
    balanced_target_index,
    build_answer_shuffle,
    correct_letter,
    make_question_id,
    validate_answer_shuffle,
)
from quiz import CSS as QUIZ_CSS, Quiz  # noqa: E402
from quizlint import quiz_option_errors  # noqa: E402
from simulate_answer_balance import run_simulation  # noqa: E402


class AnswerOrderTests(unittest.TestCase):
    def _sequence(self, n):
        prior, rows = [], []
        source = ["Red", "Blue", "Green", "Gold"][:n]
        for i in range(1, 21):
            episode_id = f"ep{i:02d}-fixture"
            qid = make_question_id("unit", episode_id)
            target, counts = balanced_target_index(qid, n, prior)
            display, correct, record = build_answer_shuffle(
                qid, source, 0, target_index=target, balance_counts=counts
            )
            episode = {
                "id": episode_id,
                "series": "unit",
                "question_id": qid,
                "format": "quiz-v3",
                "quiz": {
                    "options": display,
                    "correct": correct,
                    "option_count": n,
                    "option_shuffle": record,
                },
            }
            self.assertEqual(validate_answer_shuffle(episode), [])
            self.assertEqual(display[correct], source[0], "the correct answer text must not change")
            letter = correct_letter(episode)
            prior.append(letter)
            rows.append(letter)
        return rows

    def test_correct_letters_stay_balanced_for_three_and_four_choices(self):
        for n in (3, 4):
            counts = collections.Counter(self._sequence(n))
            self.assertEqual(set(counts), set(LETTERS[:n]))
            self.assertLessEqual(max(counts.values()) - min(counts.values()), 1)

    def test_repo_inventory_uses_selected_order_and_seeded_rolling20_cap(self):
        report = run_simulation(ROOT)
        inventory = report["inventory"]
        self.assertEqual(inventory["v3_episode_count"], 77)
        self.assertEqual(inventory["published_count"], 12)
        self.assertEqual(inventory["ready_status_backlog_rows"], 65)
        self.assertEqual(inventory["daily_picker_eligible_ready_rows"], 6)
        self.assertEqual(report["replay_episode_count"], 77)
        self.assertEqual(len(report["ordered_question_ids"]), 77)
        self.assertEqual(len(set(report["ordered_question_ids"])), 77)
        rows = report["sequence_rows"]
        self.assertEqual([row["phase"] for row in rows[:12]], ["historical baseline"] * 12)
        self.assertEqual([row["phase"] for row in rows[12:]], ["forward acceptance"] * 65)
        self.assertEqual(rows[0]["question_id"], "qw:geo-blitz:ep10-nile-basin-countries")
        self.assertEqual(rows[11]["question_id"], "qw:sports-sprint:ep11-first-modern-olympics-athens")
        self.assertEqual(rows[12]["question_id"], "qw:geo-blitz:ep18-newest-un-member")
        self.assertEqual(rows[-1]["question_id"], "qw:wild-files:ep11-most-elephants-botswana")
        self.assertEqual(report["historical_seed_by_option_count"]["3"]["distribution"],
                         {"A": 1, "B": 10, "C": 1})
        self.assertEqual(report["historical_seed_by_option_count"]["4"]["episode_count"], 0)

        expected_eligible = [
            "ep17-most-centenarians-japan",
            "ep24-most-wild-rhinos-south-africa",
            "ep35-largest-island-greenland",
            "ep27-most-olympic-football-golds-hungary",
            "ep22-deepest-diving-mammal-cuviers-beaked-whale",
            "ep25-first-olympic-flame-amsterdam",
        ]
        self.assertEqual([row["question_id"].split(":")[-1]
                          for row in report["immediate_eligible_rows"]], expected_eligible)

        for arm in report["arms"].values():
            self.assertTrue(arm["passed"], arm["rolling"])
            self.assertEqual(arm["episode_count"], 65)
            self.assertEqual(arm["balance_algorithm"], BALANCE_ALGORITHM)
            self.assertEqual(arm["balance_lookback"], BALANCE_LOOKBACK)
            self.assertLessEqual(arm["rolling"]["max_count"], 8)
            self.assertEqual(arm["rolling"]["window_count"], 46)
            for row in arm["rows"]:
                self.assertLessEqual(sum(row["balance_counts_before"].values()), BALANCE_LOOKBACK)
        self.assertEqual(report["arms"]["3"]["initial_history_episode_count"], 12)
        self.assertEqual(report["arms"]["4"]["initial_history_episode_count"], 0)

        clean_3 = report["clean_start_sensitivity"]["3"]
        self.assertTrue(clean_3["passed"], clean_3["rolling"])
        self.assertEqual(clean_3["episode_count"], 65)
        self.assertEqual(clean_3["initial_history_episode_count"], 0)
        self.assertLessEqual(clean_3["rolling"]["max_count"], 8)

    def test_allocator_uses_only_the_recent_same_count_lookback(self):
        qid = make_question_id("unit", "ep99-recent-history")
        prior = ["A"] * 30 + ["B"] * 10 + ["C"] * 9
        target, counts = balanced_target_index(qid, 3, prior)
        self.assertEqual(counts, {"A": 0, "B": 10, "C": 9})
        self.assertEqual(sum(counts.values()), BALANCE_LOOKBACK)
        display, correct, record = build_answer_shuffle(
            qid, ["Alpha", "Bravo", "Charlie"], 0,
            target_index=target, balance_counts=counts,
        )
        self.assertEqual(LETTERS[correct], "A")
        self.assertEqual(record["balance_algorithm"], BALANCE_ALGORITHM)
        self.assertEqual(record["balance_window"], BALANCE_LOOKBACK)
        self.assertEqual(validate_answer_shuffle({
            "id": "ep99-recent-history", "series": "unit", "question_id": qid,
            "format": "quiz-v3",
            "quiz": {"options": display, "correct": correct, "option_count": 3,
                     "option_shuffle": record},
        }), [])

    def test_question_id_and_answer_order_are_deterministic(self):
        qid = make_question_id(" Geo-Blitz ", " EP99-Seeded-Fixture ")
        self.assertEqual(qid, "qw:geo-blitz:ep99-seeded-fixture")
        target, counts = balanced_target_index(qid, 3, [])
        first = build_answer_shuffle(qid, ["Nile", "Congo", "Niger"], 0,
                                     target_index=target, balance_counts=counts)
        second = build_answer_shuffle(qid, ["Nile", "Congo", "Niger"], 0,
                                      target_index=target, balance_counts=counts)
        self.assertEqual(first, second)
        self.assertNotEqual(first[2]["display_to_source"], [0, 1, 2])
        self.assertEqual(first[0][first[1]], "Nile")
        with self.assertRaises(ValueError):
            make_question_id("bad series", "ep01")
        with self.assertRaises(ValueError):
            make_question_id("geo:blitz", "ep01")

    def test_contract_detects_stale_correct_and_empty_identity(self):
        qid = make_question_id("unit", "ep01-fixture")
        target, counts = balanced_target_index(qid, 3, [])
        display, correct, record = build_answer_shuffle(
            qid, ["one", "two", "three"], 0, target_index=target, balance_counts=counts
        )
        good = {
            "id": "ep01-fixture", "series": "unit", "question_id": qid, "format": "quiz-v3",
            "quiz": {"options": display, "correct": correct, "option_count": 3, "option_shuffle": record},
        }
        bad = json.loads(json.dumps(good))
        bad["quiz"]["correct"] = (correct + 1) % 3
        self.assertEqual(validate_answer_shuffle(good), [])
        self.assertTrue(any("recomputed" in e for e in validate_answer_shuffle(bad)))
        empty_id = json.loads(json.dumps(good)); empty_id["question_id"] = ""
        self.assertTrue(any("non-empty" in e for e in validate_answer_shuffle(empty_id)))

    def test_legacy_episode_without_contract_remains_validatable(self):
        self.assertEqual(validate_answer_shuffle({"quiz": {"options": ["a", "b", "c"], "correct": 1}}), [])

    def test_four_choice_renderer_animates_and_reveals_all_rows(self):
        actions = []
        q = Quiz(actions.append, series={"name": "TEST", "slug": "test", "color": "#ffcc00"}, number=1)
        markup = q.pills("p", ["One", "Two", "Three", "Four"], 3)
        self.assertIn('class="pills pills4"', markup)
        for letter in LETTERS:
            self.assertIn(f">{letter}</span>", markup)
        q.pills_in(0.0, "p")
        q.beat3(1.0, "p", seconds=3)
        q.reveal_pills(4.0, "p")
        q.pills_out(5.0, "p")
        self.assertTrue(any("#p_o3" in action for action in actions))
        self.assertTrue(any("#p_o3 .let" in action for action in actions))
        self.assertIn(".v3 .pills.pills4{height:400px}", QUIZ_CSS)
        self.assertIn(".v3 .pills.pills4 .pill:nth-child(4){top:300px}", QUIZ_CSS)
        self.assertIn("height:94px", QUIZ_CSS)

    def test_four_choice_v3_compose_and_static(self):
        with tempfile.TemporaryDirectory(prefix="quiz-render-test-") as work:
            work = Path(work)
            ep = work / "ep-four-choice"
            shutil.copytree(ROOT / "series/_template_v3", ep,
                            ignore=shutil.ignore_patterns("out", "__pycache__", "vo", "words.json", "README.md"))
            episode_path = ep / "episode.json"
            episode = json.loads(episode_path.read_text())
            quiz = episode["quiz"]
            quiz["options"] = list(quiz["options"]) + ["A fourth fixture choice"]
            quiz["correct"] = 3
            quiz["option_count"] = 4
            quiz["option_meta"] = [{}, {}, {}, {}]
            quiz["answer_line"] = quiz["options"][3]
            quiz["banner"] = quiz["options"][3][:16]
            quiz["banner_sub"] = "D was right"
            episode_path.write_text(json.dumps(episode, indent=1, ensure_ascii=False) + "\n")

            build = work / "build"
            env = {**os.environ,
                   "BUILD": str(build), "ESTIMATE": "1", "BASEMAP_OFFLINE": "1",
                   "GEOLINT_ONLINE": "0",
                   "GEO_FIXTURE": str(ROOT / "tests/fixtures/ne_disputed_kashmir.geojson")}
            result = subprocess.run(
                ["bash", str(ROOT / "reelkit/episode.sh"), str(ep), "plan geo build static"],
                cwd=ROOT, env=env, capture_output=True, text=True, timeout=120,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            rendered = (build / "hf/index.html").read_text()
            for marker in ('class="pills pills4"', 'id="q1_o3"', '.v3 .pills.pills4 .pill:nth-child(4){top:300px}', '.v3 .pills.pills4{height:400px}', 'height:94px', '#q1_o3'):
                self.assertIn(marker, rendered)

    def test_quizlint_accepts_v3_four_choice_and_rechecks_answer_line(self):
        episode_id = "ep04-quizlint-fixture"
        qid = make_question_id("unit", episode_id)
        source = ["Nile", "Congo", "Niger", "Zambezi"]
        target, counts = balanced_target_index(qid, 4, [])
        display, correct, record = build_answer_shuffle(
            qid, source, 0, target_index=target, balance_counts=counts
        )
        episode = {
            "id": episode_id, "series": "unit", "question_id": qid, "format": "quiz-v3",
            "quiz": {"options": display, "correct": correct, "option_count": 4,
                     "option_shuffle": record, "answer_line": display[correct]},
        }
        self.assertEqual(quiz_option_errors(episode), [])
        episode["quiz"]["answer_line"] = "A stale distractor"
        self.assertTrue(any("answer_line" in error for error in quiz_option_errors(episode)))
        episode["format"] = "quiz-v2"
        self.assertTrue(any("exactly 3 options" in error for error in quiz_option_errors(episode)))


class ScaffoldIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="quiz-scaffold-test-")
        self.root = Path(self.tmp.name)
        self._counter = 0
        (self.root / "tools").mkdir()
        (self.root / "reelkit").mkdir()
        (self.root / "series").mkdir()
        shutil.copy2(ROOT / "tools/new_episode.py", self.root / "tools/new_episode.py")
        shutil.copy2(ROOT / "reelkit/quiz_contract.py", self.root / "reelkit/quiz_contract.py")
        shutil.copy2(ROOT / "reelkit/quiz_history.py", self.root / "reelkit/quiz_history.py")
        (self.root / "series/test-series").mkdir()
        registry = {
            "series": [{"slug": "test-series", "name": "Test Series", "next_number": 1,
                         "active": True, "engines": ["plate"], "color": "#123456"}],
            "defaults": {"countdown_seconds": 3},
            "channel": {"description_tail": "More questions every day.",
                        "hashtags": ["#GKshorts", "#thequizwire", "#shorts"]},
        }
        (self.root / "series/series.json").write_text(json.dumps(registry))
        self._write_template("_template_v3", "quiz-v3")
        self._write_template("_template", "quiz-v1")

    def tearDown(self):
        self.tmp.cleanup()

    def _write_template(self, name, fmt):
        path = self.root / "series" / name
        path.mkdir()
        files = {
            "episode.json": {"format": fmt, "quiz": {"option_meta": [{"flag": "ch"}, {"flag": "nz"}, {"flag": "cl"}]}, "status": "draft", "post": {}},
            "voice.json": {"lines": [{"id": f"v{i:02d}", "text": "TODO", "cues": {}}
                                     for i in range(1, 9)]},
            "research.json": {"screen_exempt": ["^OLD"], "vo_exempt": [],
                              "landscape": {"our_gap": "", "existing": []}},
            "visuals.json": {"stage": [], "elements": [], "beats": []},
            "geo.json": {"episode": "", "scenes": {}},
            "media.json": {"files": {}},
        }
        for filename, data in files.items():
            (path / filename).write_text(json.dumps(data))

    def _run_scaffold(self, question, options, correct, *extra):
        command = [sys.executable, str(self.root / "tools/new_episode.py"), "test-series", question,
                   "--options", *options, "--correct", str(correct), "--slug", "fixture-" + str(self._counter)]
        command.extend(extra)
        result = subprocess.run(command, cwd=self.root, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def test_v3_default_four_choice_and_legacy_v1_scaffold(self):
        # Prior contract-free episodes still contribute their displayed correct letters.
        for i in range(3):
            old_ep = self.root / f"series/test-series/ep00-history-{i}"
            old_ep.mkdir()
            (old_ep / "episode.json").write_text(json.dumps({"quiz": {
                "options": ["Old A", "Old B", "Old C"], "correct": 2,
            }}))
        self._counter += 1
        self._run_scaffold("Which is the first answer?", ["Alpha", "Bravo", "Charlie"], 1)
        ep1 = self.root / "series/test-series/ep01-fixture-1"
        E1 = json.loads((ep1 / "episode.json").read_text())
        self.assertEqual(E1["format"], "quiz-v3")
        self.assertEqual(E1["quiz"]["option_count"], 3)
        self.assertEqual(len(E1["quiz"]["options"]), 3)
        self.assertEqual(E1["quiz"]["options"][E1["quiz"]["correct"]], "Bravo")
        self.assertEqual(E1["quiz"]["option_meta"], [{}, {}, {}])
        self.assertEqual(E1["quiz"]["option_shuffle"]["balance_counts_before"], {"A": 0, "B": 0, "C": 3})
        self.assertNotEqual(E1["quiz"]["option_shuffle"]["target_letter"], "C")
        self.assertEqual(validate_answer_shuffle(E1), [])
        self.assertEqual(E1["question_id"], "qw:test-series:ep01-fixture-1")

        self._counter += 1
        self._run_scaffold("Which is the four-choice answer?", ["North", "South", "East", "West"], 3,
                           "--option-count", "4")
        ep2 = self.root / "series/test-series/ep02-fixture-2"
        E2 = json.loads((ep2 / "episode.json").read_text())
        self.assertEqual(E2["format"], "quiz-v3")
        self.assertEqual(E2["quiz"]["option_count"], 4)
        self.assertEqual(len(E2["quiz"]["options"]), 4)
        self.assertEqual(E2["quiz"]["options"][E2["quiz"]["correct"]], "West")
        self.assertEqual(validate_answer_shuffle(E2), [])
        option_line = next(line for line in json.loads((ep2 / "voice.json").read_text())["lines"]
                           if line["id"] == "v02")
        self.assertIn("D,", option_line["text"])
        self.assertEqual(set(option_line["cues"]), set("abcd"))
        self.assertEqual(option_line["cues"]["d"], E2["quiz"]["options"][3].split()[0].lower())

        self._counter += 1
        self._run_scaffold("Legacy four choices remain available?", ["One", "Two", "Three", "Four"], 2, "--v1")
        ep3 = self.root / "series/test-series/ep03-fixture-3"
        E3 = json.loads((ep3 / "episode.json").read_text())
        self.assertEqual(E3["format"], "quiz-v1")
        self.assertEqual(E3["quiz"]["option_count"], 4)
        self.assertEqual(len(E3["quiz"]["options"]), 4)
        self.assertEqual(E3["quiz"]["options"][E3["quiz"]["correct"]], "Three")
        self.assertEqual(validate_answer_shuffle(E3), [])

    def test_flat_v2_refuses_four_choice_arm(self):
        result = subprocess.run(
            [sys.executable, str(self.root / "tools/new_episode.py"), "test-series", "Invalid v2?",
             "--options", "one", "two", "three", "four", "--correct", "0", "--option-count", "4", "--v2"],
            cwd=self.root, capture_output=True, text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("flat --v2 design is fixed at 3 options", result.stderr)

    def test_invalid_legacy_answer_history_is_ignored_safely(self):
        old_ep = self.root / "series/test-series/ep00-invalid-history"
        old_ep.mkdir()
        (old_ep / "episode.json").write_text(json.dumps({"quiz": {
            "options": ["Old A", "Old B", "Old C"], "correct": None,
        }}))
        result = self._run_scaffold("Does bad history stop scaffolding?", ["Alpha", "Bravo", "Charlie"], 0)
        self.assertIn("created ep01-fixture-0", result.stdout)
        created = json.loads((self.root / "series/test-series/ep01-fixture-0/episode.json").read_text())
        self.assertEqual(validate_answer_shuffle(created), [])

    def test_scaffold_balances_against_only_the_recent_19(self):
        for index in range(49):
            episode_dir = self.root / "series/test-series" / f"ep00-history-{index:03d}"
            episode_dir.mkdir()
            correct = 0 if index < 30 else (1 if index < 40 else 2)
            (episode_dir / "episode.json").write_text(json.dumps({"quiz": {
                "options": ["Old A", "Old B", "Old C"], "correct": correct,
            }}))

        self._run_scaffold("Does the rolling window use recent answers?", ["Alpha", "Bravo", "Charlie"], 0)
        created = json.loads((self.root / "series/test-series/ep01-fixture-0/episode.json").read_text())
        order = created["quiz"]["option_shuffle"]
        self.assertEqual(order["balance_counts_before"], {"A": 0, "B": 10, "C": 9})
        self.assertEqual(order["target_letter"], "A")
        self.assertEqual(order["balance_algorithm"], BALANCE_ALGORITHM)
        self.assertEqual(order["balance_window"], BALANCE_LOOKBACK)


if __name__ == "__main__":
    unittest.main(verbosity=2)
