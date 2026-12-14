"""Live smoke test. Spends real money (~$0.15), so it only runs with --live.

    uv run --project server python tests/smoke_live.py --live
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

from video_studio import main, pricing  # noqa: E402

JOBS = [
    ("LongCat 480p, 2 s text-to-video", dict(kind="longcat", prompt="a paper boat drifting on a calm pond, soft morning light",
                                             quality="draft", duration_s=2)),
    ("MiniMax-H3-Lite 480P, 4 s text-to-video", dict(kind="h3", prompt="a paper boat drifting on a calm pond, soft morning light",
                                                     model="MiniMax-H3-Lite", resolution="480P", duration_s=4)),
]


def main_() -> int:
    if "--live" not in sys.argv:
        print("Refusing to run: this spends real money. Re-run with --live.")
        return 2
    rt = main.make_runtime()
    total = (pricing.estimate_fal("draft", "normal", 2)["total_usd"]
             + pricing.estimate_h3("MiniMax-H3-Lite", "480P", 4)["total_usd"])
    print("Planned jobs:")
    for name, _ in JOBS:
        print(f"  - {name}")
    print(f"Estimated total: ${total:.2f}")
    if input("Proceed? [y/N] ").strip().lower() != "y":
        print("Aborted, nothing was sent.")
        return 1
    for name, j in JOBS:
        print(f"\n== {name}")
        if j["kind"] == "longcat":
            r = main.do_longcat_generate(rt, j["prompt"], None, j["quality"], "9:16", j["duration_s"], None, None,
                                         "normal", False, True, True, 600)
        else:
            r = main.do_h3_generate(rt, j["prompt"], None, None, j["model"], j["resolution"], j["duration_s"], "9:16",
                                    False, False, True, True, 600)
        print(r.get("summary"), r.get("warning", ""))
    print("\n" + main.do_spend_report(rt, None)["summary"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main_())
