"""Drive the shipped labelverify console through the synthetic demo and a restarted annotation.

These checks start a new process at the installed console entry. They compare
that process's machine records with the frozen fixture map and then append,
export, and replay one annotation from later processes.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_PATH = ROOT / "fixtures" / "demo" / "expected.json"
SCENARIOS = ("DEMO-01", "DEMO-02", "DEMO-03")


def console(*args: str) -> list[str]:
    """Prefer the installed console script beside this interpreter."""
    installed = Path(sys.executable).with_name("labelverify.exe")
    if installed.is_file():
        return [str(installed), *args]
    return [sys.executable, "-m", "labelverify.cli", *args]


def run_console(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    completed = subprocess.run(
        console(*args),
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise AssertionError(
            f"{args} exited {completed.returncode}\n{completed.stderr}\n{completed.stdout}"
        )
    return completed


def tree_hashes(root: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        relative = path.relative_to(root).as_posix()
        hashes[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def ordered_findings(machine_path: Path) -> list[dict[str, object]]:
    report = json.loads(machine_path.read_text(encoding="utf-8"))
    return [
        {
            "check_id": finding["check_id"],
            "verdict": finding["verdict"],
            "reasons": list(finding["reasons"]),
        }
        for finding in report["findings"]
    ]


class DemoJourneyTest(unittest.TestCase):
    def test_two_demos_match_frozen_expected_and_each_other(self) -> None:
        expected_bytes = EXPECTED_PATH.read_bytes()
        expected = json.loads(expected_bytes)
        with tempfile.TemporaryDirectory(prefix="labelverify-demo-") as temporary:
            parent = Path(temporary)
            first = parent / "run-1"
            second = parent / "run-2"
            run_console(["demo", "--mode", "mock", "--out", str(first)], ROOT)
            run_console(["demo", "--mode", "mock", "--out", str(second)], ROOT)
            self.assertEqual(EXPECTED_PATH.read_bytes(), expected_bytes)
            for scenario in SCENARIOS:
                observed = ordered_findings(first / f"{scenario}.machine.json")
                designed = [
                    {
                        "check_id": item["check_id"],
                        "verdict": item["verdict"],
                        "reasons": list(item["required_reasons"]),
                    }
                    for item in expected["scenarios"][scenario]["expected"]
                ]
                self.assertEqual(observed, designed, scenario)
            first_hashes = tree_hashes(first)
            second_hashes = tree_hashes(second)
            self.assertEqual(sorted(first_hashes), sorted(second_hashes))
            for name in SCENARIOS:
                self.assertEqual(
                    first_hashes[f"{name}.machine.json"],
                    second_hashes[f"{name}.machine.json"],
                )
            artwork = [name for name in first_hashes if name.startswith("artwork/") and name.endswith(".png")]
            self.assertGreaterEqual(len(artwork), 1)
            for name in artwork:
                self.assertEqual(first_hashes[name], second_hashes[name], name)

    def test_review_append_survives_a_new_process(self) -> None:
        with tempfile.TemporaryDirectory(prefix="labelverify-review-") as temporary:
            parent = Path(temporary)
            demo = parent / "demo"
            store = parent / "store"
            store.mkdir()
            database = store / "annotations.sqlite3"
            run_console(["demo", "--mode", "mock", "--out", str(demo)], ROOT)
            machine = demo / "DEMO-01.machine.json"
            before = machine.read_bytes()
            digest = hashlib.sha256(before).hexdigest()
            run_console(
                [
                    "review-append",
                    str(machine),
                    "--db",
                    str(database),
                    "--actor",
                    "synthetic-demo-operator",
                    "--check",
                    "W-TEXT",
                    "--action",
                    "agree",
                    "--reason",
                    "Synthetic restart annotation",
                    "--event-id",
                    "evt-journey-001",
                ],
                ROOT,
            )
            self.assertEqual(machine.read_bytes(), before)
            self.assertTrue(database.is_file())
            self.assertNotEqual(database.parent.resolve(), machine.parent.resolve())
            exported = parent / "export.jsonl"
            run_console(
                ["review-export", str(machine), "--db", str(database), "--out", str(exported)],
                ROOT,
            )
            events = [
                json.loads(line)
                for line in exported.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            self.assertEqual(len(events), 1)
            event = events[0]
            self.assertIs(event["identity_verified"], False)
            self.assertEqual(event["actor_label"], "synthetic-demo-operator")
            self.assertEqual(event["machine_sha256"], digest)
            replay_path = parent / "replay.json"
            run_console(
                ["review-replay", str(machine), "--db", str(database), "--out", str(replay_path)],
                ROOT,
            )
            replay = json.loads(replay_path.read_text(encoding="utf-8"))["replay"]
            replayed = replay["events"][0]
            self.assertIs(replayed["identity_verified"], False)
            self.assertEqual(replayed["actor_label"], event["actor_label"])
            self.assertEqual(replayed["machine_sha256"], digest)
            self.assertEqual(replayed["event_id"], event["event_id"])
            self.assertIs(replay["identity_verified"], False)
            self.assertEqual(machine.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
