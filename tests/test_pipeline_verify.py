"""Stage 3 verify: Sonnet + web search (mocked), strict submit tool, refusal fallback, cards."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from archived import db
from archived.models import RawRecord, ScoreCard
from archived.pipeline import scorers as S
from archived.pipeline import stages
from archived.pipeline.prompts import PROMPT_VERSION, VERIFY_TOOL, VERIFY_TOOL_NAME, VERIFY_VERSION


@pytest.fixture(autouse=True)
def clean_env(tmp_path, monkeypatch):
    for name in ("ARCHIVED_SCORER", "OLLAMA_URL", "ANTHROPIC_API_KEY", "ARCHIVED_VERIFY_MODEL",
                 "ARCHIVED_VERIFY_EFFORT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def conn():
    c = db.connect(":memory:")
    yield c
    c.close()


def seed(conn, n, proof=50, source="prizes", **kw):
    pid, _ = db.upsert_project(conn, RawRecord(source=source, source_id=f"TEST-{n}", title=f"Test problem {n}",
                                               year=1900 + n, link=f"https://example.org/test/{n}",
                                               excerpt="an open problem"))
    base = dict(project_id=pid, solvable_now=50, proof=proof, payout=50, ownable=50, recognition=50, impact=50,
                crowded=50, cost_usd=100, difficulty="easy", payoff="prize", why_it_died="UNKNOWN",
                what_changed="w", why_line="why", first_test="t", physics_risk="none",
                evidence={"reasons": {"proof": "old reason"}}, model="claude-haiku-5-5",
                prompt_version=PROMPT_VERSION, stage="llm")
    base.update(kw)
    db.save_score(conn, ScoreCard(**base))
    return pid


def verdict(**kw):
    out = {"crowded": 80, "recognition": 70, "payout": 20, "ownable": 10, "difficulty": "hard",
           "prize_reality": "not_found", "prior_art": "solved in a later paper", "summary": "mostly done",
           "reasons": {f: f"{f} checked" for f in ("crowded", "recognition", "payout", "ownable", "difficulty")},
           "sources": [{"url": "https://example.org/found", "supports": "already solved"},
                       {"url": "https://example.org/never-returned", "supports": "invented"}]}
    out.update(kw)
    return out


class FakeVerifier:
    name = "fake"
    model = "claude-sonnet-5-5"

    def __init__(self, results=None):
        self.results = list(results or [])
        self.users = []

    def verify(self, system, user, tool, take_call):
        self.users.append(user)
        if not take_call():
            raise S.BudgetExhausted("cap")
        r = self.results.pop(0) if self.results else verdict()
        if isinstance(r, Exception):
            raise r
        return r, ["https://example.org/found"], {"model": self.model}


def use(monkeypatch, verifier):
    monkeypatch.setattr(S, "get_verifier", lambda name=None: verifier)
    monkeypatch.setattr(stages, "get_source", lambda name: (_ for _ in ()).throw(RuntimeError("no module")))


def test_verify_writes_verified_cards_for_the_top(conn, monkeypatch):
    p_low = seed(conn, 1, proof=10, solvable_now=10)
    p_top = seed(conn, 2, proof=90)
    v = FakeVerifier()
    use(monkeypatch, v)
    s = stages.run_verify(conn, 1, ["money"], {"sources": ["prizes"]}, 25)
    assert s["verified"] == 1 and s["candidates"] == 1 and s["calls_used"] == 1
    card = db.latest_score(conn, p_top)
    assert card["stage"] == "verified" and card["model"] == "claude-sonnet-5-5"
    assert (card["crowded"], card["recognition"], card["payout"], card["ownable"]) == (80, 70, 20, 10)
    assert card["difficulty"] == "hard" and card["proof"] == 90 and card["prompt_version"] == PROMPT_VERSION
    ver = card["evidence"]["verify"]
    assert ver["version"] == VERIFY_VERSION and ver["prize_reality"] == "not_found"
    assert ver["sources"] == [{"url": "https://example.org/found", "supports": "already solved"}]
    assert ver["unverified_sources_dropped"] == 1 and ver["before"]["crowded"] == 50
    assert card["evidence"]["reasons"]["crowded"] == "verified: crowded checked"
    assert card["evidence"]["reasons"]["proof"] == "old reason"
    assert db.get_project(conn, p_top)["link"] == "https://example.org/test/2"  # never touched
    assert db.latest_score(conn, p_low)["stage"] == "llm"
    assert len(db.score_history(conn, p_top)) == 2


def test_verify_keeps_market_and_summary_and_takes_budget_bounds(conn, monkeypatch):
    sold = seed(conn, 1, proof=90, market=77, summary="A test problem. It may be doable now.", cost_usd=100)
    old = seed(conn, 2, proof=80, cost_usd=None)  # an old card: market unknown, no summary
    pricey = seed(conn, 3, proof=70, cost_usd=5000, market=10)
    v = FakeVerifier()
    use(monkeypatch, v)
    s = stages.run_verify(conn, 5, ["money"], {"budget_max": 1000}, 25)
    assert s["candidates"] == 1 and s["verified"] == 1  # unknown cost and $5,000 are outside the budget
    card = db.latest_score(conn, sold)
    assert card["stage"] == "verified" and card["market"] == 77
    assert card["summary"] == "A test problem. It may be doable now."
    assert '"market": 77' in v.users[0]  # the verifier sees the current market score as data
    assert db.latest_score(conn, old)["stage"] == "llm" and db.latest_score(conn, pricey)["stage"] == "llm"
    s = stages.run_verify(conn, 5, [], {}, 25)
    card = db.latest_score(conn, old)
    assert card["stage"] == "verified" and card["market"] is None and card["summary"] == ""


def test_verify_is_not_repeated_and_score_keeps_it(conn, monkeypatch):
    pid = seed(conn, 1)
    v = FakeVerifier()
    use(monkeypatch, v)
    stages.run_verify(conn, 5, [], {}, 25)
    s = stages.run_verify(conn, 5, [], {}, 25)
    assert s["already_verified"] == 1 and s["verified"] == 0 and len(v.users) == 1
    monkeypatch.setattr(S, "get_scorer", lambda name=None: None)
    stages.run_score(conn, 25)
    assert db.latest_score(conn, pid)["stage"] == "verified"


def test_verify_respects_filters_budget_and_errors(conn, monkeypatch):
    for n in range(1, 5):
        seed(conn, n)
    seed(conn, 9, source="patents")
    v = FakeVerifier([S.Refused("declined", "general_harms"), {"crowded": 1}, {"crowded": 2}, verdict()])
    use(monkeypatch, v)
    s = stages.run_verify(conn, 10, [], {"sources": ["prizes"]}, 4)
    assert s["candidates"] == 4 and s["refused"] == 1 and s["errors"] == 1 and s["verified"] == 1
    assert s["stopped"] == "max-calls reached" and s["calls_used"] == 4
    assert all("TEST-9" not in u for u in v.users)


def test_verify_needs_a_web_backend(conn, monkeypatch):
    seed(conn, 1)
    monkeypatch.setenv("ARCHIVED_SCORER", "none")
    s = stages.run_verify(conn, 10, [], {}, 25)
    assert "verify needs web search" in s["error"] and s["calls_used"] == 0


# ----------------------------------------------------------------------------- AnthropicVerifier


class BetaMsgs:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def create(self, **kw):
        self.calls.append({**kw, "messages": list(kw["messages"])})
        return self.replies.pop(0)


def client_with(replies):
    m = BetaMsgs(replies)
    return SimpleNamespace(beta=SimpleNamespace(messages=m)), m


def search_result(*urls):
    return {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_test",
            "content": [{"type": "web_search_result", "url": u, "title": "t"} for u in urls]}


def test_anthropic_verifier_request_and_pause_turn():
    paused = SimpleNamespace(stop_reason="pause_turn", model="claude-sonnet-5-5", content=[
        {"type": "server_tool_use", "id": "srvtoolu_test", "name": "web_search", "input": {"query": "q"}},
        search_result("https://example.org/found"),
    ])
    done = SimpleNamespace(stop_reason="tool_use", model="claude-sonnet-5-5", content=[
        {"type": "text", "text": "Done.", "citations": [{"type": "web_search_result_location",
                                                          "url": "https://example.org/cited"}]},
        SimpleNamespace(type="tool_use", name=VERIFY_TOOL_NAME, id="toolu_test", input=verdict()),
    ])
    client, m = client_with([paused, done])
    calls = []
    data, urls, meta = S.AnthropicVerifier(client=client).verify("SYS", "USER", VERIFY_TOOL,
                                                                 lambda: calls.append(1) or True)
    assert data["crowded"] == 80 and urls == ["https://example.org/found", "https://example.org/cited"]
    assert len(calls) == 2 and meta["requests"] == 2 and meta["model"] == "claude-sonnet-5-5"
    kw = m.calls[0]
    assert kw["model"] == "claude-sonnet-5-5" and kw["betas"] == [S.FALLBACK_BETA] and kw["fallbacks"] == "default"
    assert kw["tools"][0]["type"] == "web_search_20260318" and kw["tools"][1]["strict"] is True
    assert kw["output_config"] == {"effort": "medium"} and "tool_choice" not in kw
    assert not {"temperature", "top_p", "top_k"} & set(kw)
    # the paused turn is sent back unchanged, with no extra user message
    second = m.calls[1]["messages"]
    assert second[-1] == {"role": "assistant", "content": paused.content} and len(second) == 2


def test_anthropic_verifier_nudges_once_then_gives_up():
    talk = SimpleNamespace(stop_reason="end_turn", model="m", content=[{"type": "text", "text": "hmm"}])
    client, m = client_with([talk, talk])
    with pytest.raises(S.ScorerError, match="never submitted"):
        S.AnthropicVerifier(client=client).verify("s", "u", VERIFY_TOOL, lambda: True)
    assert len(m.calls) == 2 and "submit_verification" in m.calls[1]["messages"][-1]["content"]


def test_anthropic_verifier_refusal_and_budget():
    refused = SimpleNamespace(stop_reason="refusal", model="m", content=[],
                              stop_details=SimpleNamespace(category="cyber"))
    client, _ = client_with([refused])
    with pytest.raises(S.Refused):
        S.AnthropicVerifier(client=client).verify("s", "u", VERIFY_TOOL, lambda: True)
    client, m = client_with([])
    with pytest.raises(S.BudgetExhausted):
        S.AnthropicVerifier(client=client).verify("s", "u", VERIFY_TOOL, lambda: False)
    assert m.calls == []


def test_fallback_block_is_noted():
    resp = SimpleNamespace(stop_reason="tool_use", model="claude-sonnet-5", content=[
        {"type": "fallback"},
        SimpleNamespace(type="tool_use", name=VERIFY_TOOL_NAME, id="toolu_test", input=verdict()),
    ])
    client, _ = client_with([resp])
    _, _, meta = S.AnthropicVerifier(client=client).verify("s", "u", VERIFY_TOOL, lambda: True)
    assert meta["fallback"] is True and meta["model"] == "claude-sonnet-5"


# ----------------------------------------------------------------------------- regressions


def test_rescoring_keeps_the_verification(conn, monkeypatch):
    """A verified card built on a code-only card: `score` writes a real card but keeps the
    verified fields and evidence, so the board keeps verify's crowded and verify never pays again."""
    from archived.pipeline.prompts import CODE_VERSION

    pid = seed(conn, 1, stage="code", model="code", prompt_version=CODE_VERSION)
    verifier = FakeVerifier([verdict(crowded=5)])
    use(monkeypatch, verifier)
    stages.run_verify(conn, 5, [], {}, 25)
    assert db.latest_score(conn, pid)["stage"] == "verified"

    class Scorer:
        name, stage, model = "fake", "llm", "fake-model"

        def complete_json(self, system, user, schema):
            from archived.models import SCORE_FIELDS
            from archived.pipeline.prompts import REASON_FIELDS

            data = {f: 50 for f in SCORE_FIELDS}
            data.update(crowded=70, solvable_now=88, cost_usd=300, difficulty="medium", payoff="build",
                        why_it_died="MISSING_ENABLER", what_changed="c", why_line="w", first_test="t",
                        physics_risk="none", obvious_combination=False, reasons={f: "r" for f in REASON_FIELDS})
            return S.ModelReply(data=data, model=self.model)

    monkeypatch.setattr(S, "get_scorer", lambda name=None: Scorer())
    s = stages.run_score(conn, 25)
    assert s["scored"] == 1
    card = db.latest_score(conn, pid)
    assert card["stage"] == "verified" and card["prompt_version"] == PROMPT_VERSION
    assert card["solvable_now"] == 88 and card["crowded"] == 5  # new rubric fields, verified crowded
    assert card["evidence"]["verify"]["version"] == VERIFY_VERSION
    assert card["evidence"]["reasons"]["crowded"].startswith("verified: ")
    before = len(verifier.users)
    s2 = stages.run_verify(conn, 5, [], {}, 25)
    assert s2["already_verified"] == 1 and len(verifier.users) == before and s2["calls_used"] == 0
    assert stages.run_score(conn, 25)["scored"] == 0  # and nothing is re-scored


