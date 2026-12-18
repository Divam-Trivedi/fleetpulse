import ast
import os
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dashboard_fakes import FakeSF  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dashboard import status  # noqa: E402
from dashboard.poller import Poller  # noqa: E402

APP = str(Path(__file__).resolve().parents[1] / "dashboard" / "app.py")


@pytest.fixture(autouse=True)
def hermetic_environment(monkeypatch):
    """These tests must never reach real AWS or Snowflake, whatever is configured on the machine running them."""
    for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE",
              "SNOWFLAKE_ACCOUNT", "SNOWFLAKE_USER", "SNOWFLAKE_PASSWORD", "FLEETPULSE_START_PAGE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("FLEETPULSE_AWS_PROFILE", "no-such-profile-for-tests")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", "/nonexistent/aws-credentials")
    monkeypatch.setenv("AWS_CONFIG_FILE", "/nonexistent/aws-config")
    yield


def no_aws(profile, region):
    raise RuntimeError("AWS is not available in tests")


def live_app(**state):
    os.environ["FLEETPULSE_START_PAGE"] = "live"
    at = AppTest.from_file(APP, default_timeout=60)
    at.session_state["poller"] = Poller(aws_factory=no_aws)          # injected: never builds a real AWS client
    for k, v in state.items():
        at.session_state[k] = v
    return at.run()


def metrics(at):
    return {m.label: m.value for m in at.metric}


def page_text(at):
    return " ".join(str(e.value) for coll in (at.markdown, at.caption, at.info, at.success, at.warning) for e in coll)


def assert_clean(at):
    """Nothing technical should ever be printed on screen."""
    assert not at.exception
    assert len(at.get("help")) == 0
    assert "DeltaGenerator" not in page_text(at) and "LockedCursor" not in page_text(at)


def test_app_has_no_bare_expressions_that_streamlit_would_print():
    """Streamlit prints the value of any bare expression (for example `st.x() if a else st.y()` used as a statement)."""
    tree = ast.parse(Path(APP).read_text())
    bad = []
    for node in ast.walk(tree):
        for attr in ("body", "orelse", "finalbody"):
            block = getattr(node, attr, None)
            if not isinstance(block, list):
                continue
            for i, stmt in enumerate(block):
                if isinstance(stmt, ast.Expr) and not isinstance(stmt.value, ast.Call):
                    is_docstring = i == 0 and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str)
                    if not is_docstring:
                        bad.append(stmt.lineno)
    assert not bad, f"bare expressions at lines {bad}"


def test_demo_page_renders():
    at = AppTest.from_file(APP, default_timeout=60)
    at.session_state["poller"] = Poller(aws_factory=no_aws)
    at = at.run()
    assert_clean(at)
    assert "How FleetPulse works" in [t.value for t in at.title]


def test_live_page_without_cloud_is_plain_and_never_green():
    at = live_app()
    assert_clean(at)
    assert [t.label for t in at.tabs] == ["Overview", "Robot details"]
    assert [s.value for s in at.subheader][:2] == ["Fleet", "Where the data is right now"]
    text = page_text(at)
    assert "Nothing to show yet" in text                                    # the one-sentence summary says what to do
    assert "Unknown: not connected to AWS" in text and "Unknown: not connected to Snowflake" in text
    assert status.LEGEND in text
    assert ":green[●]" not in text.replace(status.LEGEND, "")            # no status line is green when nothing is connected


def test_fragments_keep_the_background_checks_alive():
    """Regression: the poller stops after 90 s without a touch(), and only full reruns touched it, so a page that was
    only being watched froze. Every auto-updating fragment must touch the poller."""
    tree = ast.parse(Path(APP).read_text())
    fragments = [f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef)
                 and any("fragment" in ast.unparse(d) for d in f.decorator_list)]
    assert fragments
    for f in fragments:
        assert "poller.touch()" in ast.unparse(f), f.name


def test_live_page_starts_simulator_and_shows_live_counts():
    at = live_app()
    next(b for b in at.button if b.label == "Start simulator").click()
    at.run()
    runner = at.session_state["runner"]
    try:
        assert not at.exception and runner.running
        time.sleep(0.6)
        at.session_state["poller"].poll_once()
        at.run()
        assert_clean(at)
        m = metrics(at)
        assert m["Robots"] == "20" and int(m["Reporting"]) + int(m["Gone quiet"]) == 20 and m["At risk"] == "n/a"
        assert int(m["Gone quiet"]) == 0             # nobody has been silent for 30 simulated seconds yet, even patchy reporters
        text = page_text(at)
        assert "Yes: the simulator in this app is running" in text and "not sending anywhere" in text
        assert "Simulation running: change or stop it" in [e.label for e in at.expander]
    finally:
        runner.stop()


def test_simulator_start_error_stays_on_screen():
    """Regression: the error used to be drawn and then wiped by st.rerun(), so a failed start showed nothing."""
    at = live_app()
    next(s for s in at.selectbox if s.label == "Send the readings to").set_value("Firehose: JSON stream")
    next(b for b in at.button if b.label == "Start simulator").click()
    at.run()
    assert not at.session_state["runner"].running
    assert any("could not start" in e.value for e in at.error)


def test_mixed_fleet_shares_must_add_up_before_starting():
    at = live_app()
    next(n for n in at.number_input if n.label == "Go quiet %").set_value(50)
    at.run()
    assert next(b for b in at.button if b.label == "Start simulator").disabled
    assert any("add up to 100" in w.value for w in at.warning)


def test_live_page_from_snowflake_shows_counts_and_plain_top5_tables():
    at = live_app(sf=FakeSF(), sf_factory=lambda: FakeSF())
    poller = at.session_state["poller"]
    deadline = time.time() + 10
    while not poller.data().get("robots") is not None and time.time() < deadline:     # the background thread loads the tables
        time.sleep(0.1)
    at.run()
    assert_clean(at)
    m = metrics(at)
    assert (m["Robots"], m["Reporting"], m["Gone quiet"], m["Faulted"], m["At risk"]) == ("6", "4", "2", "1", "2")
    text = page_text(at)
    assert "Snowflake, simulation run abcdef12" in text
    assert "Out of 6 robots, 1 reported a fault, 2 may overheat within about 15 minutes, 2 stopped sending data" in " ".join(w.value for w in at.warning)
    assert ":green[●] **Compute (warehouse)**: running" in text
    assert any(e.label == "Show all 6 rows" for e in at.expander)               # top 5 shown, the rest behind an expander
    robots = next(d for d in at.dataframe if "Robot" in d.value.columns and "Problem" in d.value.columns and len(d.value) == 5)
    first = robots.value.iloc[0]
    assert first["Robot"] == "amr-005" and first["Problem"] == "Overheated" and first["Reporting?"] == "Gone quiet" and first["Doing"] == "Stopped by a fault"
    risk = next(d for d in at.dataframe if "Chance of overheating soon" in d.value.columns)
    assert risk.value.iloc[0]["Chance of overheating soon"] == 99               # shown as a percentage, not 0.99
    checks = next(d for d in at.dataframe if "Looks right?" in d.value.columns)
    assert set(checks.value["Check"]) == {"Readings received", "Readings lost on the way"}
    cols = " ".join(c for d in at.dataframe for c in d.value.columns)
    assert "motor_temp" not in cols and "risk_15m" not in cols                 # friendly headings, no raw column names
