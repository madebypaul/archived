"""Rewrite the `expect` values in web/index.html's rank-cases block from ranking.py.

Run after any change to the ranking math (weights, boosts, floor, tie-breaks):

    python tools/regen_rank_cases.py

The JS ranker in index.html mirrors ranking.py; tests/test_server.py runs both on these
cases, so a stale `expect` shows up as a failing parity test. This only updates the
expectations. Port the JS change yourself first.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from archived import ranking  # noqa: E402

INDEX = ROOT / "archived" / "web" / "index.html"


def regen(html: str) -> tuple[str, int]:
    start = html.index('id="rank-cases"')
    s0 = html.index(">", start) + 1
    s1 = html.index("</script>", s0)
    block = html[s0:s1]
    cases = json.loads(block)
    score = {c["name"]: ranking.score_row(c["row"], c["options"]) for c in cases["score"]}
    rank = {
        c["name"]: [[r["id"], r["score"]] for r in ranking.rank(cases["rowsets"][c["rowset"]], c["options"], c["filters"])]
        for c in cases["rank"]
    }
    out, section, changed = [], None, 0
    for ln in block.split("\n"):
        if ln.startswith('"score":['):
            section = "score"
        elif ln.startswith('"rank":['):
            section = "rank"
        elif re.match(r'^"[a-z_]+":', ln):
            section = None
        mm = re.search(r'\{"name":"((?:[^"\\]|\\.)*)"', ln)
        if section and mm and '"expect":' in ln:
            name = json.loads('"%s"' % mm.group(1))
            val = score[name] if section == "score" else rank[name]
            new = re.sub(
                r'"expect":(.*?)\}(,?)\s*$',
                lambda g: '"expect":%s}%s' % (json.dumps(val, separators=(",", ":")), g.group(2)),
                ln,
            )
            changed += new != ln
            ln = new
        out.append(ln)
    new_block = "\n".join(out)
    json.loads(new_block)
    return html[:s0] + new_block + html[s1:], changed


def main() -> int:
    html, changed = regen(INDEX.read_text(encoding="utf-8"))
    INDEX.write_text(html, encoding="utf-8")
    print(f"{changed} expectation(s) changed in {INDEX.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
