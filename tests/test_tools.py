"""Dev tools under tools/ stay in step with the code they mirror."""


def test_rank_case_expectations_are_current():
    # stale = run `python tools/regen_rank_cases.py` after porting the JS change
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "tools" / "regen_rank_cases.py"
    spec = importlib.util.spec_from_file_location("regen_rank_cases", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _, changed = mod.regen(mod.INDEX.read_text(encoding="utf-8"))
    assert changed == 0
