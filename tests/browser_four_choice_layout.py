#!/usr/bin/env python3
"""Browser-backed 1080x1920 overflow check for the v3 four-choice renderer.

Requires Playwright Python and its Chromium browser. This builds the same sort of
four-choice v3 static composition used by the offline integration test, serves it
locally, opens it in headless Chromium, makes the quiz-card elements visible, and
checks measured DOM boxes and text overflow. It makes no repository content edits.

  python3 -m pip install playwright
  python3 -m playwright install chromium
  python3 tests/browser_four_choice_layout.py
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
OPTIONS = [
    "The Scandinavian Peninsula",
    "The Mediterranean Basin",
    "The Northwestern Passage",
    "The South Atlantic Ocean",
]
CAPTION_BAND_TOP = 1190


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, _format: str, *args: Any) -> None:
        pass


def _playwright_import():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise SystemExit(
            "Playwright is required. Install it with `python3 -m pip install playwright` "
            "and `python3 -m playwright install chromium`."
        ) from exc
    return sync_playwright


def _launch_environment() -> dict[str, str]:
    env = os.environ.copy()
    # The sandbox has no system Chromium packages. If the user-side Debian libs
    # were unpacked, expose them to Playwright; ordinary developer/CI machines
    # with browser dependencies already installed need no special handling.
    lib_dir = Path.home() / ".cache/pw-ulib/usr/lib/x86_64-linux-gnu"
    if lib_dir.is_dir():
        env["LD_LIBRARY_PATH"] = ":".join(filter(None, [str(lib_dir), env.get("LD_LIBRARY_PATH", "")]))
    return env


def _build_fixture(work: Path) -> Path:
    episode_dir = work / "ep-four-choice-layout-fixture"
    shutil.copytree(
        ROOT / "series/_template_v3",
        episode_dir,
        ignore=shutil.ignore_patterns("out", "__pycache__", "vo", "words.json", "README.md"),
    )
    episode_path = episode_dir / "episode.json"
    episode = json.loads(episode_path.read_text())
    quiz = episode["quiz"]
    quiz["options"] = OPTIONS
    quiz["correct"] = 3
    quiz["option_count"] = 4
    quiz["option_meta"] = [{"flag": flag} for flag in ("nz", "us", "in", "ca")]
    quiz["answer_line"] = OPTIONS[3]
    quiz["banner"] = OPTIONS[3][:16]
    quiz["banner_sub"] = "D was right"
    episode_path.write_text(json.dumps(episode, indent=1, ensure_ascii=False) + "\n")

    build_dir = work / "build"
    env = {
        **os.environ,
        "BUILD": str(build_dir),
        "ESTIMATE": "1",
        "BASEMAP_OFFLINE": "1",
        "GEOLINT_ONLINE": "0",
        "GEO_FIXTURE": str(ROOT / "tests/fixtures/ne_disputed_kashmir.geojson"),
    }
    result = subprocess.run(
        ["bash", str(ROOT / "reelkit/episode.sh"), str(episode_dir), "plan geo build static"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if result.returncode:
        raise RuntimeError("four-choice static build failed:\n" + result.stdout + "\n" + result.stderr)
    html = build_dir / "hf/index.html"
    if not html.is_file():
        raise RuntimeError(f"static build did not produce {html}")
    return html.parent


def run_check() -> dict[str, Any]:
    sync_playwright = _playwright_import()
    with tempfile.TemporaryDirectory(prefix="quiz-four-choice-browser-") as tmp:
        hf_dir = _build_fixture(Path(tmp))
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=str(hf_dir)))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True, env=_launch_environment())
                try:
                    page = browser.new_page(viewport={"width": 1080, "height": 1920}, device_scale_factor=1)
                    page_errors: list[str] = []
                    page.on("pageerror", lambda error: page_errors.append(str(error)))
                    page.goto(
                        f"http://127.0.0.1:{server.server_port}/index.html",
                        wait_until="domcontentloaded",
                        timeout=30000,
                    )
                    page.evaluate("document.fonts.ready")
                    page.evaluate(
                        """() => {
                            const quiz = document.querySelector('#q1');
                            if (!quiz) throw new Error('four-choice quiz container #q1 is missing');
                            quiz.style.visibility = 'visible';
                            quiz.style.opacity = '1';
                            for (const row of quiz.querySelectorAll('.pill')) {
                                row.style.visibility = 'visible';
                                row.style.opacity = '1';
                                row.style.transform = 'none';
                            }
                        }"""
                    )
                    measure = """() => {
                        const rect = (element) => {
                            const r = element.getBoundingClientRect();
                            return {left:r.left, top:r.top, right:r.right, bottom:r.bottom,
                                    width:r.width, height:r.height};
                        };
                        const quiz = document.querySelector('#q1');
                        const rows = [...quiz.querySelectorAll('.pill')].map((element) => {
                            const text = element.querySelector('.otext');
                            return {
                                letter: element.querySelector('.let')?.textContent.trim() ?? '',
                                text: text?.textContent.trim() ?? '',
                                box: rect(element),
                                textClientWidth: text?.clientWidth ?? 0,
                                textScrollWidth: text?.scrollWidth ?? 0,
                                textOverflow: (text?.scrollWidth ?? 0) > (text?.clientWidth ?? 0) + 1,
                                computedVisibility: getComputedStyle(element).visibility,
                            };
                        });
                        return {
                            viewport: {width: innerWidth, height: innerHeight},
                            document: {scrollWidth: document.documentElement.scrollWidth,
                                       scrollHeight: document.documentElement.scrollHeight,
                                       bodyWidth: document.body.scrollWidth,
                                       bodyHeight: document.body.scrollHeight},
                            parent: rect(quiz),
                            rows,
                            oswaldLoaded: document.fonts.check('46px Oswald'),
                        };
                    }"""
                    metrics = {"static": page.evaluate(measure)}
                    # Mirror the reveal animation's extreme scales: the correct D row
                    # grows to 1.06 while the other options shrink to 0.96.
                    page.evaluate(
                        """() => [...document.querySelectorAll('#q1 .pill')].forEach((row, i) => {
                            row.style.transform = i === 3 ? 'scale(1.06)' : 'scale(0.96)';
                        })"""
                    )
                    metrics["reveal_scale"] = page.evaluate(measure)
                    failures: list[str] = []
                    for state, sample in metrics.items():
                        if len(sample["rows"]) != 4:
                            failures.append(f"{state}: expected 4 option rows; found {len(sample['rows'])}")
                        if [row["letter"] for row in sample["rows"]] != list("ABCD"):
                            failures.append(f"{state}: choice labels are not A, B, C, D in display order")
                        if sample["document"]["scrollWidth"] > 1080 or sample["document"]["bodyWidth"] > 1080:
                            failures.append(f"{state}: document has horizontal overflow at the 1080px viewport")
                        if sample["document"]["scrollHeight"] > 1920 or sample["document"]["bodyHeight"] > 1920:
                            failures.append(f"{state}: document has vertical overflow at the 1920px viewport")
                        if sample["parent"]["bottom"] > CAPTION_BAND_TOP + 0.5:
                            failures.append(f"{state}: quiz container crosses the caption-band boundary")
                        if not sample["oswaldLoaded"]:
                            failures.append(f"{state}: Oswald font did not load")
                        previous_bottom = None
                        for row in sample["rows"]:
                            box = row["box"]
                            if box["left"] < 0 or box["right"] > sample["viewport"]["width"] + 0.5:
                                failures.append(f"{state}: {row['letter']} row exceeds the horizontal viewport: {box}")
                            if box["top"] < 0 or box["bottom"] > CAPTION_BAND_TOP + 0.5:
                                failures.append(f"{state}: {row['letter']} row overlaps the caption band at y={CAPTION_BAND_TOP}: {box}")
                            if previous_bottom is not None and box["top"] < previous_bottom - 0.5:
                                failures.append(f"{state}: {row['letter']} row overlaps the preceding row")
                            if row["textOverflow"]:
                                failures.append(f"{state}: {row['letter']} option text is clipped ({row['textScrollWidth']} > {row['textClientWidth']}px)")
                            if row["computedVisibility"] != "visible":
                                failures.append(f"{state}: {row['letter']} option is not visible in Chromium")
                            previous_bottom = box["bottom"]
                    if page_errors:
                        failures.extend(f"browser page error: {error}" for error in page_errors)
                    return {
                        "status": "PASS" if not failures else "FAIL",
                        "browser": f"Chromium {browser.version} (Playwright {playwright.chromium.name})",
                        "viewport": "1080x1920 CSS px, deviceScaleFactor=1",
                        "caption_band_top": CAPTION_BAND_TOP,
                        "metrics": metrics,
                        "failures": failures,
                    }
                finally:
                    browser.close()
        finally:
            server.shutdown()
            server.server_close()


def main() -> int:
    try:
        result = run_check()
    except Exception as exc:
        print(json.dumps({"status": "ERROR", "error": str(exc)}, indent=2))
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
