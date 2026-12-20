"""`archived patents build-cache`: SQL, cost guard, runner job configs, CLI. Fake BigQuery only, no network."""

from __future__ import annotations

import re

import pytest

from archived import cli
from archived.sources import patents as P
from archived.sources import patents_cache as C
from archived.sources.base import SourceUnavailable

GB = 10**9
TABLE_ID = "my-test-project.archived_cache.patents_compact"


class FakeRunner:
    """Stands in for BigQuery: records every call in order, never touches the network."""

    def __init__(self, dry_bytes: int, existing: dict | None = None, billed: int | None = None):
        self.dry_bytes = dry_bytes
        self.existing = existing
        self.billed = billed if billed is not None else dry_bytes
        self.calls: list[tuple] = []
        self.built = False

    def dry_run(self, sql):
        self.calls.append(("dry", sql))
        return self.dry_bytes

    def table_info(self, table_id):
        self.calls.append(("info", table_id))
        if self.built:
            return {"rows": 3, "bytes": 12 * GB}
        return self.existing

    def ensure_dataset(self, project, dataset, location):
        self.calls.append(("dataset", project, dataset, location))
        return True

    def run(self, sql, max_bytes):
        self.calls.append(("run", sql, max_bytes))
        self.built = True
        return self.billed

    def kinds(self):
        return [c[0] for c in self.calls]


class Console:
    def __init__(self):
        self.out: list[str] = []
        self.err: list[str] = []

    @property
    def text(self) -> str:
        return "\n".join(self.out + self.err)


def build(runner, console=None, ask=None, tty=False, **kw):
    console = console or Console()
    kw.setdefault("project", "my-test-project")
    factory_args = []

    def factory(project, location):
        factory_args.append((project, location))
        return runner

    def no_ask(prompt):
        raise AssertionError("must not prompt")

    code = C.build_cache(C.BuildOptions(**kw), runner_factory=factory, out=console.out.append,
                         err=console.err.append, ask=ask or no_ask, is_tty=lambda: tty)
    return code, console, factory_args


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("ARCHIVED_BQ_MAX_GB", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)


# --------------------------------------------------------------------------- SQL


def _where(sql: str) -> str:
    return re.search(r"WHERE (country_code.*?)(?:\n\)|\Z)", sql, re.S).group(1)


def test_scope_filters_match_the_source():
    sql = C.select_sql()
    # the exact WHERE clause the patents source uses, with its date parameters as literals
    assert _where(sql) == P.scope_where("18700101", "19951231")
    assert _where(P.stage1_sql(P.CATEGORIES)) == P.scope_where("@date_from", "@date_to")
    assert (P.DATE_FROM, P.DATE_TO) == (P.YEAR_MIN * 10000 + 101, P.YEAR_MAX * 10000 + 1231)
    assert "country_code = 'US'" in sql and "kind_code = 'A'" in sql
    assert "grant_date BETWEEN 18700101 AND 19951231" in sql
    assert f"FROM `{P.BQ_TABLE}`" in sql
    # same title / CPC expressions as stage 1, so categories come out the same
    for expr in (P.TITLE_EN_SQL, P.CPC_CODES_SQL, P.CPC_FIRST_SQL):
        assert expr in sql and expr in P.stage1_sql(P.CATEGORIES)
    # nothing narrows the scope further at build time (deny classes and categories apply at fetch)
    assert "STARTS_WITH" not in sql and "REGEXP" not in sql and "LIMIT 1)" in sql


def test_text_columns_are_what_the_public_text_stage_reads():
    # regression: a 2000-character TRIMmed text (description first) gave other excerpts than the public path
    sql = C.select_sql()
    assert ("(SELECT SUBSTR(d.text, 1, 6000) FROM UNNEST(description_localized) AS d WHERE d.language = 'en' "
            "LIMIT 1) AS description") in sql
    assert "(SELECT a.text FROM UNNEST(abstract_localized) AS a WHERE a.language = 'en' LIMIT 1) AS abstract" in sql
    assert "TRIM" not in sql and "LEFT(" not in sql and "claims_localized" not in sql
    # the columns the fetch code reads from the cache
    for col in ("publication_number", "grant_date", "filing_date", "priority_date", "AS title", "AS cpc_codes",
                "AS cpc_first", "AS abstract", "AS description"):
        assert col in sql
    cache_fetch = P.stage1_sql(P.CATEGORIES, cache_table=TABLE_ID)
    for col in ("abstract", "description", "cpc_codes", "cpc_first", "filing_date", "priority_date"):
        assert col in cache_fetch
    assert "text_source" not in cache_fetch and "has_abstract" not in cache_fetch