def _cli_events(num_turns: int, data: dict) -> str:
    import json as _json
    events = [{"type": "assistant", "message": {"content": []}}] * num_turns + [
        {"type": "result", "subtype": "success", "is_error": False, "num_turns": num_turns,
         "total_cost_usd": 0.01, "structured_output": data}]
    return "\n".join(_json.dumps(e) for e in events)


def test_cli_verify_caps_turns_and_charges_each_turn(conn, monkeypatch):
    commands = []

    def runner(cmd, **kw):
        commands.append(cmd)
        return SimpleNamespace(returncode=0, stdout=_cli_events(3, verdict(sources=[])), stderr="")

    v = S.CliVerifier(backend=S.ClaudeCliBackend(binary="/bin/fake-claude", runner=runner))
    assert v.max_turns == S.DEFAULT_VERIFY_MAX_TURNS
    monkeypatch.setattr(S, "get_verifier", lambda name=None: v)
    monkeypatch.setattr(stages, "get_source", lambda name: (_ for _ in ()).throw(RuntimeError("no module")))
    for n in (1, 2, 3):
        seed(conn, n)
    s = stages.run_verify(conn, 3, [], {}, 8)
    cmd = commands[0]
    assert cmd[cmd.index("--max-turns") + 1] == "5" and "--max-budget-usd" in cmd
    # each record reserves up to 5 turns and gives back the unused ones: 3 + 3, then 2 left
    assert commands[1][commands[1].index("--max-turns") + 1] == "5"  # 8 - 3 = 5 left
    assert commands[2][commands[2].index("--max-turns") + 1] == "2"  # only 2 calls left: capped
    assert s["verified"] == 3 and s["calls_used"] == 8  # never past --max-calls
    assert db.get_run(conn, s["run_id"])["calls_used"] == 8


def test_cli_verify_turn_cap_follows_the_remaining_budget(conn, monkeypatch):
    commands = []

    def runner(cmd, **kw):
        commands.append(cmd)
        return SimpleNamespace(returncode=0, stdout=_cli_events(2, verdict(sources=[])), stderr="")

    monkeypatch.setenv("ARCHIVED_VERIFY_MAX_TURNS", "4")
    monkeypatch.setenv("ARCHIVED_VERIFY_MAX_USD", "0.25")
    v = S.CliVerifier(backend=S.ClaudeCliBackend(binary="/bin/fake-claude", runner=runner))
    monkeypatch.setattr(S, "get_verifier", lambda name=None: v)
    monkeypatch.setattr(stages, "get_source", lambda name: (_ for _ in ()).throw(RuntimeError("no module")))
    seed(conn, 1)
    seed(conn, 2)
    s = stages.run_verify(conn, 2, [], {}, 3)
    assert commands[0][commands[0].index("--max-turns") + 1] == "3"  # min(cap 4, 3 left)
    assert commands[0][commands[0].index("--max-budget-usd") + 1] == "0.25"
    assert s["verified"] == 1 and s["calls_used"] == 2 and len(commands) == 1  # 1 left < 2 turns: stop