def test_build_sql_is_one_clustered_ctas():
    sql = C.build_sql(TABLE_ID)
    assert sql.startswith(f"CREATE OR REPLACE TABLE `{TABLE_ID}`\nCLUSTER BY grant_date\nOPTIONS (")
    assert sql.count("CREATE") == 1 and ";" not in sql
    assert sql.endswith(C.select_sql())
    assert "\nAS\nSELECT\n" in sql


@pytest.mark.parametrize("bad", ["p.d.t`; DROP TABLE x", "p.d", "p.d.t x", "`p.d.t`"])
def test_build_sql_refuses_bad_ids(bad):
    with pytest.raises(ValueError):
        C.build_sql(bad)


def test_cost_math():
    assert C.estimate_usd(C.TIB) == pytest.approx(6.25)
    assert C.estimate_usd_after_free_tier(C.TIB) == 0
    assert C.estimate_usd_after_free_tier(2 * C.TIB) == pytest.approx(6.25)
    assert C.job_cap(100 * GB, 1000 * GB) == 110 * GB
    assert C.job_cap(950 * GB, 1000 * GB) == 1000 * GB
    assert C.with_margin(1) == 2 and C.with_margin(0) == 0 and C.with_margin(1001) == 1102


# --------------------------------------------------------------------------- the cost guard


def test_dry_run_first_then_build_with_capped_bytes():
    dry = int(1.5 * C.TIB)
    runner = FakeRunner(dry)
    code, con, factory_args = build(runner, yes=True, max_gb=3000)
    assert code == 0
    assert factory_args == [("my-test-project", "US")]
    assert runner.kinds() == ["dry", "info", "dataset", "run", "info"]
    assert runner.calls[0][1] == C.select_sql()  # the SELECT is dry-run: nothing has to exist yet
    assert runner.calls[2] == ("dataset", "my-test-project", "archived_cache", "US")
    _, sql, cap = runner.calls[3]
    assert sql == C.build_sql(TABLE_ID)
    assert cap == dry + -(-dry // 10) < 3000 * GB
    text = con.text
    assert f"{dry:,} bytes" in text
    assert f"${dry / C.TIB * 6.25:,.2f} at $6.25 per TiB" in text
    assert "first 1 TiB per month is free" in text
    assert f"table: {TABLE_ID} (3 rows, 12.0 GB)" in con.out
    assert f"  ARCHIVED_BQ_CACHE_TABLE={TABLE_ID}" in con.out


def test_byte_cap_never_above_max_gb():
    runner = FakeRunner(950 * GB)
    code, _, _ = build(runner, yes=True, max_gb=1000)
    assert code == 0
    assert runner.calls[3][0] == "run" and runner.calls[3][2] == 1000 * GB


def test_refuses_above_max_gb():
    runner = FakeRunner(1200 * GB)
    code, con, _ = build(runner, yes=True, max_gb=1000)
    assert code == 1
    assert "run" not in runner.kinds() and "dataset" not in runner.kinds()
    assert any("refusing" in e and "--max-gb 1320" in e for e in con.err)


def test_max_gb_defaults_to_archived_bq_max_gb(monkeypatch):
    monkeypatch.setenv("ARCHIVED_BQ_MAX_GB", "2")
    runner = FakeRunner(3 * GB)
    code, con, _ = build(runner, yes=True)
    assert code == 1 and "run" not in runner.kinds()
    assert any("ARCHIVED_BQ_MAX_GB" in e for e in con.err)
    monkeypatch.setenv("ARCHIVED_BQ_MAX_GB", "4")
    runner = FakeRunner(3 * GB)
    assert build(runner, yes=True)[0] == 0
    assert runner.calls[3][2] == 3 * GB + 3 * GB // 10


def test_refuses_without_yes_when_not_a_tty():
    runner = FakeRunner(10 * GB)
    code, con, _ = build(runner, max_gb=100, tty=False)
    assert code == 1
    assert runner.kinds() == ["dry", "info"]
    assert any("--yes" in e for e in con.err)


@pytest.mark.parametrize("answer,built", [("y", True), ("YES", True), ("", False), ("n", False), (EOFError, False)])
def test_interactive_confirmation(answer, built):
    runner = FakeRunner(10 * GB)
    prompts = []

    def ask(prompt):
        prompts.append(prompt)
        if answer is EOFError:
            raise EOFError
        return answer

    code, con, _ = build(runner, max_gb=100, tty=True, ask=ask)
    assert len(prompts) == 1 and "[y/N]" in prompts[0] and TABLE_ID in prompts[0]
    assert ("run" in runner.kinds()) is built
    assert code == (0 if built else 1)
    if not built:
        assert "dataset" not in runner.kinds()
        assert any("nothing was created" in line for line in con.out)


def test_dry_run_flag_prints_estimate_and_sql_and_creates_nothing():
    runner = FakeRunner(2000 * GB)  # over the cap: still only an estimate
    code, con, _ = build(runner, dry_run=True, max_gb=900)
    assert code == 0
    assert runner.kinds() == ["dry", "info"]
    assert C.build_sql(TABLE_ID) in con.out
    assert "$" in con.text and "per TiB" in con.text
    assert any("would refuse" in line for line in con.out)
    assert con.out[-1] == "dry run only: nothing was created."


def test_existing_table_is_named_before_replacing():
    runner = FakeRunner(10 * GB, existing={"rows": 5, "bytes": 7 * GB})
    code, con, _ = build(runner, dry_run=True)
    assert code == 0
    assert any("already exists" in line and "replaces it" in line for line in con.out)


def test_zero_byte_dry_run_is_refused():
    runner = FakeRunner(0)
    code, con, _ = build(runner, yes=True, max_gb=100)
    assert code == 1 and "run" not in runner.kinds()


def test_project_comes_from_env_or_flag(monkeypatch):
    with pytest.raises(ValueError, match="GOOGLE_CLOUD_PROJECT"):
        build(FakeRunner(GB), project=None, dry_run=True)
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "env-project")
    code, con, factory_args = build(FakeRunner(GB), project=None, dry_run=True, dataset="ds", table="t",
                                    location="US")
    assert code == 0 and factory_args == [("env-project", "US")]
    assert "CREATE OR REPLACE TABLE `env-project.ds.t`" in con.text


def test_bad_names_are_usage_errors():
    with pytest.raises(ValueError):
        build(FakeRunner(GB), dataset="bad name", dry_run=True)


# --------------------------------------------------------------------------- the real runner, fake client


class NotFound(Exception):
    pass


class FakeClient:
    """A fake google.cloud.bigquery.Client: no network, records what it was asked."""

    def __init__(self, dry_bytes=123, billed=456, dataset_location=None):
        self.dry_bytes = dry_bytes
        self.billed = billed
        self.dataset_location = dataset_location
        self.queries: list[tuple] = []
        self.created: list = []

    def query(self, sql, job_config=None, location=None):
        self.queries.append((sql, job_config, location))
        client = self

        class Job:
            total_bytes_processed = client.dry_bytes
            total_bytes_billed = client.billed

            def result(self):
                return []

        return Job()

    def get_dataset(self, ds_id):
        if self.dataset_location is None:
            raise NotFound(ds_id)

        class DS:
            location = self.dataset_location

        return DS()

    def create_dataset(self, ds, exists_ok=False):
        self.created.append((ds, exists_ok))
        return ds

    def get_table(self, table_id):
        raise NotFound(table_id)


def test_google_runner_job_configs():
    bigquery = pytest.importorskip("google.cloud.bigquery")
    client = FakeClient()
    runner = C.GoogleCacheRunner(client, bigquery, (RuntimeError,), "US", (NotFound,))
    assert runner.dry_run("SELECT 1") == 123
    assert runner.run("CREATE OR REPLACE TABLE x AS SELECT 1", 7 * GB) == 456
    (_, dry_cfg, loc1), (_, run_cfg, loc2) = client.queries
    assert dry_cfg.dry_run is True and dry_cfg.use_query_cache is False
    assert not run_cfg.dry_run and run_cfg.maximum_bytes_billed == 7 * GB
    assert loc1 == loc2 == "US"
    assert runner.table_info(TABLE_ID) is None
    assert runner.ensure_dataset("my-test-project", "archived_cache", "US") is True
    ds, exists_ok = client.created[0]
    assert ds.dataset_id == "archived_cache" and ds.project == "my-test-project" and ds.location == "US"
    assert exists_ok is True


def test_google_runner_refuses_a_job_without_a_cap():
    bigquery = pytest.importorskip("google.cloud.bigquery")
    client = FakeClient()
    runner = C.GoogleCacheRunner(client, bigquery, (RuntimeError,), "US", (NotFound,))
    with pytest.raises(SourceUnavailable):
        runner.run("CREATE OR REPLACE TABLE x AS SELECT 1", 0)
    assert client.queries == []


def test_google_runner_dataset_in_another_location():
    bigquery = pytest.importorskip("google.cloud.bigquery")
    client = FakeClient(dataset_location="EU")
    runner = C.GoogleCacheRunner(client, bigquery, (RuntimeError,), "US", (NotFound,))
    with pytest.raises(SourceUnavailable, match="is in EU"):
        runner.ensure_dataset("my-test-project", "archived_cache", "US")
    assert client.created == []
    assert C.GoogleCacheRunner(FakeClient(dataset_location="us"), bigquery, (RuntimeError,), "US",
                               (NotFound,)).ensure_dataset("p", "d", "US") is False


def test_google_runner_maps_byte_cap_errors():
    bigquery = pytest.importorskip("google.cloud.bigquery")

    class Capped(FakeClient):
        def query(self, sql, job_config=None, location=None):
            raise RuntimeError("Query exceeded limit for bytes billed: 100. 200 or higher required.")

    runner = C.GoogleCacheRunner(Capped(), bigquery, (RuntimeError,), "US", (NotFound,))
    with pytest.raises(SourceUnavailable, match="byte cap"):
        runner.run("CREATE OR REPLACE TABLE x AS SELECT 1", 100)


# --------------------------------------------------------------------------- CLI


@pytest.fixture
def cli_env(tmp_path, monkeypatch):
    monkeypatch.setenv("ARCHIVED_FINDINGS_DIR", str(tmp_path / "findings"))
    monkeypatch.chdir(tmp_path)
    runner = FakeRunner(5 * GB)
    seen = []

    def factory(project, location):
        seen.append((project, location))
        return runner

    monkeypatch.setattr(C, "default_cache_runner", factory)
    return runner, seen


def test_cli_dry_run(cli_env, capsys):
    runner, seen = cli_env
    code = cli.main(["patents", "build-cache", "--project", "my-test-project", "--dataset", "ds", "--table", "t",
                     "--dry-run"])
    out = capsys.readouterr().out
    assert code == 0
    assert seen == [("my-test-project", "US")]
    assert runner.kinds() == ["dry", "info"]
    assert "CREATE OR REPLACE TABLE `my-test-project.ds.t`" in out and "nothing was created" in out


def test_cli_without_yes_and_no_tty_refuses(cli_env, monkeypatch, capsys):
    runner, _ = cli_env
    monkeypatch.setattr(C, "_is_tty", lambda: False)
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("must not prompt without a terminal"))
    code = cli.main(["patents", "build-cache", "--project", "my-test-project", "--max-gb", "100"])
    assert code == cli.EXIT_ERROR
    assert "run" not in runner.kinds()
    assert "--yes" in capsys.readouterr().err


def test_cli_asks_on_a_terminal(cli_env, monkeypatch, capsys):
    runner, _ = cli_env
    monkeypatch.setattr(C, "_is_tty", lambda: True)
    prompts = []
    monkeypatch.setattr("builtins.input", lambda prompt="": prompts.append(prompt) or "n")
    code = cli.main(["patents", "build-cache", "--project", "my-test-project", "--max-gb", "100"])
    assert code == cli.EXIT_ERROR and len(prompts) == 1 and "[y/N]" in prompts[0]
    assert "run" not in runner.kinds() and "dataset" not in runner.kinds()
    assert "cancelled" in capsys.readouterr().out


def test_cli_yes_builds_with_cap(cli_env, capsys):
    runner, _ = cli_env
    code = cli.main(["patents", "build-cache", "--project", "my-test-project", "--max-gb", "100", "--yes"])
    assert code == 0
    assert runner.calls[3][0] == "run" and runner.calls[3][2] == 5 * GB + 5 * GB // 10
    assert f"ARCHIVED_BQ_CACHE_TABLE={TABLE_ID}" in capsys.readouterr().out


def test_cli_usage(cli_env, capsys, monkeypatch):
    runner, _ = cli_env
    assert cli.main(["patents"]) == cli.EXIT_USAGE
    assert "build-cache" in capsys.readouterr().out
    assert cli.main(["patents", "build-cache", "--max-gb", "0"]) == cli.EXIT_USAGE
    assert cli.main(["patents", "build-cache", "--max-gb", "lots"]) == cli.EXIT_USAGE
    # regression: inf (and values that overflow as bytes) crashed with an OverflowError traceback
    for bad in ("inf", "-inf", "nan", "1e300", "1e10"):
        assert cli.main(["patents", "build-cache", "--project", "my-test-project", "--max-gb", bad,
                         "--dry-run"]) == cli.EXIT_USAGE, bad
        assert "--max-gb" in capsys.readouterr().err
    assert cli.main(["patents", "build-cache", "--dry-run"]) == cli.EXIT_USAGE  # no project anywhere
    assert "GOOGLE_CLOUD_PROJECT" in capsys.readouterr().err
    assert runner.calls == []


def test_cli_defaults_match_the_module():
    args = cli.build_parser().parse_args(["patents", "build-cache"])
    assert (args.dataset, args.table, args.location) == (C.DEFAULT_DATASET, C.DEFAULT_TABLE, C.DEFAULT_LOCATION)
    assert args.project is None and args.max_gb is None and not args.dry_run and not args.yes


def test_other_commands_still_parse():
    parser = cli.build_parser()
    for argv in (["find-more", "--source", "patents"], ["top"], ["counts"], ["serve"], ["score"], ["verify"]):
        assert callable(parser.parse_args(argv).func)


@pytest.mark.parametrize("bad", ["inf", "Infinity", "nan", "-inf", "1e300", "1e10", "0", "-5"])
def test_env_cap_must_be_finite_and_fit_int64(monkeypatch, bad):
    monkeypatch.setenv("ARCHIVED_BQ_MAX_GB", bad)
    with pytest.raises(SourceUnavailable, match="ARCHIVED_BQ_MAX_GB"):
        P.max_bytes_from_env()

    def factory(project, location):
        raise AssertionError("no BigQuery client before the cap is checked")

    with pytest.raises(SourceUnavailable, match="ARCHIVED_BQ_MAX_GB"):
        C.build_cache(C.BuildOptions(project="my-test-project", dry_run=True), runner_factory=factory,
                      out=lambda t: None, err=lambda t: None)


def test_gb_to_bytes():
    assert P.gb_to_bytes(900) == 900 * GB and P.gb_to_bytes(0.5) == GB // 2
    assert P.gb_to_bytes(9_000_000_000) == 9_000_000_000 * GB <= P.INT64_MAX
    for bad in (0, -1, float("inf"), float("nan"), 1e300, 10**400, True, None, "lots"):
        with pytest.raises(ValueError):
            P.gb_to_bytes(bad)
